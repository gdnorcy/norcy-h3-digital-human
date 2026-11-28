#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_board_start.py — 看板「客户零操作」两条路的守门测试

要解决的问题（2026-09-20）
--------------------------
**客户不会双击 `启动看板.bat`**（忘了 / 找不到文件 / 不敢点）。两条正解：
  ① 会话内 **agent 替他起** → `tools/start_board.py --attach`（同一进程跑服务，配「后台任务」调用）
  ② 以后**永远不用双击**  → `tools/autostart.py install`（Windows 登录时自己拉起）

为什么不能像以前那样「agent 直接 detached 起一个」
--------------------------------------------------
`tools/probe_launch.py` 把四种方式都真跑了一遍（子进程靠"留标记文件"自证存活）：

    Popen + DETACHED_PROCESS         拉起✓  跨工具调用存活✗
    os.startfile(启动看板.bat)（=替客户双击）拉起✓  跨工具调用存活✗
    cmd /c start / PowerShell Start-Process   拉起✓/✗  跨工具调用存活✗
    ★ start_board.py --attach（同进程）        拉起✓  跨工具调用存活✓

**detached 那几种会在本次工具调用结束时被沙箱连树回收** —— 调用内端口还通、下一次调用
10061 拒绝连接，也就是 2026-09-18 那次「说拉起来了却没监听」的真相。
所以 `--detach` 在 agent 上下文里**必须退 3 并且不许报成功**（本套件 ② 就是守这条）。

自包含：只用 %TEMP% 下的一次性目录 + 内建小 HTTP 服务；**不起真看板、不联网、不花钱**。
        ⚠️ 全程**不碰**真实「启动」文件夹与注册表 Run 键（用 --startup-dir 指定临时目录，
           并对注册表做前后一致性比对）。
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
PY = sys.executable
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TOOLS))

import _env                                                          # noqa: E402

_env.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
_env.rerun_if_shimmed()          # 单独跑也自愈（宿主 shim 会让清理临时目录偶发失败）

import autostart as AS                                               # noqa: E402
import start_board as SB                                             # noqa: E402

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _ctx_flag_ok():
    """H3_CUSTOMER_CONTEXT=1 也必须判成「客户语境」（2026-11-07 安全整改引入的显式声明）。"""
    old = os.environ.get("H3_CUSTOMER_CONTEXT")
    os.environ["H3_CUSTOMER_CONTEXT"] = "1"
    try:
        return not SB.in_agent_call()
    finally:
        if old is None:
            os.environ.pop("H3_CUSTOMER_CONTEXT", None)
        else:
            os.environ["H3_CUSTOMER_CONTEXT"] = old


