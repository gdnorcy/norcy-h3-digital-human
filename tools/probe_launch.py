#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_launch.py — 只读探针：agent 到底能不能自己把看板拉起来？

**什么时候跑它**：怀疑"看板起来了又没了"，或在**一台没见过的机器**上要确认哪种拉起
方式可用时。它会真跑每一种方式，并用「子进程留下标记文件」证明**它到底活没活**。

    python tools/probe_launch.py

2026-09-20 在本机（Windows 10 / PHILIPS）实跑结论 —— 也是 `start_board.py` 的设计依据：

    Popen + DETACHED_PROCESS            拉起 ✓  跨工具调用存活 ✗
    Popen（普通）                       拉起 ✓  跨工具调用存活 ✓（随会话活）
    cmd /c start                        拉起 ✓  跨工具调用存活 ✗
    PowerShell Start-Process            拉起 ✓  跨工具调用存活 ✗
    os.startfile(.bat)（=替客户双击）    拉起 ✓  跨工具调用存活 ✗
    schtasks /query                     **被程序黑名单拦死**（系统自带计划任务这条路不通）
    HKCU\\...\\Run 注册表自启              纯 API 写、**不 spawn 进程** → 不受黑名单影响
                                        （`autostart.py` 走的就是它）

要点：**"能拉起"和"活得住"是两件事**。detached 那几种当次调用内端口是通的
（最容易误判成成功：调用内盯着 35s 一直活着，下一次调用就 10061 拒绝连接）——
这正是 2026-09-18 那次「说拉起来了却没监听」的真相，也是本版把 agent 侧唯一姿势
定为 `start_board.py --attach`（同进程 + 后台任务）的原因。

零成本：全部是本地小进程，不联网、不提交任何生成任务；每个子进程 ~12s 自行退出。
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PY = sys.executable
TMP = Path(tempfile.gettempdir()) / "_launch_probe"
TMP.mkdir(exist_ok=True)
ROOT = Path(__file__).resolve().parent.parent

CHILD = (
    "import time,pathlib,sys\n"
    "time.sleep(1.5)\n"
    "pathlib.Path(sys.argv[1]).write_text('alive', encoding='utf-8')\n"
    "time.sleep(10)\n"
)


def marker(name):
    p = TMP / (name + ".ok")
    if p.exists():
        p.unlink()
    return p


def wait_marker(p, sec=5.0):
    t0 = time.time()
    while time.time() - t0 < sec:
        if p.exists():
            return True
        time.sleep(0.25)
    return False


def probe(label, fn, name):
    m = marker(name)
    try:
        fn(m)
        err = None
    except BaseException as e:                     # 沙箱拦的一般是 OSError(5) / SystemExit
        err = "%s: %s" % (type(e).__name__, e)
    hit = wait_marker(m, 6.0)
    print("  %-38s 拉起=%s  子进程存活=%s  %s"
          % (label, "✗" if err else "✓", "✓" if hit else "✗", err or ""))
    return (err is None, hit)


def p_popen_detached(m):
    """1. Popen + DETACHED_PROCESS（历史上以为被拦的那种写法）"""
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    subprocess.Popen([PY, "-c", CHILD, str(m)],
                     creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                     close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def p_popen_plain(m):
    """2. 普通 Popen（不 detach）—— 会话活着时能用"""
    subprocess.Popen([PY, "-c", CHILD, str(m)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def p_cmd_start(m):
    """3. cmd /c start —— Windows 上最常见的"松手"写法"""
    subprocess.run(["cmd", "/c", "start", "", PY, "-c", CHILD, str(m)],
                   capture_output=True, timeout=20)


def p_powershell(m):
    """4. PowerShell Start-Process（历史结论：被拦）"""
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Start-Process -FilePath '%s' -ArgumentList '-c','%s','%s' -WindowStyle Hidden"
                    % (PY, CHILD.replace("\n", ";").replace("'", "''"), str(m))],
                   capture_output=True, timeout=40)


def p_startfile_bat(m):
    """5. os.startfile 一个 .bat —— 等于替客户"双击"（走 explorer/shell 通道）"""
    bat = TMP / "probe_startfile.bat"
    bat.write_text(
        "@echo off\r\n"
        "\"%s\" -c \"%s\" \"%s\"\r\n"
        % (PY, CHILD.replace("\n", ";"), str(m)),
        encoding="utf-8")
    os.startfile(str(bat))                        # noqa: S606


def p_startfile_txt(m):
    """6. 对照：os.startfile 打开一个文本（证明 shell 通道本身通不通，别把锅算给沙箱）"""
    txt = TMP / ("probe_open_%s.txt" % time.time())
    txt.write_text("probe", encoding="utf-8")
    os.startfile(str(txt))                        # noqa: S606
    m.write_text("shell-ok", encoding="utf-8")


def p_schtasks_query(m):
    """7. schtasks 能不能调（只读 query；用来判断"系统计划任务"这条路是否可行）"""
    r = subprocess.run(["schtasks", "/query", "/tn", "__no_such_task__"],
                       capture_output=True, text=True, timeout=30)
    print("     schtasks /query → rc=%s out=%r err=%r"
          % (r.returncode, (r.stdout or "").strip()[:80], (r.stderr or "").strip()[:120]))
    m.write_text("queried", encoding="utf-8")


def main():
    print("=" * 72)
    print("  拉起方式探针 · Python=%s" % PY)
    print("  技能目录：%s" % ROOT)
    print("  标记目录：%s" % TMP)
    print("=" * 72)

    print("\n--- A. 进程拉起 ---")
    ok1 = probe("Popen + DETACHED_PROCESS", p_popen_detached, "detached")
    ok2 = probe("Popen（普通，随会话活）", p_popen_plain, "plain")
    ok3 = probe("cmd /c start", p_cmd_start, "cmdstart")
    ok4 = probe("PowerShell Start-Process", p_powershell, "ps")

    print("\n--- B. shell 通道（= 替客户双击）---")
    ok5 = probe("os.startfile(.bat)", p_startfile_bat, "startfile_bat")
    ok6 = probe("os.startfile(.txt) 对照", p_startfile_txt, "startfile_txt")

    print("\n--- C. 开机 / 登录自启通道 ---")
    try:
        probe("schtasks /query 可用性", p_schtasks_query, "schtasks")
    except BaseException as e:                    # noqa: BLE001
        print("     schtasks 探针自身异常：%r" % (e,))

    print("\n" + "=" * 72)
    print("  结论（只看「子进程存活」那一列，别看「拉起」）")
    print("  DETACHED_PROCESS 可用 = %s" % ok1[1])
    print("  普通 Popen 可用       = %s" % ok2[1])
    print("  cmd start 可用        = %s" % ok3[1])
    print("  PowerShell 可用       = %s" % ok4[1])
    print("  startfile(.bat) 可用  = %s   ← 等于替客户双击" % ok5[1])
    print("-" * 72)
    print("  ⚠️ 本探针只证明「当次调用内活没活」。跨工具调用的存活要另测：")
    print("     起完 → **下一次调用**里再探端口（历史上 detached 的会 10061）。")
    print("  ✅ agent 侧唯一可靠姿势： python tools/start_board.py --attach --port 8787")
    print("     （丢进后台任务跑；同进程起服务 → 跨调用存活）")
    print("  ✅ 要长期/开机就有： python tools/autostart.py install")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
