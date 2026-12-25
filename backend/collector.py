#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Squad44 服务器采集器 (v2)
- 目录: servers.dir(手动) + discovered.full.list(自动合并清单, 只增不删)
  * 兼容: 若 full.list 不存在则回退读取旧 discovered.list
- 全目录每台都有条目 -> servers.json 列表不再一会儿多一会儿少 (BUG-2)
- 自动探测查询端口, 每 30s 轮询 A2S_INFO / A2S_RULES / A2S_PLAYER
- 离线降频: 连续 N_OCCASIONS 次失败 -> 转入慢速池(约 SLOW_TICKS tick 轮完一遍);
  恢复在线立即回到快速池 (TODO-3)
- 每 60s 追单所有服务器的状态采样, 写 SQLite 历史 s44.db -> server_log(60秒粒度)
"""
import socket, struct, time, json, io, os, re, sqlite3
from geo_helper import GeoEnricher
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = os.path.dirname(os.path.abspath(__file__))
DIR_FILE = os.path.join(BASE, "servers.dir")

# 服务器端 A2S 名称修正表: 个别服务器回包首字节被截断(缺陷), 用固定中文名覆盖
NAME_FIXES = {
    "202.189.22.132": "萌新集结地 Miku新天地,I9 14900K 100人60TPS高性能服",
}

# IP 地理判定数据 (ip2region 离线库, 缺失自动降级"未知")
GEO_XDB = os.path.join(BASE, "ip2region_v4.xdb")

JSON_FILE = os.path.join(BASE, "servers.json")
DB_FILE = os.path.join(BASE, "s44.db")
CUR_FILE = os.path.join(BASE, "discovered.cur.json")   # discovery 最新快照(当前可见)
FULL_FILE = os.path.join(BASE, "discovered.full.list") # 合并清单(首选目录)
DISC_FILE_OLD = os.path.join(BASE, "discovered.list")  # 旧目录(回退)
CYCLE = 30
LOG_IV = 60
RETENTION_DAYS = 120

# ---- 判死机制 (2026-10-21) ----
# 离线满 DEAD_AFTER_DAYS 天的服务器: 移出快池+慢池, 不再轮询, 标记 dead=True
# 复活条件(B2): 该 (ip, game_port) 重新出现在 discovered.cur.json 中 -> 探测一次 -> 通则复活
# 数据保留: 不删除任何 IP, 不修改 discovered.full.list / server_log 表
STATE_FILE = os.path.join(BASE, "srv_state.json")   # 状态持久化(跨重启保活, 否则7天计时会被重启清零)
DEAD_AFTER_SECS = 7 * 86400                          # 判死阈值: 7 天
DEAD_STATE_FLUSH = 1                                 # 每 N 个 tick 落盘一次状态(1=每 tick 落盘, 对局计时重启不丢)

# 离线判定容错: 连续 OFFLINE_TICKS_CONFIRM 个 tick 失败才算离线 (避免单次 UDP 抖动误报)
OFFLINE_TICKS_CONFIRM = 2

# 离线降频配置
FAST_TICKS_FAIL = 6     # 连续失败次数 -> 转入慢速池 (约 6 个 tick = 3 分钟; 原 2 太敏感)
SLOW_TICKS_ROUND = 20   # 慢速池按 tick 取模分片, 多少 tick 轮完一遍

QUERY_CANDIDATES = lambda gp: list(dict.fromkeys(
    # 精简候选(实测 29 台有端口记录的服务器全部覆盖): gp+10 占 16 台, gp+1 占 9 台, 27165 占 4 台
    # 原 24 个候选改为 6 个, 死服务器遍历发包数下降 75%, 扫描耗时大幅缩短
    [gp, gp + 1, gp - 1, gp + 10, 27165, 27015]))

ENTRY_RE = re.compile(r"^([0-9a-fA-F\.\:\[\]]+)[:\s]+(\d+)")


def db_connect():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def db_init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS server_log (
        bucket INTEGER NOT NULL,
        ip TEXT NOT NULL,
        game_port INTEGER,
        query_port INTEGER,
        name TEXT,
        map TEXT,
        players INTEGER,
        max_players INTEGER,
        queue INTEGER DEFAULT 0,
        password INTEGER,
        os TEXT,
        game_mode TEXT,
        game_version TEXT,
        rtt_srv_ms REAL,
        online INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (bucket, ip, game_port)
    );
    CREATE INDEX IF NOT EXISTS idx_log_ip_bucket ON server_log (ip, bucket);
    CREATE INDEX IF NOT EXISTS idx_log_bucket_players ON server_log (bucket, players);
    """)
    try:
        cols = [r[1] for r in con.execute("PRAGMA table_info(server_log)")]
        if "queue" not in cols:
            con.execute("ALTER TABLE server_log ADD COLUMN queue INTEGER DEFAULT 0")
    except Exception:
        pass
    con.commit()


