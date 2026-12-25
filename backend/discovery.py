# -*- coding: utf-8 -*-
"""Squad44 服务器发现: Steam API 全量抓取, 结果按时间戳存档, 只增不删合并清单.

需要 Steam Web API key：设置环境变量 STEAM_API_KEY，或写入 backend/steam_key.txt。
"""
import sys, json, urllib.request, urllib.error, time, io, re, os, string, random
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE = os.path.dirname(os.path.abspath(__file__))
CUR_FILE = os.path.join(BASE, "discovered.cur.json")   # 最近一次抓取的完整结果(当前可见列表)
SNAP_DIR = os.path.join(BASE, "discovery_snap")        # 每次抓取存档目录
HIST_FILE = os.path.join(BASE, "discovered.full.list") # 合并清单: 只增不删
RETENTION = 90  # 存档保留天数

ENTRY_RE = re.compile(r"^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)[:\s]+(\d+)\s*$")
FULL_RE = re.compile(r"^#.*$|^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)[:\s]+(\d+)(\s+#\s*(.*))?$")
ADDR_RE = re.compile(r"^([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+):([0-9]+)$")


def load_steam_key():
    """STEAM_API_KEY env var first; fallback to backend/steam_key.txt (gitignored)."""
    key = os.environ.get("STEAM_API_KEY", "").strip()
    if key:
        return key
    with open(os.path.join(BASE, "steam_key.txt"), encoding="ascii") as f:
        return f.read().strip()


def fetch_all():
    key = load_steam_key()
    all_servers = []
    offset = 0
    limit = 500
    while True:
        url = ("https://api.steampowered.com/IGameServersService/GetServerList/v1/"
               "?key=%s&filter=%%5Cappid%%5C736220&limit=%d&offset=%d" % (key, limit, offset))
        req = urllib.request.Request(url, headers={"accept": "application/json"})
        for attempt in range(3):
            try:
                d = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
                break
            except urllib.error.HTTPError as e:
                print("HTTP", e.code, "|", e.read(200).decode("utf-8", "replace"), flush=True)
                return None
            except Exception as e:
                print("抓取失败 尝试", attempt + 1, ":", type(e).__name__, flush=True)
                time.sleep(3)
        else:
            print("请求多次失败, 本次放弃抓取", flush=True)
            return None
        servers = d.get("response", {}).get("servers", [])
        if not servers:
            break
        all_servers.extend(servers)
        print("  offset %d -> 本页 %d 台, 累计 %d" % (offset, len(servers), len(all_servers)), flush=True)
        if len(servers) < limit:
            break
        offset += limit
        time.sleep(0.5)
    return all_servers


def parse_raw(servers):
    seen = {}
    for s in servers:
        addr = s.get("addr", "")
        m_addr = ADDR_RE.match(addr or "")
        if not m_addr:
            continue
        ip = m_addr.group(1)
        gp = s.get("gameport") or int(m_addr.group(2))
        try:
            gp = int(gp)
        except (TypeError, ValueError):
            continue
        if not 1 <= gp <= 65535:
            continue
        name = (s.get("name") or "").strip().replace("\n", " ")[:80]
        seen[(ip, gp)] = name
    return seen


def read_entries(path):
    """读取服务清单文件, 返回 [(ip, gp, comment)]."""
    out = []
    try:
        for line in io.open(path, encoding="utf-8"):
            m = ENTRY_RE.match(line.strip())
            if m:
                out.append((m.group(1), int(m.group(2)), ""))
    except OSError:
        pass
    return out


def read_full(path):
    """读取合并清单(ip:gp + 注释), 返回 {key: (comment, first_seen, last_seen)}."""
    out = {}
    try:
        now = time.time()
        for line in io.open(path, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = FULL_RE.match(line)
            if not m:
                continue
            comment = (m.group(4) or "").strip()
            out[(m.group(1), int(m.group(2)))] = {"comment": comment, "first": now, "last": now}
    except OSError:
        pass
    return out


def write_text_atomic(path, text):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp.%s" % (''.join(random.choice(string.ascii_lowercase + string.digits) for _ in range(6)))
    with io.open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def main():
    print("== 抓取 Steam GetServerList (appid 736220) ==", flush=True)
    servers = fetch_all()
    if servers is None:
        print("抓取失败, 中止", flush=True)
        return 1
    cur = parse_raw(servers)
    print("抓取到 %d 台 (去重后)" % len(cur), flush=True)

    # 1) 精简快照 discovered.cur.json: 本次可见列表 + 捕获时间
    now = int(time.time())
    snap = {
        "generated_at": now,
        "source": "steam_getserverlist",
        "count": len(cur),
        "servers": [
            {"ip": ip, "game_port": gp, "name": name}
            for (ip, gp), name in sorted(cur.items())
        ],
    }
    write_text_atomic(CUR_FILE, json.dumps(snap, ensure_ascii=False, indent=1))

    # 2) 存档到 discovery_snap (带时间戳, 只增不删)
    try:
        os.makedirs(SNAP_DIR, exist_ok=True)
        save_file = os.path.join(SNAP_DIR, "snap_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
        write_text_atomic(save_file, json.dumps(snap, ensure_ascii=False, indent=1))
    except OSError as e:
        print("存档失败(不影响主流程):", e, flush=True)

    # 3) 合并清单历史: 只增, 绝不删除条目
    hist = read_full(HIST_FILE)
    prev_num = len(hist)
    added = 0
    updated = 0
    for (ip, gp), name in cur.items():
        old = hist.get((ip, gp))
        if old is None:
            hist[(ip, gp)] = {"comment": name, "first": now, "last": now}
            added += 1
        else:
            if name and (not old["comment"] or len(name) > len(old["comment"])):
                old["comment"] = name
                updated += 1
            old["last"] = now

    lines = []
    if prev_num == 0:
        lines = ["# Squad44 合并清单 (发现历史, 只增不删)"]
    for (ip, gp), d in sorted(hist.items()):
        lines.append("%s:%d   # %s" % (ip, gp, d["comment"][:60]))
    write_text_atomic(HIST_FILE, "\n".join(lines) + "\n")
    print("新增 %d 台, 更新名 %d 台" % (added, updated), flush=True)

    # 4) 兼容旧的 discovered.list (与新清单保持一致格式)
    compat = read_entries(HIST_FILE)
    if compat:
        clines = ["# Squad44 自动发现目录 (兼容旧格式, 内容与 discovered.full.list 一致)",
                  "# 端口为游戏端口, 每行一服务器条目"]
        for ip, gp, _ in compat:
            clines.append("%s:%d" % (ip, gp))
        write_text_atomic(os.path.join(BASE, "discovered.list"), "\n".join(clines) + "\n")

    # 5) 清理过期存档 (只删旧的快照文件, 绝不删清单条目)
    try:
        cutoff = time.time() - RETENTION * 86400
        for fn in os.listdir(SNAP_DIR):
            p = os.path.join(SNAP_DIR, fn)
            if fn.startswith("snap_") and fn.endswith(".json") and os.path.isfile(p):
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
                    print("清理过期存档:", fn, flush=True)
    except OSError:
        pass

    print("本次可见 %d 台 | 合并清单累计 %d 台 (前次 %d) | 存档 %s" % (len(cur), len(hist), prev_num, save_file), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
