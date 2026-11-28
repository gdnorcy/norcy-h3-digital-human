#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
stop_board.py — 停掉后台看板服务（被 停止看板.bat 调用）

    python tools/stop_board.py [--port 8787]

没在跑也不会报错（幂等）。
"""

import argparse
import json
import sys
import urllib.request as U


def main():
    ap = argparse.ArgumentParser(description="停止数字人成片台后台服务")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    base = f"http://127.0.0.1:{args.port}"

    try:
        with U.urlopen(base + "/api/health", timeout=4) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception as e:                                       # noqa: BLE001
        print(f"ℹ 没有在跑的后台服务（{base}）：{e}")
        return 0

    pid = j.get("pid")
    try:
        req = U.Request(base + "/api/stop", data=b"{}",
                        headers={"Content-Type": "application/json"})
        with U.urlopen(req, timeout=8) as r:
            json.loads(r.read().decode("utf-8"))
    except Exception as e:                                       # noqa: BLE001
        print(f"⚠ 发送停止指令失败：{e}")
        return 1

    # 确认真的退了
    import time
    for _ in range(12):
        time.sleep(0.5)
        try:
            U.urlopen(base + "/api/health", timeout=2)
        except Exception:                                        # noqa: BLE001
            print(f"✅ 后台已停止（原 pid={pid}）")
            return 0
    print(f"⚠ 进程 {pid} 还在响应 —— 可能有多份实例，可在任务管理器里结束 python.exe")
    return 1


if __name__ == "__main__":
    sys.exit(main())