def udp_req(ip, port, payload, timeout=2.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t0 = time.perf_counter()
        s.sendto(payload, (ip, port))
        d, _ = s.recvfrom(65535)
        return d, (time.perf_counter() - t0) * 1000
    except Exception:
        return None, None
    finally:
        s.close()


def decode_smart(b):
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", "replace")


def cstr(d, off):
    e = d.index(0, off)
    return d[off:e], e + 1


def parse_info(d):
    o, i = {}, 5
    o["protocol"] = d[i]; i += 1
    o["name"], i = cstr(d, i)
    o["map"], i = cstr(d, i)
    o["folder"], i = cstr(d, i)
    o["game"], i = cstr(d, i)
    o["appid"] = struct.unpack_from("<H", d, i)[0]; i += 2
    o["players"] = d[i]; i += 1
    o["max_players"] = d[i]; i += 1
    o["bots"] = d[i]; i += 1
    o["stype"] = d[i]; i += 1
    o["os"] = {ord("l"): "linux", ord("w"): "windows", ord("m"): "mac"}.get(d[i], d[i]); i += 1
    o["password"] = bool(d[i]); i += 1
    o["vac"] = bool(d[i]); i += 1
    o["version"], i = cstr(d, i)
    o["version"] = decode_smart(o["version"])
    for k in ("name", "map", "folder", "game"):
        o[k] = decode_smart(o[k])
    if i < len(d):
        edf = d[i]; i += 1
        if edf & 0x80 and i + 1 < len(d):
            o["game_port"] = struct.unpack_from("<H", d, i)[0]; i += 2
        if edf & 0x10 and i + 7 < len(d):
            o["steamid"] = struct.unpack_from("<Q", d, i)[0]; i += 8
        if edf & 0x40 and i + 2 < len(d):
            i += 2
            o["spec_name"], i = cstr(d, i)
            o["spec_name"] = decode_smart(o["spec_name"])
        if edf & 0x20:
            o["tags"], i = cstr(d, i)
            o["tags"] = decode_smart(o["tags"])
        if edf & 0x01 and i + 7 < len(d):
            o["gameid"] = struct.unpack_from("<Q", d, i)[0]; i += 8
    return o


def query_info(ip, port, timeout=2.5):
    d0, r0 = udp_req(ip, port, b"\xff\xff\xff\xffTSource Engine Query\x00", timeout)
    if d0 is None:
        return None, None
    if len(d0) >= 5 and d0[4] == 0x49:
        return parse_info(d0), r0
    if len(d0) >= 9 and d0[4] == 0x41:
        d1, r1 = udp_req(ip, port, b"\xff\xff\xff\xffTSource Engine Query\x00" + d0[5:9], timeout)
        if d1 and len(d1) >= 5 and d1[4] == 0x49:
            return parse_info(d1), r1
    return None, r0


def query_players(ip, port, timeout=2.0):
    d0, _ = udp_req(ip, port, b"\xff\xff\xff\xffU\xff\xff\xff\xff", timeout)
    if d0 is None:
        return False, []
    if len(d0) >= 9 and d0[4] == 0x41:
        d1, _ = udp_req(ip, port, b"\xff\xff\xff\xffV" + d0[5:9], timeout)
    else:
        d1 = d0
    if not d1 or len(d1) < 6 or d1[4] != 0x44:
        return False, []
    n, off = d1[5], 6
    names = []
    for _ in range(n):
        off += 1
        nm, off = cstr(d1, off)
        off += 8
        names.append(decode_smart(nm))
    return True, names


def query_rules(ip, port, timeout=2.0):
    """A2S_RULES: Squad44 的真实人数在 PlayerCount_i, A2S_INFO players 常为 0"""
    d0, _ = udp_req(ip, port, b"\xff\xff\xff\xffV\xff\xff\xff\xff", timeout)
    if d0 is None:
        return None
    if len(d0) >= 9 and d0[4] == 0x41:
        d1, _ = udp_req(ip, port, b"\xff\xff\xff\xffV" + d0[5:9], timeout)
    else:
        d1 = d0
    if not d1 or len(d1) < 7 or d1[4] != 0x45:
        return None
    cnt = struct.unpack_from("<H", d1, 5)[0]
    out, off = {}, 7
    try:
        for _ in range(cnt):
            nm, off = cstr(d1, off)
            val, off = cstr(d1, off)
            out[decode_smart(nm)] = decode_smart(val)
    except (ValueError, IndexError):
        pass
    return out


def rule_int(rules, *names):
    if not rules:
        return None
    low = {k.lower(): v for k, v in rules.items()}
    for n in names:
        v = low.get(n.lower())
        if v is not None:
            try:
                return int(float(v))
            except (TypeError, ValueError):
                return None
    return None


def load_dir_file(path):
    out = []
    try:
        for line in io.open(path, encoding="utf-8"):
            m = ENTRY_RE.match(line.strip())
            if m:
                out.append((m.group(1), int(m.group(2))))
    except OSError:
        pass
    return out


def load_discovered():
    """优先新式合并清单 discovered.full.list, 不存在则回退旧 discovered.list"""
    lst = load_dir_file(FULL_FILE)
    if lst:
        return lst
    return load_dir_file(DISC_FILE_OLD)


def edf_ok(info, gp):
    """校验 A2S_INFO 自报 game_port(EDF) 与目录身份端口是否一致; 无 EDF 则放行."""
    egp = info.get("game_port") if info else None
    if egp is None:
        return True
    try:
        return int(egp) == int(gp)
    except (TypeError, ValueError):
        return True


def detect_port(ip, gp, cache, timeout=1.2):
    """探测查询端口, 必须通过 EDF 自报端口校验(修复同一主机多实例串台同名)."""
    key = (ip, gp)

    def _check(p, tmo=None):
        info, _ = query_info(ip, p, timeout if tmo is None else tmo)
        if info is not None and edf_ok(info, gp):
            return info
        return None

    if key in cache:
        p = cache[key]
        if _check(p) is not None:
            return p
        cache.pop(key, None)
    # 候选遍历用短超时: 命中缓存的正常服务器走上面那条路(用完整 timeout),
    # 只有从未探成功的服务器才遍历候选, 此时目标是死的概率极高, 短超时可大幅缩短耗时
    probe_tmo = min(0.8, timeout)
    for p in QUERY_CANDIDATES(gp):
        if _check(p, probe_tmo) is not None:
            cache[key] = p
            return p
    return None


def poll_server(ip, gp, port_cache, detect_timeout=1.2):
    qp = detect_port(ip, gp, port_cache, timeout=detect_timeout)
    if qp is None:
        return {"ip": ip, "game_port": gp, "error": "query port not found", "online": False}
    info, rtt = query_info(ip, qp)
    if info is None:
        return {"ip": ip, "game_port": gp, "query_port": qp, "error": "a2s_info no reply", "online": False}
    rules = query_rules(ip, qp)
    supported, names = query_players(ip, qp)
    pc = rule_int(rules, "PlayerCount_i", "PlayerCount", "playerCount", "numplayers")
    if pc is None:
        pc = info.get("players", 0)
    maxp = rule_int(rules, "MaxPlayers_i", "MaxPlayers", "maxplayers")
    if maxp is None:
        maxp = info.get("max_players", 0)
    pw_rule = None
    if rules:
        low = {k.lower(): v for k, v in rules.items()}
        vp = low.get("password_b", low.get("password"))
        if vp is not None:
            pw_rule = str(vp).lower() in ("1", "true", "yes")
    is_pw = pw_rule if pw_rule is not None else info.get("password", False)
    rtt_v = round(rtt, 1) if rtt else None
    entry = {
        "ip": ip,
        "game_port": gp,
        "query_port": qp,
        "name": NAME_FIXES.get(ip, info.get("name", "")),
        "map": info.get("map", ""),
        "game": info.get("game", ""),
        "version": info.get("version", ""),
        "players": pc,
        "max_players": maxp,
        "bots": info.get("bots", 0),
        "queue": rule_int(rules, "PublicQueue_i", "PublicQueue", "publicqueue"),
        "reserved_queue": rule_int(rules, "ReservedQueue_i", "ReservedQueue"),
        "reserved_slots": rule_int(rules, "PlayerReserveCount_i", "PlayerReserveCount"),
        "password": is_pw,
        "vac": info.get("vac", False),
        "os": info.get("os", ""),
        "game_mode": (rules or {}).get("GameMode_s", (rules or {}).get("GameMode", "")),
        "game_version": (rules or {}).get("GameVersion_s", (rules or {}).get("GameVersion", "")),
        "rtt_srv_ms": rtt_v,
        "player_list": supported,
        "player_names": names if supported else [],
        "players_source": "rules" if pc != info.get("players", 0) or rules else "info",
        "online": True,
        "updated_at": int(time.time()),
        "last_seen": int(time.time()),
    }
    return entry


def write_log(con, bucket, rows):
    con.execute("BEGIN IMMEDIATE")
    con.executemany(
        "INSERT OR REPLACE INTO server_log (bucket, ip, game_port, query_port, name, map, players, max_players, queue, password, os, game_mode, game_version, rtt_srv_ms, online) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows)
    con.commit()


def backfill_first_seen():
    """方案A: state 文件缺失时, 回溯 discovery_snap 快照确定每条的首见时间.
    仅在首次运行(无 srv_state.json)时执行一次, 使"离线满7天"能基于真实历史判定."""
    snapdir = os.path.join(BASE, "discovery_snap")
    if not os.path.isdir(snapdir):
        return {}
    try:
        names = sorted(n for n in os.listdir(snapdir)
                       if n.startswith("snap_") and n.endswith(".json"))
    except OSError:
        return {}
    first = {}
    for name in names:
        stamp = name[5:-5].replace("_", "")
        if len(stamp) < 14:
            continue
        try:
            ts = int(time.mktime(time.strptime(stamp[:14], "%Y%m%d%H%M%S")))
        except (ValueError, OverflowError):
            continue
        try:
            with io.open(os.path.join(snapdir, name), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        for s in (data.get("servers") or []):
            ip = s.get("ip")
            gp = s.get("game_port")
            if not ip or gp is None:
                continue
            try:
                k = "%s|%d" % (ip, int(gp))
            except (TypeError, ValueError):
                continue
            if k not in first:
                first[k] = ts
    return first


def load_state():
    """从 srv_state.json 恢复轮询状态(跨重启保活). 文件缺失/损坏均返回空字典."""
    try:
        with io.open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data.get("servers", {}) or {}
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def save_state(srv_state):
    """落盘轮询状态. 只存必要字段, 失败不影响主循环."""
    try:
        out = {}
        for (ip, gp), st in srv_state.items():
            out["%s|%d" % (ip, gp)] = {
                "fails": st.get("fails", 0),
                "slow": bool(st.get("slow")),
                "dead": bool(st.get("dead")),
                "first_seen": st.get("first_seen"),
                "last_online": st.get("last_online"),
                "last_map": st.get("last_map"),
                "last_fail_ts": st.get("last_fail_ts"),
                "map_since": st.get("map_since"),
            }
        tmp = STATE_FILE + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"saved_at": int(time.time()), "servers": out}, fh,
                      ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except (OSError, TypeError, ValueError) as e:
        print("[collector] 状态落盘失败: %s" % e, flush=True)


def main():
    global _GEO
    _GEO = None
    try:
        from geo_helper import GeoEnricher
        if os.path.isfile(GEO_XDB):
            _GEO = GeoEnricher(GEO_XDB)
            print("[collector] IP 地理库已加载: %s" % GEO_XDB, flush=True)
        else:
            print("[collector] ⚠ 地理库缺失, 地区显示未知", flush=True)
    except Exception as e:
        _GEO = None
        print("[collector] ⚠ 地理库加载失败: %s" % e, flush=True)
    port_cache = {}
    con = db_connect()
    db_init(con)
    tick = 0
    last_prune = 0
    # 内存状态: key -> {entry, fails, slow, last_online}
    import concurrent.futures
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=8)
    srv_state = {}
    # 从磁盘恢复状态(跨重启保活: fails/slow/dead/first_seen/last_online)
    _persisted = load_state()
    if _persisted:
        print("[collector] 状态文件已载入: %s (%d 条)" % (STATE_FILE, len(_persisted)), flush=True)
    else:
        # 首次运行(state 文件不存在): 回溯历史快照确定真实首见时间, 否则离线计时会从零开始
        print("[collector] 未找到状态文件, 回溯 discovery_snap 快照确定首见时间...", flush=True)
        _persisted = backfill_first_seen()
        print("[collector] 首见时间回溯完成: %d 条" % len(_persisted), flush=True)
    print(f"[collector] 手动目录: {DIR_FILE}", flush=True)
    print(f"[collector] 自动目录: {FULL_FILE} (回退 {DISC_FILE_OLD})", flush=True)
    print(f"[collector] 日志库: {DB_FILE} (每 {LOG_IV}s 一次采样点)", flush=True)
    print(f"[collector] 降频策略: 连续失败 {FAST_TICKS_FAIL} 次转慢池, 慢池 {SLOW_TICKS_ROUND} tick 轮一遍 (实测 tick 约 55s, 约合 {SLOW_TICKS_ROUND * 55 // 60} 分钟)", flush=True)

    while True:
        t0 = time.time()
        tick += 1
        manual = load_dir_file(DIR_FILE)
        discovered = load_discovered()
        manual_keys = set(manual)
        disc_only = [x for x in discovered if x not in manual_keys]
        directory = manual + disc_only
        dir_keys = set(directory)

        # 清理状态表: 目录中已删除的服务器 (手动列表允许减少)
        for k in list(srv_state.keys()):
            if k not in dir_keys:
                srv_state.pop(k, None)
        for ip, gp in directory:
            if (ip, gp) not in srv_state:
                srv_state[(ip, gp)] = {
                    "entry": {"ip": ip, "game_port": gp, "query_port": None,
                              "name": "", "error": "未扫描", "online": False,
                              "last_seen": None, "updated_at": int(time.time())},
                    "fails": 0, "slow": False, "dead": False,
                    "last_online": None, "first_seen": int(time.time()),
                    "last_fail_ts": None,
                }
            # 恢复持久化状态(跨重启保活); 首次见到则用 first_seen 兜底
            _pk = "%s|%d" % (ip, gp)
            _pv = _persisted.get(_pk) if _persisted else None
            _st = srv_state[(ip, gp)]
            if isinstance(_pv, dict) and not _st.get("_restored"):
                _st["fails"] = int(_pv.get("fails") or 0)
                _st["slow"] = bool(_pv.get("slow"))
                _st["dead"] = bool(_pv.get("dead"))
                if _pv.get("first_seen"):
                    _st["first_seen"] = int(_pv["first_seen"])
                if _pv.get("last_online"):
                    _st["last_online"] = int(_pv["last_online"])
                if _pv.get("last_fail_ts"):
                    _st["last_fail_ts"] = int(_pv["last_fail_ts"])
                # 对局时长: 恢复地图起点, 避免采集器重启导致计时清零
                if _pv.get("last_map"):
                    _st["last_map"] = str(_pv["last_map"])
                if _pv.get("map_since"):
                    _st["map_since"] = int(_pv["map_since"])
                # 标记已恢复: 后续 tick 不再用启动快照覆盖实时状态(修复 slow/fails 被锁死)
                _st["_restored"] = True
            elif isinstance(_pv, int):
                # 回溯模式: backfill_first_seen() 返回 key -> 首见时间戳(int)
                _st["first_seen"] = _pv

        # 三分类: 快池(每 tick) / 慢池(取模分片) / 死亡池(不轮询, 仅 Steam 可见时探活)
        fast_pool = sorted(k for k in directory
                           if not srv_state[k]["slow"] and not srv_state[k]["dead"])
        slow_pool = sorted(k for k in directory
                           if srv_state[k]["slow"] and not srv_state[k]["dead"])
        dead_pool = sorted(k for k in directory if srv_state[k]["dead"])
        slow_slice = slow_pool[(tick - 1) % SLOW_TICKS_ROUND::SLOW_TICKS_ROUND]

        # 死亡池复活探测(B2): 仅当 (ip, game_port) 重新出现在 discovered.cur.json 中才探一次
        dead_revive_probe = []
        if dead_pool:
            _vis = set()
            try:
                with io.open(CUR_FILE, "r", encoding="utf-8") as fh:
                    _cur = json.load(fh)
                for _s in _cur.get("servers", []):
                    try:
                        _vis.add((_s.get("ip"), int(_s.get("game_port"))))
                    except (TypeError, ValueError):
                        continue
            except (OSError, ValueError, AttributeError):
                pass
            dead_revive_probe = [k for k in dead_pool if k in _vis]

        poll_list = fast_pool + slow_slice + dead_revive_probe

        results, failed = [], []
        now = int(time.time())

        def _poll_one(item):
            ip, gp = item
            st = srv_state.get((ip, gp))
            tmo = 2.0   # 统一 2.0s: 原快池1.2/慢池0.6, 慢池反而更短会形成"进慢池->更难成功->永久滞留"恶性循环
            try:

                return poll_server(ip, gp, port_cache, detect_timeout=tmo)
            except Exception as e:
                return {"ip": ip, "game_port": gp,
                        "error": "poll exception: %s" % e, "online": False}
        if poll_list:
            for (ip, gp), row in zip(poll_list, ex.map(_poll_one, poll_list)):
                key = (ip, gp)
                st = srv_state[key]
                if row.get("online"):
                    if st["dead"]:
                        print("[collector] 复活: %s:%s" % (ip, gp), flush=True)
                    row["last_seen"] = now
                    # ---- 对局时长: 地图名任何变化即视为换局, 重置起点 ----
                    _cur_map = row.get("map") or ""
                    _prev_map = st.get("last_map")
                    if _cur_map != _prev_map:
                        st["last_map"] = _cur_map
                        st["map_since"] = now
                        if _prev_map:
                            print("[collector] 换局 %s:%s %s -> %s"
                                  % (ip, gp, _prev_map, _cur_map), flush=True)
                    elif not st.get("map_since"):
                        st["map_since"] = now
                    row["map_since"] = st.get("map_since")
                    row["map_elapsed_s"] = max(0, now - st["map_since"]) if st.get("map_since") else None
                    st["entry"] = row
                    st["fails"] = 0
                    st["slow"] = False
                    st["dead"] = False          # 复活: 清死亡标记, 回快池
                    st["last_online"] = now
                    results.append(row)
                else:
                    st["fails"] += 1
                    # --- fails 时间衰减: 距上次失败超 5 分钟则减半, 避免历史失败永久拖累 ---
                    _prev_fail = st.get("last_fail_ts")
                    if _prev_fail and (now - _prev_fail) > 300:
                        st["fails"] = max(1, st["fails"] // 2)
                    st["last_fail_ts"] = now
                    # 连续 OFFLINE_TICKS_CONFIRM 次失败才正式标离线; 期间沿用上次成功数据
                    if st["fails"] < OFFLINE_TICKS_CONFIRM:
                        continue
                    if st["fails"] >= FAST_TICKS_FAIL:
                        st["slow"] = True
                    row["last_seen"] = st["last_online"] or (st["entry"] or {}).get("last_seen")
                    st["entry"] = row
                    failed.append(row)

        # ---- 判死检查: 离线满 DEAD_AFTER_SECS 天 -> 标记 dead, 移出轮询池 ----
        newly_dead = 0
        for key in directory:
            st = srv_state.get(key)
            if not st or st["dead"]:
                continue
            if st["entry"].get("online"):
                continue
            base_ts = st["last_online"] or st["first_seen"]
            if base_ts and (now - base_ts) >= DEAD_AFTER_SECS:
                st["dead"] = True
                st["slow"] = False
                newly_dead += 1
        if newly_dead:
            print("[collector] 判死 %d 台 (离线满 %d 天, 移出轮询池, IP 保留)"
                  % (newly_dead, DEAD_AFTER_SECS // 86400), flush=True)

        # 未轮询到的(慢池)服务器: 沿用上次条目, 列表总数保持稳定
        all_entries = [srv_state[k]["entry"] for k in directory]
        # 合并 discovery 快照时间
        last_disc_at = None
        try:
            with io.open(CUR_FILE, "r", encoding="utf-8") as f:
                last_disc_at = json.load(f).get("generated_at")
        except Exception:
            pass

        # 统一注入 IP 地区字段 (覆盖: 在线/离线/慢池沿用/未扫描)
        for e in all_entries:
            g = None
            try:
                g = _GEO.lookup(e["ip"]) if _GEO and e.get("ip") else None
            except Exception:
                g = None
            e["country"] = g["country"] if g else "未知"
            e["country_code"] = g["country_code"] if g else ""
            e["flag"] = g["flag"] if g else ""

        # 注入判死标记: 前端可不改(online 仍为 false), 后端/排障可识别
        for k in directory:
            _st = srv_state.get(k)
            if _st:
                _st["entry"]["dead"] = bool(_st["dead"])

        online_entries = [e for e in all_entries if e.get("online")]
        offline_entries = [e for e in all_entries if not e.get("online")]
        payload = {
            "total": len(directory),
            "online": len(online_entries),
            "offline": len(offline_entries),
            "cycle_s": CYCLE,
            "generated_at": now,
            "last_discovery_at": last_disc_at,
            "servers": all_entries,
            "failed": offline_entries,
        }
        tmp = JSON_FILE + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, JSON_FILE)

        # 历史日志: 本次实际扫描的服务器 (在线/失败)
        bucket = (now // LOG_IV) * LOG_IV
        log_rows = []
        for r in results:
            log_rows.append((
                bucket, r["ip"], r.get("game_port"), r.get("query_port"),
                r.get("name"), r.get("map"), r.get("players"), r.get("max_players"),
                int(r.get("queue") or 0),
                1 if r.get("password") else 0, r.get("os"), r.get("game_mode"),
                r.get("game_version"), r.get("rtt_srv_ms") if r.get("rtt_srv_ms") is not None else None,
                1))
        for r in failed:
            if r.get("ip"):
                log_rows.append((
                    bucket, r["ip"], r.get("game_port"), r.get("query_port"),
                    None, None, None, None, None, None, None, None, None, None, 0))
        if log_rows:
            try:
                write_log(con, bucket, log_rows)
            except sqlite3.Error as e:
                print(f"[collector] 日志写入失败: {e}", flush=True)

        # 每天检查一次, 清理过期日志
        if now - last_prune > 86400:
            cutoff = now - RETENTION_DAYS * 86400
            try:
                cur = con.execute("DELETE FROM server_log WHERE bucket < ?", (cutoff,))
                con.commit()
                print(f"[collector] 日志清理: 删除 {cur.rowcount} 条旧记录", flush=True)
            except sqlite3.Error as e:
                print(f"[collector] 日志清理失败: {e}", flush=True)
            last_prune = now

        # 状态落盘(每 DEAD_STATE_FLUSH 个 tick 一次, 或判死/复活发生时立即落盘)
        if tick % DEAD_STATE_FLUSH == 0 or newly_dead:
            save_state(srv_state)

        n_slow = len(slow_pool)
        print(f"[collector] {time.strftime('%H:%M:%S')} 扫描 {len(results)}/{len(poll_list)} "
              f"(快池{len(fast_pool)} 慢池{n_slow}/本片{len(slow_slice)} 死亡{len(dead_pool)}/探活{len(dead_revive_probe)}) 目录{len(directory)} "
              f"在线{len(online_entries)} 端口缓存{len(port_cache)}", flush=True)
        time.sleep(max(1.0, CYCLE - (time.time() - t0)))


if __name__ == "__main__":
    main()

