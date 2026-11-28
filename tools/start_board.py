#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""start_board.py — 一键拉起看板（给 agent 用：客户零操作）

为什么要有这个脚本（2026-09-20 实锤诊断，别再猜）
--------------------------------------------------
客户不会双击 `启动看板.bat`（忘了 / 找不到文件 / 不敢点）。最理想的修法是 **agent 替他起**。
本机把四种拉起方式真跑了一遍（探针 `tools/probe_launch.py`，子进程靠"留标记文件"自证存活）：

| 方式 | 拉起 | 跨工具调用存活 | 说明 |
|---|---|---|---|
| `Popen + DETACHED_PROCESS` | ✓ | **✗** | 调用内 6s 看着是活的，**调用一结束就被沙箱连树回收** |
| `os.startfile(启动看板.bat)`（=替客户双击） | ✓ | **✗** | 连 shell 通道都保不住 |
| `cmd /c start` / PowerShell `Start-Process` | ✓/✗ | **✗** | 同上 |
| ★ 本脚本 `--attach`（**同一进程里**跑服务） | ✓ | **✓** | 前提：用**后台任务**方式调用它 |

所以 agent 侧**唯一可用**的姿势是：

    python tools/start_board.py --attach --port 8787        # ← 必须丢进「后台任务」跑

⚠️ 铁律：**不许**用 `--detach` 起完就宣布"看板开好了"。那种进程会在本次工具调用结束时
   被回收 —— **看着成功、其实已死**（这正是 2026-09-18 那次"说拉起来了但 10061"的真相）。
   本脚本的 `--detach` 因此**强制事后验证**（`_verify()`），验不过就退 2 并说清原因。

客户机上怎么办（客户机没有 agent 沙箱）
----------------------------------------
- 客户自己用 → 双击 `启动看板.bat`（无条件可用的兜底）
- 想**永远不用双击** → `python tools/autostart.py install`（登录/开机自动拉起，见该脚本）

用法
----
    python tools/start_board.py --attach --port 8787      # agent 用（后台任务里跑）
    python tools/start_board.py --detach --port 8787      # 客户机/脚本用，起完会验证
    python tools/start_board.py --check                   # 只看状态，不起
    python tools/start_board.py --probe                   # 诊断快照：端口/健康/日志/自启状态

退出码（**看码判事，别只看有没有报错**）
----------------------------------------
    0  已确认在跑（或本次 --attach 正常退出）
    2  没起来 / 半死 / 验证不过（**别对客户说"好了"**）
    3  🟠 端口**当下确实通**，但这是 agent 工具调用里 detach 出来的
       → 调用一结束就会被回收，**必须改用 --attach**（2026-09-18 假成功的守卫）
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_common import SKILL_DIR, clients_dir, patch_stdio, spawn_env      # noqa: E402

patch_stdio()                       # 见 h3_common：本机 GBK 会把带 emoji 的 print 变成致命异常

DEFAULT_PORT = 8787
PROXY_OFF = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# ⚠️ 本机注入了 HTTP_PROXY=127.0.0.1:10542 → 直连 127.0.0.1 也会被送去代理（报 502）。
#    这里**显式空 ProxyHandler**，不依赖 NO_PROXY 环境变量。


# ---------------------------------------------------------------- 基础探测
def port_ready(port, host="127.0.0.1", timeout=0.6):
    with socket.socket() as sk:
        sk.settimeout(timeout)
        return sk.connect_ex((host, port)) == 0


def health(port, timeout=4.0):
    """读 /api/health → dict；拿不到返回 None（看板没起 / 半死 / 被代理拦）"""
    try:
        raw = PROXY_OFF.open(f"http://127.0.0.1:{port}/api/health", timeout=timeout).read()
        return json.loads(raw.decode("utf-8"))
    except Exception:                                          # noqa: BLE001
        return None


