#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wait_port.py — 确认看板后台**真的起来了**（启动脚本用）

为什么需要它
------------
2026-09-18 实锤事故：客户双击 `启动看板.bat`，黑窗口几秒后自己关了，8787 打不开，
**全程没有任何提示**。原因是后台子进程因编码问题当场崩掉，而启动脚本只负责
「把进程拉起来」就以为完事了 —— 拉起来 ≠ 起来了。

本工具补上这一步：轮询端口，没起来就把 `studio.log` 的尾巴打出来。
让失败**自己说话**，而不是让客户看一个一闪而过的黑窗口。

用法
----
    python tools/wait_port.py --port 8787 --timeout 20
    python tools/wait_port.py --port 8787 --log clients/NORCY/studio.log

退出码：0 服务已就绪 / 1 超时未就绪
"""

import argparse
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import SKILL_DIR, clients_dir, patch_stdio       # noqa: E402

patch_stdio()


def port_ready(port, host="127.0.0.1", timeout=2.0):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def newest_log():
    """找最近被改过的客户 studio.log —— 不知道客户名也能报错。

    🔴 走 clients_dir()（2026-09-24 修）：数据目录可配置，写死技能目录会在
       数据挪到 D 盘后**一个日志都捞不到**，而这里正是「看板打不开」的第一现场证据。
    """
    root = clients_dir()
    if not root.exists():
        return None
    cands = [p for p in root.glob("*/studio.log") if p.is_file()]
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


def tail(path, n=18):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-n:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--timeout", type=float, default=20.0, help="最多等多少秒")
    ap.add_argument("--log", default="", help="指定日志文件；缺省自动找最近的 studio.log")
    args = ap.parse_args()

    t0 = time.time()
    while time.time() - t0 < args.timeout:
        if port_ready(args.port):
            print(f"[OK] 服务已就绪 · http://127.0.0.1:{args.port}"
                  f"（等了 {time.time() - t0:.1f}s）", flush=True)
            return 0
        time.sleep(0.5)

    print(f"[X] 端口 {args.port} 等了 {args.timeout:g}s 还是没监听 —— 后台没起来。",
          flush=True)

    lg = Path(args.log) if args.log else newest_log()
    if lg and Path(lg).exists():
        print(f"\n---- 最近日志（{lg}）----", flush=True)
        for line in tail(lg):
            print("  " + line, flush=True)
        print("---- 日志结束 ----", flush=True)
    else:
        print("     （也没找到 studio.log，说明连客户目录都没建立）", flush=True)

    print("\n常见原因（按概率）", flush=True)
    print("  1. 日志里有 UnicodeEncodeError → 编码问题，用 启动看板.bat 重开", flush=True)
    print("  2. 日志里有 [SKIP] 端口已有服务 → 先双击 停止看板.bat 再重开", flush=True)
    print("  3. 日志里没有任何内容 → Python 路径或权限问题，在技能目录手跑：", flush=True)
    print("       python tools/h3_studio.py --client <客户名> --port 8787", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
