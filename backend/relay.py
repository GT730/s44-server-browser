#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Squad44 服务器浏览器中间层
- GET /api/servers              -> 透传采集器 servers.json
- GET /api/s44/stats            -> 历史统计（server_log，1 分钟粒度），供折线图使用
- WS  /ws                       -> 客户端测延迟（手测 A2S）+ 目录新增
- 监听 127.0.0.1:7899，由 nginx 反代
"""
import asyncio, json, os, time, socket, struct, sqlite3, hashlib, io as _io
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageDraw, ImageFont
import aiohttp
from aiohttp import web

BASE = os.path.dirname(os.path.abspath(__file__))
JSON_FILE = os.path.join(BASE, "servers.json")
DIR_FILE = os.path.join(BASE, "servers.dir")
DB_FILE = os.path.join(BASE, "s44.db")
TIMEOUT = 3.5

ROSTER_FILE = os.environ.get("S44_ROSTER_FILE", os.path.join(os.path.dirname(os.path.dirname(BASE)), "s44miku", "roster.json"))
ROSTER_IPPORT = os.environ.get("S44_ROSTER_IPPORT", "202.189.22.132:7780")
ROSTER_AGE_MAX_S = 3600  # roster 超过 60 分钟视为过期



A2S_IPPORT = os.environ.get("S44_VERIFY_IPPORT", "202.189.22.132:7780")


def build_verify():
    """从 servers.json 读取 A2S 人数，返回 verify 结构"""
    try:
        with open(JSON_FILE, "r", encoding="utf-8") as f:
            j = json.load(f)
        ip, gp = A2S_IPPORT.split(":")
        gp = int(gp)
        srv = None
        for s in j.get("servers", []):
            if s.get("ip") == ip and int(s.get("game_port") or 0) == gp:
                srv = s
                break
        if not srv:
            return {"available": False, "error": "no a2s entry"}
        online = bool(srv.get("online"))
        if not online:
            return {"available": False, "error": "a2s offline"}
        a2s_players = srv.get("players")
        a2s_updated = srv.get("updated_at")
        return {
            "available": True,
            "a2sPlayers": a2s_players,
            "a2sMaxPlayers": srv.get("max_players"),
            "a2sQueue": srv.get("queue"),
            "a2sUpdatedAt": a2s_updated,
        }
    except Exception as e:
        return {"available": False, "error": str(e)[:120]}


INFO_REQ = b"\xff\xff\xff\xffTSource Engine Query\x00"

_POOLS = {
    "b1h": 3600,
    "b3h": 10800,
    "b6h": 21600,
    "b12h": 43200,
    "b1d": 86400,
    "b3d": 259200,
    "b7d": 604800,
    "b1mo": 2592000,
}

_STATS_POLICY = {
    "default": {
        "players": {"mode": "bucket", "window": 0.08},
        "rtt": {"mode": "bucket", "window": 0.08},
        "map": {"mode": "runs"},
    },
    "b1h": {
        "players": {"mode": "bucket", "window": 0.05},
        "rtt": {"mode": "bucket", "window": 0.05},
        "map": {"mode": "runs"},
    },
    "b3h": {
        "players": {"mode": "bucket", "window": 0.06},
        "rtt": {"mode": "bucket", "window": 0.06},
        "map": {"mode": "runs"},
    },
    "b6h": {
        "players": {"mode": "bucket", "window": 0.06},
        "rtt": {"mode": "bucket", "window": 0.06},
        "map": {"mode": "runs"},
    },
    "b12h": {
        "players": {"mode": "bucket", "window": 0.07},
        "rtt": {"mode": "bucket", "window": 0.07},
        "map": {"mode": "runs"},
    },
    "b1d": {
        "players": {"mode": "bucket", "window": 0.08},
        "rtt": {"mode": "bucket", "window": 0.08},
        "map": {"mode": "runs"},
    },
    "b3d": {
        "players": {"mode": "bucket", "window": 0.10},
        "rtt": {"mode": "bucket", "window": 0.10},
        "map": {"mode": "runs"},
    },
    "b7d": {
        "players": {"mode": "bucket", "window": 0.12},
        "rtt": {"mode": "bucket", "window": 0.12},
        "map": {"mode": "runs"},
    },
}


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, loop):
        self.loop = loop
        self.fut = loop.create_future()
        self.tr = None

    def connection_made(self, tr):
        self.tr = tr

    def datagram_received(self, data, addr):
        if not self.fut.done():
            self.fut.set_result((data, time.perf_counter()))


def _edf_game_port(data):
    """从 A2S_INFO 响应中提取 EDF 自报 game_port（若有）。"""
    try:
        if not data or len(data) < 6 or data[4] != 0x49:
            return None
        off = 5 + 1  # header + protocol
        for _ in range(5):  # name/map/folder/game/version 前的 5 个字符串
            off = data.index(0, off) + 1
        off += 9  # appid2 + players1 + max1 + bots1 + stype1 + os1 + pw1 + vac1
        if off >= len(data):
            return None
        off = data.index(0, off) + 1  # 版本字符串
        if off >= len(data):
            return None
        edf = data[off]
        if edf & 0x80:
            return struct.unpack_from("<H", data, off + 1)[0]
    except (ValueError, IndexError, struct.error):
        pass
    return None


async def a2s_rtt(loop, ip, port, timeout=TIMEOUT):
    """发 A2S_INFO（带 challenge 重试），返回 (rtt_ms, 是否有效响应, EDF自报game_port)。"""
    proto = _Proto(loop)
    tr, _ = await loop.create_datagram_endpoint(lambda: proto, remote_addr=None, family=socket.AF_INET)
    t0 = time.perf_counter()
    tr.sendto(INFO_REQ, (ip, port))
    try:
        data, _ = await asyncio.wait_for(proto.fut, timeout)
        if len(data) >= 5 and data[:4] == b"\xff\xff\xff\xff":
            if data[4] == 0x49:
                return (time.perf_counter() - t0) * 1000, True, _edf_game_port(data)
            if data[4] == 0x41 and len(data) >= 9:
                proto.fut = loop.create_future()
                tr.sendto(INFO_REQ + data[5:9], (ip, port))
                try:
                    d2, _ = await asyncio.wait_for(proto.fut, timeout)
                    ok = (d2[4] == 0x49) if (len(d2) >= 5) else False
                    return (time.perf_counter() - t0) * 1000, ok, (_edf_game_port(d2) if ok else None)
                except asyncio.TimeoutError:
                    return (time.perf_counter() - t0) * 1000, False, None
        return None, False, None
    except asyncio.TimeoutError:
        return None, False, None
    finally:
        tr.close()


def query_port_candidates(gp):
    seen = []
    for p in (gp, gp + 1, gp - 1, gp + 10, gp - 10, gp + 20, gp - 20, gp + 2, gp - 2,
              27165, 27015, 27016, 27167, 27017, 27005,
              10027, 10037, 10047, 10057, 10067, 10077, 37015, 37025, 37005):
        if p not in seen:
            seen.append(p)
    return seen


async def detect_query_port(loop, ip, game_port, timeout=1.0):
    for p in query_port_candidates(game_port):
        rtt, ok, egp = await a2s_rtt(loop, ip, p, timeout)
        if ok and (egp is None or int(egp) == int(game_port)):
            return p, rtt
    return None, None


def socket_ip_ok(s):
    import ipaddress
    return str(ipaddress.ip_address(s))


async def handle_ws(request):
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    loop = asyncio.get_event_loop()
    try:
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                print("[ws] recv:", str(msg.data)[:120], flush=True)
                try:
                    req = json.loads(msg.data)
                except json.JSONDecodeError:
                    await ws.send_json({"type": "error", "error": "bad json"})
                    continue
                t = req.get("type")
                if t == "ping":
                    ip = req.get("ip")
                    qp = req.get("query_port")
                    gp = req.get("game_port")
                    if not ip:
                        await ws.send_json({"type": "pong", "ok": False, "error": "no ip"})
                        continue
                    try:
                        ip = socket_ip_ok(str(ip))
                    except ValueError:
                        await ws.send_json({"type": "pong", "ok": False, "error": "bad ip"})
                        continue
                    if qp:
                        port = int(qp)
                        rtt, ok, egp = await a2s_rtt(loop, ip, port, TIMEOUT)
                        if gp and egp is not None and ok and int(egp) != int(gp):
                            port2, rtt2 = await detect_query_port(loop, ip, int(gp))
                            if port2 is not None:
                                port, rtt, ok = port2, rtt2, True
                            else:
                                ok = False
                        print("[wsping]", ip, port, "rtt=", rtt, "ok=", ok, flush=True)
                    else:
                        port, rtt = await detect_query_port(loop, ip, int(gp) if gp else 7780)
                        ok = port is not None
                    await ws.send_json({"type": "pong", "ok": bool(ok),
                                        "rtt_ms": round(rtt, 1) if rtt else None,
                                        "query_port": port,
                                        "game_port": int(gp) if gp else None})
                elif t == "add":
                    ip = req.get("ip"); port = req.get("port")
                    try:
                        ip = socket_ip_ok(str(ip)); port = int(port)
                    except (ValueError, TypeError):
                        await ws.send_json({"type": "added", "ok": False, "error": "bad ip/port"})
                        continue
                    line = f"{ip}:{port}   # 用户网页添加"
                    with open(DIR_FILE, "a", encoding="utf-8") as f:
                        f.write("\n" + line)
                    await ws.send_json({"type": "added", "ok": True, "line": line,
                                        "note": "已加入目录，约 30s 后出现在列表。"})
                else:
                    await ws.send_json({"type": "error", "error": "unknown type"})
            elif msg.type == aiohttp.WSMsgType.ERROR:
                print("[ws] ws error msg, break", flush=True)
                break
    except Exception as e:
        import traceback
        print("[ws] handler exception:", repr(e), flush=True)
        traceback.print_exc()
        try:
            await ws.send_json({"type": "error", "error": str(e)})
        except Exception:
            pass
    finally:
        print("[ws] closing", flush=True)
        return ws


def _db_read(q, args=()):
    con = sqlite3.connect(DB_FILE, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(q, args).fetchall()
    finally:
        con.close()


def get_stats(ip, timespan, gp=None):
    secs = _POOLS.get(timespan, 604800)
    now = time.time()
    since_bucket = (int(now) // 60) * 60
    from_bucket = since_bucket - secs
    if gp is not None:
        q = "SELECT bucket, players, max_players, queue, rtt_srv_ms, map, online FROM server_log WHERE ip = ? AND game_port = ? AND bucket >= ? ORDER BY bucket ASC"
        rows = _db_read(q, (ip, gp, from_bucket))
    else:
        q = "SELECT bucket, players, max_players, queue, rtt_srv_ms, map, online FROM server_log WHERE ip = ? AND bucket >= ? ORDER BY bucket ASC"
        rows = _db_read(q, (ip, from_bucket))
    count_pts = []
    rtt_pts = []
    map_runs = []
    run = None
    for r in rows:
        x = int(r["bucket"])
        players = (r["players"] or 0) + (r["queue"] or 0)
        count_pts.append((x, players, r["online"]))
        if r["rtt_srv_ms"] is not None:
            rtt_pts.append((x, r["rtt_srv_ms"], r["online"]))
        m = r["map"]
        if m:
            flat = m.split("/")[0]
            if run is None:
                run = {"name": flat, "start": x, "end": x}
            elif flat == run["name"]:
                run["end"] = x
            else:
                if run["start"] < run["end"]:
                    map_runs.append({"name": run["name"], "start": run["start"], "end": run["end"]})
                run = {"name": flat, "start": x, "end": x}
    if run and run["start"] < run["end"]:
        map_runs.append({"name": run["name"], "start": run["start"], "end": run["end"]})
    return {"players": count_pts, "rtt": rtt_pts, "map_runs": map_runs}


def build_stats(ip, timespan, gp=None):
    r = get_stats(ip, timespan, gp)
    series = []
    if r["players"]:
        series.append({"name": "count", "points": [{"x": x, "y": p} for x, p, on in r["players"]]})
    if r["rtt"]:
        series.append({"name": "rtt", "points": [{"x": x, "y": v} for x, v, on in r["rtt"]]})
    series.append({"name": "map_runs", "events": r["map_runs"]})
    return {
        "ok": True,
        "ip": ip,
        "game_port": gp,
        "bucket_s": 60,
        "generated_at": int(time.time()),
        "series": series,
    }


# ---- 数据库查询专用线程池 (2026-10-21 方案F) ----
# 默认 executor 有 min(32,CPU+4)=12 线程, 并发时多个 30 天全表扫描互相抢磁盘 IO,
# 实测 8 并发最慢达 25s。限制为 2 并发让查询排队串行, 避免 IO 风暴, 使最坏情况可预测(~5.6s)。
# 仅用于 DB 查询(build_total/build_stats/build_stats_csv); 图片渲染仍走默认池。
_DB_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="db")

# ---- /api/s44/total 结果缓存 (数据 60s 才更新, 缓存 30s 安全) ----
_TOTAL_CACHE = {}          # timespan -> (expire_ts, result)
_TOTAL_CACHE_TTL = 55   # 2026-10-21: 原 30s 与前端 30s 轮询同步导致缓存必然过期, 改为 55s(数据 60s 更新, 误差仍<1min)
_TOTAL_CACHE_MAX = 16      # 上限, 防止 timespan 异常值撑爆


def _total_cache_get(timespan):
    ent = _TOTAL_CACHE.get(timespan)
    if ent and ent[0] > time.time():
        return ent[1]
    return None


def _total_cache_put(timespan, result):
    if len(_TOTAL_CACHE) >= _TOTAL_CACHE_MAX:
        _TOTAL_CACHE.clear()
    _TOTAL_CACHE[timespan] = (time.time() + _TOTAL_CACHE_TTL, result)


def build_total(timespan):
    """全服在线总人数曲线: 每个 60s 桶对在线行 players 求和; 峰值独立按窗口计算(修复 3 天/1 月峰值被截断问题).

    性能优化(2026-10-21):
    - 原实现跑两条 SQL(峰值一遍 + 曲线一遍), 同一 30 天窗口扫两次;
      改为一次扫描取回全部 bucket 聚合, 在内存里同时算峰值与曲线, 语义完全不变。
    - 配合 idx_log_bucket_players(bucket, players) 索引, 避免全表扫描。
    - 外层加 30s 结果缓存, 吸收前端重复请求。
    """
    cached = _total_cache_get(timespan)
    if cached is not None:
        return cached

    secs = _POOLS.get(timespan, 2592000)
    now = int(time.time())
    cur_bucket = (now // 60) * 60
    # 固定取 30 天聚合桶, 一次查询同时算三个窗口峰值与目标曲线
    cut_base = cur_bucket - 2592000
    cut_1h = cur_bucket - 3600
    cut_3d = cur_bucket - 259200
    cut_req = cur_bucket - secs

    # 单次扫描: 取 30 天全部 bucket 聚合值(峰值口径与曲线口径统一用这一份)
    rows = _db_read(
        "SELECT bucket, SUM(COALESCE(players,0) + COALESCE(queue,0)) AS s FROM server_log "
        "WHERE bucket >= ? AND players IS NOT NULL GROUP BY bucket ORDER BY bucket ASC",
        (cut_base,))

    # 内存中分离: 窗口内峰值(b1h/b3d/b1mo) 与 请求窗口曲线
    pB1H = pB3D = pB1MO = 0
    pts = []
    for r in rows:
        b = int(r[0])
        s = int(r[1] or 0)
        if b >= cut_1h and s > pB1H:
            pB1H = s
        if b >= cut_3d and s > pB3D:
            pB3D = s
        if s > pB1MO:
            pB1MO = s
        if b >= cut_req:
            pts.append({"x": b, "y": s})
    peaks = {"b1h": pB1H, "b3d": pB3D, "b1mo": pB1MO}

    result = {
        "ok": True,
        "bucket_s": 60,
        "generated_at": now,
        "series": [{"name": "total", "points": pts}],
        "peaks": peaks,
    }
    _total_cache_put(timespan, result)
    return result



def build_stats_csv(ip, timespan, gp=None):
    """导出CSV: timestamp,players,queue,map,mode"""
    secs = _POOLS.get(timespan, 604800)
    now = int(time.time())
    cur_bucket = (now // 60) * 60
    from_bucket = cur_bucket - secs
    if gp:
        q = ("SELECT bucket, players, queue, map, game_mode FROM server_log "
             "WHERE ip = ? AND game_port = ? AND bucket >= ? ORDER BY bucket ASC")
        rows = _db_read(q, (ip, gp, from_bucket))
    else:
        q = ("SELECT bucket, players, queue, map, game_mode FROM server_log "
             "WHERE ip = ? AND bucket >= ? ORDER BY bucket ASC")
        rows = _db_read(q, (ip, from_bucket))
    lines = ["timestamp,fetched_at,players,queue,map,game_mode"]
    import datetime as _dt
    for r in rows:
        ts = _dt.datetime.fromtimestamp(int(r["bucket"])).strftime("%Y-%m-%d %H:%M:%S")
        players = int(r["players"] or 0)
        queue = int(r["queue"] or 0)
        m = (r["map"] or "").replace(",", "/").replace('"', "'")
        mode = (r["game_mode"] or "").replace(",", "/").replace('"', "'")
        lines.append('"%s","%s",%d,%d,"%s","%s"' % (ts, ts, players, queue, m, mode))
    return "\ufeff" + "\n".join(lines)

async def handle_stats_csv(request):
    ip = (request.query.get("ip") or "").strip()
    timespan = request.query.get("timespan", "b7d")
    gp_raw = (request.query.get("gp") or "").strip()
    gp = None
    if gp_raw:
        try: gp = int(gp_raw)
        except ValueError: return web.json_response({"ok": False, "error": "bad gp"}, status=400)
    if not ip:
        return web.json_response({"ok": False, "error": "missing ip param"}, status=400)
    try:
        ip = socket_ip_ok(ip)
    except ValueError:
        return web.json_response({"ok": False, "error": "bad ip"}, status=400)
    if timespan not in _POOLS:
        timespan = "b7d"
    loop = asyncio.get_event_loop()
    try:
        body = await loop.run_in_executor(_DB_EXECUTOR, build_stats_csv, ip, timespan, gp)
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)
    return web.Response(text=body, content_type="text/csv", charset="utf-8")

async def handle_total(request):
    timespan = request.query.get("timespan", "b1h")
    if timespan not in _POOLS:
        timespan = "b1h"
    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(_DB_EXECUTOR, build_total, timespan)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return web.json_response({"ok": False, "error": str(e)}, status=500)
    return web.json_response(result)

async def handle_stats(request):
    ip = request.query.get("ip", "").strip()
    timespan = request.query.get("timespan", "b7d")
    gp_raw = request.query.get("gp", "").strip()
    gp = None
    if gp_raw:
        try:
            gp = int(gp_raw)
        except ValueError:
            return web.json_response({"ok": False, "error": "bad gp"}, status=400)
    if not ip:
        return web.json_response({"ok": False, "error": "missing ip param"}, status=400)
    try:
        ip = socket_ip_ok(ip)
    except ValueError:
        return web.json_response({"ok": False, "error": "bad ip"}, status=400)
    if timespan not in _POOLS:
        timespan = "b7d"
    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(_DB_EXECUTOR, build_stats, ip, timespan, gp)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return web.json_response({"ok": False, "error": str(e)}, status=500)
    return web.json_response(result)




# ============ 服务端统计图渲染 /api/s44/chart-image ============
CHART_CACHE_DIR = os.path.join(BASE, "chart_cache")
CHART_CACHE_TTL = 1800          # 30 分钟
CHART_DAILY_LIMIT = 3           # 每人每天 3 张

def _chart_cache_key(ip, gp, timespan):
    return hashlib.sha1(("%s|%s|%s" % (ip, gp, timespan)).encode()).hexdigest()

def _chart_rate_check(ip):
    """按请求来源 IP 记数, 每天最多 CHART_DAILY_LIMIT 次"""
    try:
        os.makedirs(CHART_CACHE_DIR, exist_ok=True)
        f_day = os.path.join(CHART_CACHE_DIR, "rate-%s.json" % time.strftime("%Y%m%d"))
        try:
            rates = json.load(open(f_day, encoding="utf-8"))
        except Exception:
            rates = {}
        key = hashlib.sha1(ip.encode()).hexdigest()[:12]
        n = int(rates.get(key, 0))
        return n, rates, key
    except Exception:
        return 0, {}, ""

def _chart_bump_rate(ip):
    n, rates, key = _chart_rate_check(ip)
    rates[key] = n + 1
    try:
        f_day = os.path.join(CHART_CACHE_DIR, "rate-%s.json" % time.strftime("%Y%m%d"))
        json.dump(rates, open(f_day, "w", encoding="utf-8"))
    except Exception:
        pass

def _load_zh_font():
    for p in [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
        try:
            return ImageFont.truetype(p, 20)
        except Exception:
            pass
    return ImageFont.load_default()

def render_chart_png(ip, gp, timespan, scale=1.0, theme="dark"):
    """生成该服务器统计曲线 PNG。scale=2 => 2K高清; theme=dark/light。返回 bytes"""
    import datetime as _dt
    r = build_stats(ip, timespan, gp)
    series = r.get("series") or []
    pts = []
    map_runs = []
    for s in series:
        if s.get("name") == "count" and s.get("points"):
            pts = s["points"]
        if s.get("name") == "map_runs":
            map_runs = s.get("events") or []

    sc = 1.0 if scale < 1.0 else scale
    W, H = int(2000 * sc), int(960 * sc)

    # ---- 主题配色 ----
    if theme == "light":
        PAL = {
            "bg": "#f4f7fb", "panel": "#ffffff", "grid": "#e3e9f2", "axis": "#c3d0e2",
            "title": "#1c2940", "sub": "#5a6b87", "line": "#2e8b57", "line_fill": "rgba(46,139,87,0.15)"
        }
        bands = ["#2ec4b6", "#ffb454", "#5aa7ff", "#b18cff", "#41e08d", "#ff6d6d"]
    else:
        PAL = {
            "bg": "#0a1120", "panel": "#0f1930", "grid": "#1d2b47", "axis": "#2a3c60",
            "title": "#e9f0fa", "sub": "#8294b0", "line": "#67c23a", "line_fill": "rgba(103,194,58,0.12)"
        }
        bands = ["#2ec4b6", "#ffb454", "#5aa7ff", "#b18cff", "#41e08d", "#ff6d6d"]

    img = Image.new("RGB", (W, H), PAL["bg"])
    d = ImageDraw.Draw(img, "RGBA")

    def font_of(px):
        for p in [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
            try: return ImageFont.truetype(p, max(10, int(px * sc)))
            except Exception: pass
        return ImageFont.load_default()
    f_title = font_of(30)
    f_sub   = font_of(18)
    f_axis  = font_of(15)

    # ---- 网格式背景(淡网格) ----
    grid_step = max(40, int(72 * sc))
    for gx in range(0, W + grid_step, grid_step):
        d.line([(gx, 0), (gx, H)], fill=PAL["grid"], width=1)
    for gy in range(0, H + grid_step, grid_step):
        d.line([(0, gy), (W, gy)], fill=PAL["grid"], width=1)

    # ---- 顶部标题栏 ----
    pad = int(46 * sc)
    title_line = ip + ((":" + str(gp)) if gp else "")
    d.text((pad, int(22 * sc)), "Squad44 服务器统计 · " + title_line, fill=PAL["title"], font=f_title)
    span_label = {"b1h":"最近1小时","b3h":"最近3小时","b6h":"最近6小时","b12h":"最近12小时","b1d":"最近24小时","b3d":"最近3天","b7d":"最近7天","b1mo":"最近1月"}.get(timespan, timespan)
    d.text((pad, int(64 * sc)), span_label, fill=PAL["sub"], font=f_sub)

    # ---- 图表区 ----
    padT = int(110 * sc); padB = int(70 * sc)
    cw, ch = W - 2 * pad, H - padT - padB

    # 卡片背景
    d.rounded_rectangle([(int(22*sc), padT-int(8*sc)), (W-int(22*sc), H-int(18*sc))],
                        radius=int(14*sc), fill=PAL["panel"])
    d.rounded_rectangle([(int(22*sc), padT-int(8*sc)), (W-int(22*sc), H-int(18*sc))],
                        radius=int(14*sc), outline=PAL["axis"], width=1)

    if pts and len(pts) > 1:
        xs = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]
        x0, x1 = min(xs), max(xs)
        y1max = max(ys)
        ymax = max(10, int(y1max * 1.2) + 1)
        def tx(x): return pad + int((x - x0) / max(1, (x1 - x0)) * (cw - 2*pad))
        def ty(y): return padT + int((1 - y / ymax) * ch)

        # 横向网格 + Y 刻度(0 到 ymax, 约6档)
        nTicks = 6
        for i in range(nTicks + 1):
            gv = int(ymax * i / nTicks)
            yy = ty(gv)
            d.line([(pad, yy), (pad + cw - 2*pad, yy)], fill=PAL["grid"])
            d.text((pad - int(8*sc), yy - int(9*sc)), str(gv), fill=PAL["sub"], anchor="ra", font=f_axis)

        # 地图色带(先画在最底, 半透明)
        if map_runs:
            for idx, m in enumerate(map_runs):
                try:
                    s_ts = int(m.get("start") or 0); e_ts = int(m.get("end") or 0)
                    if s_ts < x0: s_ts = x0
                    if e_ts > x1: e_ts = x1
                    if e_ts <= s_ts: continue
                    bx0, bx1 = tx(s_ts), tx(e_ts)
                    col = bands[idx % len(bands)]
                    d.rectangle([(bx0, padT), (bx1, padT + ch)], fill=col + "22")
                    nm = str(m.get("name") or "")
                    if nm and (bx1 - bx0) > int(52*sc):
                        d.text((bx0 + int(6*sc), padT + int(4*sc)), nm, fill=col, font=f_axis)
                except Exception:
                    continue

        # 面积填充 + 曲线
        line_pts = [(tx(p["x"]), ty(p["y"])) for p in pts]
        fill_pts = [(line_pts[0][0], padT + ch)] + line_pts + [(line_pts[-1][0], padT + ch)]
        try:
            d.polygon(fill_pts, fill=PAL["line_fill"])
        except Exception:
            pass
        if len(line_pts) > 1:
            d.line(line_pts, fill=PAL["line"], width=max(3, int(4*sc)))

        # 左右轴
        d.line([(pad, padT), (pad, padT + ch)], fill=PAL["axis"])
        d.line([(pad, padT + ch), (pad + cw - 2*pad, padT + ch)], fill=PAL["axis"])

        # X 轴刻度(最多 7 个)
        steps = 6
        for i in range(steps + 1):
            ts = x0 + int((x1 - x0) * i / steps)
            xx = tx(ts)
            lbl = _dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
            d.text((xx, padT + ch + int(8*sc)), lbl, fill=PAL["sub"], anchor="ma", font=f_axis)
    else:
        d.text((W/2, H/2), "无数据", fill=PAL["sub"], anchor="mm", font=f_sub)

    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()

async def handle_chart_image(request):
    ip = (request.query.get("ip") or "").strip()
    gp_s = (request.query.get("gp") or "").strip()
    timespan = request.query.get("timespan", "b1d")
    scale_s = (request.query.get("scale") or "1").strip()
    try: scale = float(scale_s)
    except ValueError: scale = 1.0
    if scale < 1.0 or scale > 3.0: scale = 1.0
    theme = (request.query.get("theme") or "dark").strip()
    if theme not in ("dark", "light"): theme = "dark"
    gp = None
    if gp_s:
        try: gp = int(gp_s)
        except ValueError: return web.json_response({"ok": False, "error": "bad gp"}, status=400)
    if not ip:
        return web.json_response({"ok": False, "error": "missing ip param"}, status=400)
    is_total = (ip == "total")
    if not is_total:
        try:
            ip = socket_ip_ok(ip)
        except ValueError:
            return web.json_response({"ok": False, "error": "bad ip"}, status=400)
    if timespan not in _POOLS:
        timespan = "b1d"
    # 1) 客户端限流
    client_ip = request.remote or "?"
    if client_ip in ("127.0.0.1", "::1", "localhost"):
        n = 0
    else:
        n, rates, key = _chart_rate_check(client_ip)
    if n >= CHART_DAILY_LIMIT:
        return web.json_response({"ok": False, "error": "每日生成次数已达上限(%d)" % CHART_DAILY_LIMIT}, status=429)
    # 2) 缓存
    total_flag = "T" if is_total else "S"
    ckey = _chart_cache_key(ip, gp, str(timespan) + "|" + total_flag + "|s" + str(scale) + "|" + theme)
    os.makedirs(CHART_CACHE_DIR, exist_ok=True)
    cf = os.path.join(CHART_CACHE_DIR, ckey + ".png")
    try:
        if os.path.exists(cf) and (time.time() - os.path.getmtime(cf)) < CHART_CACHE_TTL:
            data = open(cf, "rb").read()
            return web.Response(body=data, content_type="image/png")
    except Exception:
        pass
    # 3) 渲染
    loop = asyncio.get_event_loop()
    try:
        if is_total:
            data = await loop.run_in_executor(None, render_total_png, timespan, scale, theme)
        else:
            data = await loop.run_in_executor(None, render_chart_png, ip, gp, timespan, scale, theme)
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)
    try:
        with open(cf, "wb") as fo:
            fo.write(data)
    except Exception:
        pass
    # 4) 记数
    _chart_bump_rate(client_ip)
    return web.Response(body=data, content_type="image/png")


def render_total_png(timespan, scale=1.0, theme="dark"):
    """全服在线总人数曲线 PNG"""
    import datetime as _dt
    r = build_total(timespan)
    pts = []
    if isinstance(r, dict) and r.get("series"):
        for s in r["series"]:
            if s.get("name") in ("count", "total", "players") and s.get("points"):
                pts = s["points"]
    # 兼容可能的扁平结构
    if not pts and isinstance(r, dict) and isinstance(r.get("points"), list):
        pts = r["points"]

    sc = 1.0 if scale < 1.0 else scale
    W, H = int(2000 * sc), int(960 * sc)
    if theme == "light":
        PAL = {"bg":"#f4f7fb","panel":"#ffffff","grid":"#e3e9f2","axis":"#c3d0e2","title":"#1c2940","sub":"#5a6b87","line":"#2e8b57","line_fill":"rgba(46,139,87,0.15)"}
    else:
        PAL = {"bg":"#0a1120","panel":"#0f1930","grid":"#1d2b47","axis":"#2a3c60","title":"#e9f0fa","sub":"#8294b0","line":"#67c23a","line_fill":"rgba(103,194,58,0.12)"}
    img = Image.new("RGB", (W, H), PAL["bg"])
    d = ImageDraw.Draw(img, "RGBA")
    def font_of(px):
        for p in [r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"]:
            try: return ImageFont.truetype(p, max(10, int(px*sc)))
            except Exception: pass
        return ImageFont.load_default()
    f_title, f_sub, f_axis = font_of(30), font_of(18), font_of(15)
    grid_step = max(40, int(72*sc))
    for gx in range(0, W+grid_step, grid_step): d.line([(gx,0),(gx,H)], fill=PAL["grid"])
    for gy in range(0, H+grid_step, grid_step): d.line([(0,gy),(W,gy)], fill=PAL["grid"])
    pad = int(46*sc)
    d.text((pad, int(22*sc)), "全部服务器在线总人数", fill=PAL["title"], font=f_title)
    span_label = {"b1h":"最近1小时","b3h":"最近3小时","b6h":"最近6小时","b12h":"最近12小时","b1d":"最近24小时","b3d":"最近3天","b7d":"最近7天","b1mo":"最近1月"}.get(timespan, timespan)
    d.text((pad, int(64*sc)), span_label, fill=PAL["sub"], font=f_sub)
    padT = int(110*sc); padB = int(70*sc)
    cw, ch = W - 2*pad, H - padT - padB
    d.rounded_rectangle([(int(22*sc), padT-int(8*sc)), (W-int(22*sc), H-int(18*sc))], radius=int(14*sc), fill=PAL["panel"])
    d.rounded_rectangle([(int(22*sc), padT-int(8*sc)), (W-int(22*sc), H-int(18*sc))], radius=int(14*sc), outline=PAL["axis"])
    if pts and len(pts) > 1:
        xs = [p["x"] for p in pts]; ys = [p["y"] for p in pts]
        x0, x1 = min(xs), max(xs)
        ymax = max(10, int(max(ys)*1.2)+1)
        def tx(x): return pad + int((x-x0)/max(1,(x1-x0))*(cw-2*pad))
        def ty(y): return padT + int((1-y/ymax)*ch)
        for i in range(7):
            gv = int(ymax*i/6); yy = ty(gv)
            d.line([(pad,yy),(pad+cw-2*pad,yy)], fill=PAL["grid"])
            d.text((pad-int(8*sc), yy-int(9*sc)), str(gv), fill=PAL["sub"], anchor="ra", font=f_axis)
        line_pts = [(tx(p["x"]), ty(p["y"])) for p in pts]
        fill_pts = [(line_pts[0][0], padT+ch)] + line_pts + [(line_pts[-1][0], padT+ch)]
        try: d.polygon(fill_pts, fill=PAL["line_fill"])
        except Exception: pass
        d.line(line_pts, fill=PAL["line"], width=max(3,int(4*sc)))
        d.line([(pad,padT),(pad,padT+ch)], fill=PAL["axis"])
        d.line([(pad,padT+ch),(pad+cw-2*pad,padT+ch)], fill=PAL["axis"])
        steps = 6
        for i in range(steps+1):
            ts = x0 + int((x1-x0)*i/steps); xx = tx(ts)
            lbl = _dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
            d.text((xx, padT+ch+int(8*sc)), lbl, fill=PAL["sub"], anchor="ma", font=f_axis)
    else:
        d.text((W/2,H/2), "无数据", fill=PAL["sub"], anchor="mm", font=f_sub)
    buf = _io.BytesIO(); img.save(buf, format="PNG"); return buf.getvalue()

async def handle_roster(request):
    ip = (request.query.get("ip", "") or "").strip()
    gp = (request.query.get("gp", "") or "").strip()
    want = (ip + (":" + gp if gp else "")) if ip else ROSTER_IPPORT
    if want != ROSTER_IPPORT.split(":", 1)[0] and want != ROSTER_IPPORT:
        return web.json_response({"error": "roster unavailable", "ip": want}, status=404)
    try:
        with open(ROSTER_FILE, "r", encoding="utf-8") as f:
            body = f.read()
    except OSError:
        return web.json_response({"error": "roster not ready"}, status=503)
    try:
        d = json.loads(body)
        age = None
        ca = d.get("collectedAt")
        if ca:
            age = (time.time() - float(ca) / 1000.0)
        if age is not None and age > ROSTER_AGE_MAX_S:
            return web.json_response({"error": "roster stale", "ageSeconds": round(age, 1)}, status=502)
    except ValueError:
        return web.json_response({"error": "bad roster"}, status=502)
    try:
        d2 = json.loads(body)
        d2["verify"] = build_verify()
        body = json.dumps(d2, ensure_ascii=False)
    except ValueError:
        pass
    return web.Response(text=body, content_type="application/json",
                        headers={"Cache-Control": "no-store"})


async def handle_api(request):
    try:
        with open(JSON_FILE, "r", encoding="utf-8") as f:
            body = f.read()
    except OSError:
        return web.json_response({"error": "collector not ready"}, status=503)
    return web.Response(text=body, content_type="application/json",
                        headers={"Cache-Control": "no-store"})


async def main():
    app = web.Application()
    app.router.add_get("/api/servers", handle_api)
    app.router.add_get("/api/s44/stats", handle_stats)
    app.router.add_get("/api/s44/total", handle_total)
    app.router.add_get("/api/s44/roster", handle_roster)
    app.router.add_get("/api/s44/chart-image", handle_chart_image)
    app.router.add_get("/api/s44/stats-csv", handle_stats_csv)
    app.router.add_get("/ws", handle_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    host = os.environ.get("S44_RELAY_HOST", "127.0.0.1")
    port = int(os.environ.get("S44_RELAY_PORT", "7899"))
    site = web.TCPSite(runner, host, port)
    await site.start()
    print("[relay] listening %s:%d" % (host, port), flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