def _verify(port, wait=25.0):
    """等到"端口在监听 **且** /api/health 有应答"才算真的起来了。

    只测端口不够 —— 半死进程也会占着端口（SKILL.md §8.1 有这条故障）。
    """
    t0 = time.time()
    while time.time() - t0 < wait:
        if port_ready(port):
            h = health(port, timeout=3.0)
            if h and h.get("ok"):
                return h
        time.sleep(0.5)
    return None


def in_agent_call(force_customer=False):
    """是否正跑在 **agent 的一次工具调用** 里（宿主会给工具进程注入 `CODEBUDDY_TOOL_CALL_ID`）。

    为什么要判它：agent 调用里 `--detach` 出来的进程**当次调用内看着是活的**，
    但调用一结束就被沙箱连树回收 → 如果这时脚本报"成功"，就是**假成功**（2026-09-18 那次
    "说拉起来了但 10061" 的真相）。判到就退一个专门的码（3）+ 给出正解。

    ⚠️ 只认 `TOOL_CALL_ID`（它是 per-call 的，只有工具 shell 里有）。
       开机自启那条命令由 **Windows/explorer** 拉起，不会有这个变量；
       万一哪天真被环境漏进来，自启命令里带了 `--quiet`，也会跳过这个提示。

    🔴 2026-11-07 安全整改：以前 `board_keeper.py` 靠 `os.environ.pop` 把这个变量
       从进程环境里**摘掉**，好让子进程当作「客户环境」—— 那等于绕开宿主的守卫与
       假成功判定。现在不摘任何变量，改为**调用方显式声明**：
         · `--customer`（命令行）或 `H3_CUSTOMER_CONTEXT=1`（环境变量）
       声明了就按「客户机/自启」语境处理，不再退 3。
       这是**显式声明**，不是偷偷把宿主的保护抹掉 —— 审核也看得懂。
    """
    if force_customer:
        return False
    if str(os.environ.get("H3_CUSTOMER_CONTEXT") or "").strip() in ("1", "true", "yes", "on"):
        return False
    return bool(str(os.environ.get("CODEBUDDY_TOOL_CALL_ID") or "").strip())


