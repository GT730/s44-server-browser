#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""发现循环运行器：每 30 分钟执行一次 Steam 服务器发现。"""
import subprocess, sys, time, os

BASE = os.path.dirname(os.path.abspath(__file__))
DISC = os.path.join(BASE, "discovery.py")
INTERVAL = 3600


def main():
    print("[discover-runner] discovery loop, interval %ds" % INTERVAL, flush=True)
    while True:
        t0 = time.time()
        try:
            r = subprocess.run([sys.executable, DISC], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=600)
            if r.stdout:
                for ln in r.stdout.strip().splitlines()[-5:]:
                    print("[discover] " + ln, flush=True)
            if r.returncode != 0:
                print("[discover-runner] discovery.py 退出码 %d" % r.returncode, flush=True)
                if r.stderr:
                    print(r.stderr.strip()[:500], flush=True)
        except Exception as e:
            print("[discover-runner] 执行异常: %s" % e, flush=True)
        dt = INTERVAL - (time.time() - t0)
        if dt > 0:
            time.sleep(dt)


if __name__ == "__main__":
    main()