def run_tool(args, **kw):
    """跑 tools 下的脚本（干净 env：不带宿主 shim 与批量删除守卫）"""
    return subprocess.run([PY] + [str(a) for a in args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=90,
                          env=_env.child_env(), **kw)


class HealthStub(BaseHTTPRequestHandler):
    """最小的 /api/health 应答，用来验「--check 认得'已在跑'」"""

    def do_GET(self):                                                # noqa: N802
        body = json.dumps({"ok": True, "pid": 424242, "client": "自检",
                           "counts": {"queued": 0, "running": 0, "done": 0}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):                                       # noqa: A003
        pass


TMP = Path(tempfile.gettempdir()) / ("_tBoardStart_%d" % os.getpid())
TMP.mkdir(parents=True, exist_ok=True)

try:
    SB_PATH = TOOLS / "start_board.py"
    AS_PATH = TOOLS / "autostart.py"

    print("=" * 70)
    print("  看板「客户零操作」· 拉起与开机自启")
    print("=" * 70)

    # ---------------- ① --check 三种状态 ----------------
    print("\n--- ① --check：在跑 / 没跑 / 半死 ---")
    p_free = free_port()
    r = run_tool([SB_PATH, "--check", "--port", p_free])
    chk("端口空闲 → 退 2 且说清『没在跑』",
        r.returncode == 2 and "看板没在跑" in r.stdout, r.stdout.strip()[:90])

    # 半死：占着端口但 /api/health 不应答（SKILL.md §8.1 那条故障）
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    p_dead = srv.getsockname()[1]
    r = run_tool([SB_PATH, "--check", "--port", p_dead])
    chk("端口被半死进程占着 → 退 2 且提示用 stop_board 清掉",
        r.returncode == 2 and "半死" in r.stdout and "stop_board" in r.stdout,
        r.stdout.strip()[:110])
    srv.close()

    # 真应答：内建小服务（⚠️ 直接绑 0 让系统挑端口 —— 本机有"保留端口段"，
    # 先探再绑会撞 WinError 10013）
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), HealthStub)
    p_up = httpd.server_address[1]
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        r = run_tool([SB_PATH, "--check", "--port", p_up, "--json"])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        chk("端口上有健康应答 → 退 0 并报出 pid",
            r.returncode == 0 and got.get("health", {}).get("pid") == 424242,
            got.get("health"))
    finally:
        httpd.shutdown()
        httpd.server_close()

    # ---------------- ② --detach 在 agent 调用里：必须退 3，不许假报成功 ----------------
    print("\n--- ② --detach 的『假成功』守卫（本套件最重要的一条）---")
    chk("干净环境里 in_agent_call() = False（= 客户机/开机自启的样子）",
        not SB.in_agent_call(), "CODEBUDDY_TOOL_CALL_ID 未设")
    chk("★ --customer 显式声明后判为「客户语境」（不看 TOOL_CALL_ID）",
        not SB.in_agent_call(True), "")
    chk("★ H3_CUSTOMER_CONTEXT=1（环境变量形式）同样判为客户语境", _ctx_flag_ok(), "")

    _orig_run, _orig_verify = SB.subprocess.run, SB._verify
    try:
        SB.subprocess.run = lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "")
        SB._verify = lambda port, wait=1.0: {"ok": True, "pid": 1}

        os.environ["CODEBUDDY_TOOL_CALL_ID"] = "call_test_board_start"
        chk("设了 TOOL_CALL_ID 后 in_agent_call() = True", SB.in_agent_call(), "")
        chk("★ 同一个环境里给 --customer 就翻回 False（显式声明优先于环境推断）",
            not SB.in_agent_call(True), "")

        ns = argparse.Namespace(port=free_port(), client="", episode="", api_key="",
                                wait=1, quiet=False, as_json=False, customer=False)
        import io                                                        # noqa: PLC0415
        import contextlib                                                # noqa: PLC0415
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = SB.cmd_detach(ns)
        out = buf.getvalue()
        chk("端口明明通了，但**必须退 3**（不许报『好了』）", rc == 3, "rc=%s" % rc)
        chk("并且指出正解 `--attach`", "--attach" in out, out.strip().splitlines()[-1:])

        # ③ 开机自启那条命令带 --quiet：同场景必须退 0（登录时没人看输出、也没这个变量）
        ns.quiet = True
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc_q = SB.cmd_detach(argparse.Namespace(**vars(ns)))
        chk("--quiet 时同场景退 0（开机自启用它）", rc_q == 0, "rc=%s" % rc_q)
        chk("--quiet 时一声不吭（全静默）", buf.getvalue().strip() == "", repr(buf.getvalue()[:60]))
    finally:
        SB.subprocess.run, SB._verify = _orig_run, _orig_verify
        os.environ.pop("CODEBUDDY_TOOL_CALL_ID", None)

    src = SB_PATH.read_text(encoding="utf-8")
    chk("脚本 docstring 写明了退出码约定（0/2/3，别只看有没有报错）",
        "退出码" in src and "3  " in src, "")
    chk("脚本 docstring 记下了实锤：detach 在 agent 调用里会被回收",
        "跨工具调用存活" in src, "")

    # ---------------- ④ --probe 诊断快照 ----------------
    print("\n--- ④ --probe 诊断快照 ---")
    r = run_tool([SB_PATH, "--probe", "--port", free_port()])
    chk("--probe 能跑通（退 0）", r.returncode == 0, "rc=%s" % r.returncode)
    chk("给出 agent 唯一可用姿势（--attach + 后台任务）",
        "--attach" in r.stdout and "后台任务" in r.stdout, "")
    chk("顺带报出开机自启状态", "开机自启" in r.stdout, "")

    # ---------------- ⑤ 开机自启：安装 / 查询 / 卸载（只动临时目录） ----------------
    print("\n--- ⑤ autostart install / status / uninstall ---")
    stub = TMP / "startup"
    real_startup = AS.startup_dir()
    real_vbs = AS.vbs_path()

    # 记录真实环境（注册表 + 真「启动」文件夹），收尾必须一模一样
    reg_before = AS.reg_read()
    real_vbs_before = real_vbs.exists()

    ISO = ["--ignore-registry"]        # 🔴 注册表是全局的 → 测试必须隔离，不然会读到真机状态

    r = run_tool([AS_PATH, "status", "--startup-dir", stub] + ISO)
    chk("临时目录里没装过 → status 退 2 且说清『还没装』",
        r.returncode == 2 and "还没装" in r.stdout, r.stdout.strip()[:80])

    # dry-run 不许落盘
    r = run_tool([AS_PATH, "install", "--style", "vbs", "--startup-dir", stub,
                  "--dry-run"] + ISO)
    chk("--dry-run 退 0 且不落盘",
        r.returncode == 0 and not stub.exists() and "DRY-RUN" in r.stdout, "")

    r = run_tool([AS_PATH, "install", "--style", "vbs", "--startup-dir", stub,
                  "--port", "8796"] + ISO)
    vbs = stub / AS.VBS_NAME
    chk("install 退 0 并写出启动文件", r.returncode == 0 and vbs.exists(), str(vbs))
    chk("文件名/内容都点明是开机自启、可取消",
        "开机自启" in AS.VBS_NAME and "uninstall" in vbs.read_text(encoding="utf-16"), "")

    raw = vbs.read_bytes()
    chk("vbs 以 **UTF-16LE BOM** 落盘（中文路径不乱码的关键）",
        raw.startswith(b"\xff\xfe"), raw[:4])
    txt = vbs.read_text(encoding="utf-16")
    chk("vbs 里带 --detach 与 --quiet", "--detach" in txt and "--quiet" in txt, "")
    chk("vbs 里带指定端口 8796", "--port 8796" in txt, "")
    chk("vbs 优先用 pythonw.exe（无控制台窗口）",
        ("pythonw.exe" in txt) == Path(sys.executable).with_name("pythonw.exe").exists(),
        AS.pyw().name)

    r = run_tool([AS_PATH, "status", "--startup-dir", stub, "--json"] + ISO)
    st = json.loads(r.stdout.strip().splitlines()[-1])
    chk("status 认出已装 · 方式 startup-folder · 端口解析正确",
        r.returncode == 0 and st["installed"] and st["methods"] == ["startup-folder"]
        and st["port"] == 8796, st.get("methods"))

    r = run_tool([AS_PATH, "uninstall", "--startup-dir", stub] + ISO)
    chk("uninstall 退 0 且文件已删", r.returncode == 0 and not vbs.exists(), "")
    r = run_tool([AS_PATH, "uninstall", "--startup-dir", stub] + ISO)
    chk("再 uninstall 一次 → 幂等（说『本来就没装』）",
        r.returncode == 0 and "本来就没装" in r.stdout, "")

    # ★ 隔离性：整个周期（status/dry-run/install/status/uninstall）都不许碰真机的东西
    chk("★ 全程没碰真实「启动」文件夹（实测前 snapshot 比对）",
        real_vbs.exists() == real_vbs_before, str(real_vbs.name))
    chk("★ 全程没碰注册表 Run 键（真机装没装都保持不变）",
        AS.reg_read() == reg_before, (AS.reg_read() or "（空）")[:70])

    # ---------------- ⑥ 自启命令本身 ----------------
    print("\n--- ⑥ 自启命令内容 ---")
    cmd = AS.build_cmd(8787)
    chk("命令行引用 start_board.py --detach --quiet --port 8787",
        "start_board.py" in cmd and "--detach" in cmd and "--quiet" in cmd
        and "--port 8787" in cmd, cmd[-80:])
    chk("可执行文件带引号（路径含中文也能跑）",
        cmd.startswith('"') and '\\"' not in cmd, cmd[:40])
    chk("pyw() 指向 pythonw.exe（或用 python.exe 兜底）",
        AS.pyw().name in ("pythonw.exe", "python.exe"), AS.pyw().name)

finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
print("=" * 70)
print("RESULT: %s" % ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