def _tail_log(n=12):
    """最近一个客户的 studio.log 尾巴（排障用）

    🔴 必须走 clients_dir()（2026-09-24 修）：数据目录可配置（常被客户挪到 D 盘），
       写死 SKILL_DIR/"clients" 的话，数据一挪走这里就捞不到日志 ——
       而这里正是「看板起不来」时唯一的排障线索来源。
    """
    try:
        logs = sorted(clients_dir().glob("*/studio.log"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        if not logs:
            return []
        lines = logs[0].read_text(encoding="utf-8", errors="replace").splitlines()
        return [f"{logs[0].parent.name}/studio.log"] + lines[-n:]
    except Exception:                                          # noqa: BLE001
        return []


def _report_up(port, h, as_json=False):
    if as_json:
        print(json.dumps({"ok": True, "already": True, "port": port, "health": h},
                         ensure_ascii=False))
        return
    c = (h or {}).get("counts") or {}
    print(f"[SKIP] 看板已经在跑 · 端口 {port} · pid {(h or {}).get('pid')}")
    print(f"       客户：{(h or {}).get('client')}    "
          f"队列 排队{c.get('queued', 0)}/跑着{c.get('running', 0)}/完成{c.get('done', 0)}")
    print(f"       地址： http://127.0.0.1:{port}")


# ---------------------------------------------------------------- 三种模式
def cmd_check(a):
    up = port_ready(a.port)
    h = health(a.port) if up else None
    if a.as_json:
        print(json.dumps({"ok": bool(h), "listening": up, "port": a.port, "health": h},
                         ensure_ascii=False))
        return 0 if (h and h.get("ok")) else 2
    if h and h.get("ok"):
        _report_up(a.port, h)
        return 0
    if up:
        print(f"[!] 端口 {a.port} 被占用，但 /api/health 没应答 —— 多半是**半死的旧实例**。")
        print(f"    处理： python tools/stop_board.py  然后重新起（或双击 停止看板.bat）")
        return 2
    print(f"[×] 看板没在跑（端口 {a.port} 空闲）")
    return 2


def cmd_attach(a):
    """★ agent 用：**同一个进程里**把服务跑起来（配「后台任务」调用 → 跨调用存活）。

    为什么不 spawn：见文件头 —— spawn 出来的进程活不过本次工具调用。
    """
    if port_ready(a.port):
        h = health(a.port)
        if h and h.get("ok"):
            _report_up(a.port, h, a.as_json)
            return 0
        print(f"[!] 端口 {a.port} 被半死进程占着（监听但没有 /api/health）。")
        print(f"    先 `python tools/stop_board.py` 停掉它，再重跑本命令。")
        return 2

    import h3_studio                                        # 模块级 patch_stdio() 会一起生效
    argv = [str(Path(h3_studio.__file__)), "--port", str(a.port)]
    if a.client:
        argv += ["--client", a.client]
    if a.episode:
        argv += ["--episode", a.episode]
    if a.api_key:
        argv += ["--api-key", a.api_key]
    sys.argv = argv
    print(f"[..] 常驻启动看板 · 端口 {a.port} · 地址 http://127.0.0.1:{a.port}", flush=True)
    print(f"     ⚠️ 本进程必须跑在「后台任务」里；前台跑的话命令一结束服务就没了。", flush=True)
    return h3_studio.main()


def cmd_detach(a):
    """客户机 / 脚本用：脱离调用方起后台常驻（无控制台窗口）。

    ⚠️ 在 **agent 沙箱**里这条会「假成功」—— 起得来，但工具调用一结束就被回收。
       所以本函数**强制验证**，验不过就退 2 并直接告诉调用方改用 --attach。
    """
    if port_ready(a.port):
        h = health(a.port)
        if h and h.get("ok"):
            if a.quiet:
                return 0
            _report_up(a.port, h, a.as_json)
            return 0
        if not a.quiet:
            print(f"[!] 端口 {a.port} 被半死进程占着 → 先 tools/stop_board.py")
        return 2

    cmd = [sys.executable, str(SKILL_DIR / "tools" / "h3_studio.py"),
           "--background", "--port", str(a.port)]
    if a.client:
        cmd += ["--client", a.client]
    if a.episode:
        cmd += ["--episode", a.episode]
    if a.api_key:
        cmd += ["--api-key", a.api_key]

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env=spawn_env())
    except subprocess.TimeoutExpired:
        r = None
        if not a.quiet:
            print("[!] 拉起命令 60s 没返回 —— 可疑，继续验证端口…")

    if not a.quiet:
        for stream in ((r.stdout if r else "") or "", (r.stderr if r else "") or ""):
            for line in stream.strip().splitlines():
                print("    " + line)

    h = _verify(a.port, a.wait)
    if h:
        if a.quiet:
            return 0
        if a.as_json:
            print(json.dumps({"ok": True, "port": a.port, "health": h}, ensure_ascii=False))
        else:
            print(f"[OK] 已确认监听 · 看板 http://127.0.0.1:{a.port} · pid {h.get('pid')}")
        if not a.quiet and in_agent_call(getattr(a, "customer", False)):
            # 401 号坑：此刻它**确实在监听**，但这是 agent 调用里 spawn 出来的
            # → 本次工具调用一结束就会被回收（实测 10061）。不能报成功。
            print("🟠 但现在是在 **agent 工具调用里** detach 出来的：本次调用一结束它就会被回收")
            print("   （实测现象：调用内端口通，下一次调用 10061 拒绝连接）。")
            print(f"   正解： python tools/start_board.py --attach --port {a.port}   ← 丢进后台任务跑")
            return 3
        return 0

    if a.quiet:
        return 2
    print(f"[×] 拉起了，但 {a.wait:g}s 内**没能确认**端口 {a.port} 在提供服务 —— 判为失败。")
    print(f"    若这是 agent 沙箱环境：spawn 出来的进程活不过本次工具调用，请改用")
    print(f"      python tools/start_board.py --attach --port {a.port}   （丢进后台任务跑）")
    for line in _tail_log(10):
        print("    | " + line)
    return 2


def cmd_probe(a):
    """诊断快照：一眼看清"现在到底什么状态、该按哪条路走"。"""
    print("=" * 68)
    print("  看板拉起诊断")
    print("=" * 68)
    print(f"  技能目录 : {SKILL_DIR}")
    print(f"  解释器   : {sys.executable}")
    print(f"  启动脚本 : {'✓ 存在' if (SKILL_DIR / '启动看板.bat').exists() else '✗ 缺失'}")
    up = port_ready(a.port)
    h = health(a.port) if up else None
    print(f"  端口 {a.port} : {'监听中' if up else '空闲'}"
          f"{' · /api/health ✓ · pid %s' % h.get('pid') if (h and h.get('ok')) else ''}"
          f"{' · 但 /api/health 无应答（半死）' if (up and not (h and h.get('ok'))) else ''}")
    try:
        sys.path.insert(0, str(SKILL_DIR / "tools"))
        import autostart                                     # noqa: PLC0415
        st = autostart.status()
        print(f"  开机自启 : {'✓ 已装 · ' + str(st.get('path')) if st.get('installed') else '未装'}"
              f"（装：python tools/autostart.py install）")
    except Exception as ex:                                  # noqa: BLE001
        print(f"  开机自启 : 查不了（{ex}）")
    print("\n  最近日志：")
    for line in _tail_log(8) or ["    （没有日志）"]:
        print("    | " + line)
    print("\n  agent 侧唯一可用姿势：")
    print(f"    python tools/start_board.py --attach --port {a.port}   （丢进后台任务跑）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="一键拉起看板（agent 用 / 客户机用）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--client", default="")
    ap.add_argument("--episode", default="")
    ap.add_argument("--api-key", default="")
    ap.add_argument("--wait", type=float, default=25.0, help="--detach 起完后等多少秒验证端口")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--attach", action="store_true",
                   help="★ agent 用：同进程常驻（必须配「后台任务」调用）")
    g.add_argument("--detach", action="store_true", help="客户机/脚本用：脱离调用方起后台常驻")
    g.add_argument("--check", action="store_true", help="只看状态，不起（0=在跑 / 2=没跑）")
    g.add_argument("--probe", action="store_true", help="诊断快照")
    ap.add_argument("--open-browser", action="store_true", help="起来后顺手打开浏览器")
    ap.add_argument("--json", dest="as_json", action="store_true", help="机器可读输出")
    ap.add_argument("--quiet", action="store_true",
                    help="静默（开机自启用：命令由 Windows 拉起，没有控制台，也没人看输出）")
    ap.add_argument("--customer", action="store_true",
                    help="显式声明「这是客户机/自启语境」（等价 H3_CUSTOMER_CONTEXT=1）："
                         "不再按 agent 工具调用退 3。保活器等自启链路用它，"
                         "**不再靠改环境变量绕过宿主判定**")
    a = ap.parse_args()

    if a.check:
        rc = cmd_check(a)
    elif a.probe:
        rc = cmd_probe(a)
    elif a.detach:
        rc = cmd_detach(a)
    else:                                                    # 默认就是 --attach
        rc = cmd_attach(a)

    if a.open_browser and rc == 0:
        try:
            import os                                            # noqa: PLC0415
            os.startfile(f"http://127.0.0.1:{a.port}")           # noqa: S606
        except Exception as ex:                                  # noqa: BLE001
            print(f"    （浏览器没打开：{ex} —— 手动访问 http://127.0.0.1:{a.port}）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
