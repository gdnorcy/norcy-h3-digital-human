#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_empty_state.py — 「客户第一次拿到技能包」的空态回归测试

这一套针对的是**客户装机第一天**最容易翻车、也最影响第一印象的场景：
`clients/` 下还一个客户都没有，客户双击 `启动看板.bat`。

曾真实踩过的两个坑（本套件就是为它们立的防线）：

  ⛔ 坑 1：没有客户时 `main()` 直接 `return 1`
     → 客户看到「黑窗口一闪就没」，完全不知道发生了什么。
     修法：照样起服务，看板渲染「建客户引导页」（`board_ui.setup_page`）。

  ⛔ 坑 2：`--background` 重拉自己时用 `[c for c in cmd if c]` 过滤空值
     → 空的 `--client` 被吃掉，参数整体错位（`--client` 抢走 `--port` 的值），
       子进程 argparse 报错后静默退出（stderr 进了 DEVNULL），
       表现是「提示已拉起，但端口根本没监听」。
     修法：按条件拼接命令行，不靠过滤空串。

  🔑 ①b 接入话术（2026-09-20 加）：新客户第一次用**必然没有 API Key**，
     正确话术 = 找**NORCY**要**测试 Key** → 先充 **10 元** → 测好再谈**付费独立部署**；
     🚫 **不给客户指路第三方平台**（对外不出现品牌名）。三处出口都守：
     `setup_page()` 引导页、`bootstrap.py` 体检③、以及 `.apikey` 必须被体检认得
     （以前漏看 `.apikey`，明明配好了却报「❌ 没找到」）。

  🔒 ①c 分发包体检（2026-09-20 加）：这一套测的是「客户第一次拿到技能包」，所以顺手守住**包里不许有别人的 Key** —— 排除规则必须含 `.apikey`，出包后还要全量扫描文本成员（32 位十六进制即拒发）。实测两个泄露点：① `.apikey` 没排除；② `SKILL.md` 里明文写着真 key。

  ⛔ 坑 3（顺带的）：空态下 `ep_dir("")` 会退化成 `clients/episodes/`
     → 任何写操作都会凭空建出 `clients/episodes/` 并往里写文件，污染技能包。
     修法：`Studio.empty` 为真时**全程不落盘**，POST 全部 400。

隔离手法：**把 tools/ 复制到一个干净的临时技能目录**（clients/ 空），在那里跑。
绝不碰真实技能目录里的 clients/ —— 那里可能有真客户数据。

用法：python tests/test_empty_state.py
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request as U
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
PORT = 8795                                  # ⚠️ 与其他套件错开端口
BASE = "http://127.0.0.1:%d" % PORT

sys.path.insert(0, str(SKILL / "tools"))
import board_ui  # noqa: E402

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


def get(path, timeout=10):
    try:
        with U.urlopen(BASE + path, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as ex:                                   # noqa: BLE001
        return 0, str(ex)


def post(path, body, timeout=15):
    req = U.Request(BASE + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    method="POST", headers={"Content-Type": "application/json"})
    try:
        with U.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as ex:                                   # noqa: BLE001
        return 0, str(ex)


tmp = Path(tempfile.mkdtemp(prefix="_tEmpty_"))


def main():
    global ok
    sandbox = tmp / "技能根"
    # 只搬 tools/，clients/ 建一个空的 —— 精确复现「客户刚解压完」的状态
    shutil.copytree(SKILL / "tools", sandbox / "tools")
    (sandbox / "clients").mkdir()
    # 🔴 2026-10-14 修：**必须把客户目录钉到沙箱**，否则「空态」这个前提根本不成立。
    #    踩到的实锤（本次，代价不小）：本机 `set_storage.py` 把数据目录设到了
    #    `D:\NORCY数字人\clients`（2026-09-22 起），而 `clients_dir()` 认它 →
    #    下面 `--background` 起的服务**绑到了真实数据盘**、`first_client()` 取到字母序第一个
    #    真实客户 `B4` → 于是：
    #      · ② / ③ 两节的「空态」断言全挂（看板返回的是 B4 的期，不是引导页）；
    #      · 😱 更糟的是 ③ 那批「空态下写操作必须全被拦」的 POST **打到了真实客户身上** ——
    #        `/api/submit` 会在 B4 的 queue.json 里造出 queued 任务（好在没提交到平台、
    #        没花钱），`/api/account` 会把 B4 的 memberLevel 改成 ultra。
    #    修法与 `_env.pin_clients_dir()` 的 docstring 完全一致：**只设 `H3_CLIENTS_DIR`**
    #    （优先级最高，`child_env()` 继承 `os.environ`，所以子进程/服务一起被钉住）。
    #    ⚠️ 别改成全局写进技能目录的 clients/ —— 本套件要的就是"沙箱里什么都没有"。
    #    （本套件刻意**不 import `_env`**、保持自包含，所以这里直接设环境变量，
    #      语义与 `_env.pin_clients_dir()` 完全一致：`h3_common.STORAGE_ENV == "H3_CLIENTS_DIR"`，
    #      `clients_dir()` 里它优先级最高；`subprocess` 不带 `env=` 会继承 `os.environ`。）
    os.environ["H3_CLIENTS_DIR"] = str(sandbox / "clients")
    print("沙箱技能目录：%s（clients/ 为空）" % sandbox)

    # ---------------- 纯函数层：引导页 ----------------
    print("\n--- ① 看板渲染层（纯函数，不起服务）---")
    html = board_ui.render({"setup": {"needed": True, "clientsDir": str(sandbox / "clients")},
                            "state": {}, "history": []})
    chk("setup.needed=True → 返回引导页（不是空网格看板）", "先建客户档案" in html)
    chk("引导页教了怎么建客户", "帮我建客户" in html and "new_episode.py" in html)
    chk("引导页显示了客户目录路径", "clients" in html)
    chk("引导页含刷新按钮", "location.reload" in html)
    normal = board_ui.render({"setup": {"needed": False}, "state": {"shots": []},
                              "account": {}, "history": [], "currentEpisode": "",
                              "config": {}})
    chk("setup.needed=False → 走正常看板（不是引导页）", "先建客户档案" not in normal)

    # ---------------- ①b 首次接入话术：没有 Key 时该怎么说（业务规则 · 2026-09-20 用户定） ----------------
    # 新客户第一次用**必然没有 API Key**。正确话术 = 找NORCY要**测试 Key** → 先充 10 元 →
    # 测好再谈**付费独立部署**；🚫 **不给客户指路第三方平台**（对外不出现品牌名）。
    print("\n--- ①b 首次接入话术（没有 Key 时）---")
    chk("引导页第一步就是「测试 Key」", "测试 Key" in html and "我要测试 Key" in html)
    chk("引导页点明 Key 是「NORCY提供」的", "NORCY" in html)
    chk("引导页写了「先充 10 元」与「付费独立部署」",
        "10 元" in html and "独立部署" in html, "")
    chk("引导页明说不用自己去申请", "不用去任何网站注册" in html, "")
    chk("引导页不出现第三方平台品牌名", "RunningHub" not in html, "")

    import bootstrap as BS                                              # noqa: E402
    _orig_key_ok = BS.api_key_ok
    _orig_skill_dir, _orig_argv = BS.SKILL_DIR, sys.argv
    _env_keys = {}
    try:
        # ▲ 体检的 Key 检查**必须认得技能根目录的 .apikey**
        #   （2026-09-20 修的 bug：以前只看 config.json / 环境变量 / MEMORY.md，
        #    `.apikey` 明明配好了也报「❌ 没找到」，客户第一眼就被误导）
        # ⚠️ 假技能目录必须建在**沙箱根之外** —— ④ 段要断言"技能根没多出文件"
        fake_skill = tmp / "_keyskill"
        fake_skill.mkdir()
        (fake_skill / ".apikey").write_text("a" * 32, encoding="utf-8")
        _env_keys = {k: os.environ.pop(k, None)
                     for k in ("H3_API_KEY", "RUNNINGHUB_API_KEY", "RH_API_KEY")}
        BS.SKILL_DIR = fake_skill
        got_ok, got_src = BS.api_key_ok()
        chk("体检认得技能根目录的 .apikey（修过的 bug）",
            got_ok and got_src == ".apikey", "%s / %s" % (got_ok, got_src))

        # ▲ 缺 Key 时的话术（捕获 main 的输出）
        BS.SKILL_DIR = _orig_skill_dir
        BS.api_key_ok = lambda: (False, "")
        sys.argv = ["bootstrap.py", "--check"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            BS.main()
        out = buf.getvalue()
        chk("体检缺 Key → 提示「我要测试 Key」", "我要测试 Key" in out)
        chk("体检缺 Key → 带NORCY / 先充 10 元 / 付费独立部署",
            "NORCY" in out and "10 元" in out and "独立部署" in out, "")
        chk("体检缺 Key → 不出现第三方平台品牌名",
            "RunningHub" not in out and "自己注册" not in out, "")
    finally:
        BS.api_key_ok = _orig_key_ok
        BS.SKILL_DIR = _orig_skill_dir
        sys.argv = _orig_argv
        for k, v in _env_keys.items():
            if v is not None:
                os.environ[k] = v

    # ---------------- ①c 分发包体检：绝不许把NORCY的 Key 打进去 ----------------
    # 为什么在这套里守：这一套测的就是「客户第一次拿到技能包」。
    # 2026-09-20 实测两个泄露点：① `.apikey` 没被排除；② **SKILL.md 铁律 26 里明文写着真 key**。
    print("\n--- ①c 分发包：不许带别人的 Key ---")
    import package as PK                                                # noqa: E402
    chk("排除规则含 .apikey（含 *.apikey）",
        any(p.endswith(".apikey") for p in PK.EXCLUDE_PATTERNS), PK.EXCLUDE_PATTERNS)
    chk("should_skip('.apikey') = True", PK.should_skip(".apikey", False))
    chk("should_skip('a/b/.apikey') = True", PK.should_skip("a/b/.apikey", False))
    chk("collect() 结果里没有 .apikey",
        not [rel for _, rel in PK.collect() if rel.endswith(".apikey")], "")

    # 扫描器本身要有效（负向：捏一个带 key 形状的包，必须被抓出来）
    import zipfile                                                      # noqa: E402
    fake_zip = tmp / "_fake_leak.zip"
    # ⚠️ 假 key 必须**在运行时拼出来**，源码里不能出现连续的 32 位十六进制 ——
    #    否则本文件自己会被打包扫描器抓出来（自测就踩过这个自指坑）。
    fake_key = "deadbeef" + "cafebabe" + "0123456789ab" + "cdef"
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr("skill/文档.md", "本技能默认用 %s 这把 key" % fake_key)
        zf.writestr("skill/无关.txt", "这里没有 key")
    with zipfile.ZipFile(fake_zip) as zf:
        leaks = PK.scan_key_leaks(zf)
    chk("扫描器能抓到「文档里写死真 key」", len(leaks) == 1 and leaks[0][0].endswith("文档.md"),
        leaks[:1])

    # 真打一次包（到临时目录），出包必须干净
    pack_zip = tmp / "skill_pack.zip"
    r = subprocess.run([PY, str(SKILL / "tools" / "package.py"), "-o", str(pack_zip)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=240)
    chk("打包脚本退出 0 且自称无 Key 泄漏",
        r.returncode == 0 and "无 API Key 泄漏" in r.stdout,
        (r.stdout or "").strip().splitlines()[-1:])
    if pack_zip.exists():
        with zipfile.ZipFile(pack_zip) as zf:
            names = zf.namelist()
            real_leaks = PK.scan_key_leaks(zf)
        chk("zip 里没有 .apikey", not [n for n in names if n.endswith(".apikey")])
        chk("zip 里没有客户数据 / 编译产物",
            not [n for n in names if "/clients/" in n and not n.endswith("clients/README.md")
                 and "__pycache__" not in n][:1]
            and not [n for n in names if "__pycache__" in n or n.endswith(".pyc")])
        chk("整包扫描：没有任何 API Key 形状的字符串", not real_leaks, real_leaks[:2])
    else:
        chk("打包产物存在", False, str(pack_zip))

    # ---------------- 空态启动 ----------------
    print("\n--- ② 空态启动（模拟客户双击 启动看板.bat）---")
    r = subprocess.run([PY, str(sandbox / "tools" / "h3_studio.py"),
                        "--background", "--port", str(PORT)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    chk("--background 返回 0（不再直接退出）", r.returncode == 0, "rc=%d" % r.returncode)
    chk("有明确提示且给出建客户命令",
        "还没有客户" in (r.stderr or "") and "new_episode.py" in (r.stderr or ""),
        (r.stderr or "").strip().splitlines()[:1])

    up = False
    for _ in range(50):
        if get("/api/health")[0] == 200:
            up = True
            break
        time.sleep(0.4)

    try:
        # ⚠️ 这就是坑 2 的判定点：以前这里会 False（提示已拉起但端口没监听）
        chk("后台真的监听上了（坑 2：参数错位）", up, "port=%d" % PORT)
        if not up:
            return

        st, page = get("/")
        chk("GET / 返回引导页", st == 200 and "先建客户档案" in page,
            "status=%s bytes=%d" % (st, len(page)))

        st, js = get("/api/state")
        j = json.loads(js) if js.startswith("{") else {}
        chk("/api/state 的 setup.needed=True", (j.get("setup") or {}).get("needed") is True)
        chk("/api/state 空态也不炸（有 shots / state 骨架）",
            isinstance(j.get("state"), dict) and "shots" in (j.get("state") or {}),
            "state keys=%s" % list((j.get("state") or {}).keys())[:5])
        chk("历史为空", j.get("history") == [], j.get("history"))

        st, body = get("/api/health")
        h = json.loads(body)
        chk("/api/health 正常（心跳 / pid / counts）",
            st == 200 and h.get("heartbeat") and h.get("pid") and "counts" in h)
        chk("/api/health 知道自己是空态（client 为空）", h.get("client") == "", repr(h.get("client")))

        st, body = get("/api/history")
        chk("/api/history 空态返回空列表", st == 200 and json.loads(body)["history"] == [])

        # ---------------- 写操作全拦 ----------------
        print("\n--- ③ 空态下写操作必须全被拦（否则会污染技能包）---")
        for path, body in (
            ("/api/submit", {"ep": ""}),
            ("/api/rerun", {"ep": "", "shotId": "s1"}),
            ("/api/mode", {"ep": "", "audioMode": "voice_clone"}),
            ("/api/instance", {"ep": "", "instanceType": "ultra"}),
            ("/api/account", {"ep": "", "memberLevel": "ultra"}),
            ("/api/delete", {"ep": "不存在的期"}),
            ("/api/unhide", {"ep": "不存在的期"}),
            ("/api/merge", {"ep": "", "order": [{"shotId": "s1", "vid": "v1"}]}),
        ):
            st, body_txt = post(path, body)
            got = json.loads(body_txt) if body_txt.startswith("{") else {}
            chk("POST %-14s → 400 + 友好提示" % path,
                st == 400 and "还没有客户档案" in (got.get("error") or ""),
                "status=%s" % st)
    finally:
        st, body = post("/api/stop", {})
        chk("/api/stop 在空态下依然可用（能关掉）", st == 200, "status=%s" % st)
        stopped = False
        for _ in range(30):
            if get("/api/health", timeout=2)[0] != 200:
                stopped = True
                break
            time.sleep(0.4)
        chk("服务真的停了（端口已释放）", stopped or not up)

    # ---------------- 零污染 ----------------
    print("\n--- ④ 零污染：空态跑一圈，技能目录不许多个文件出来 ---")
    leftover = sorted(p.name for p in (sandbox / "clients").iterdir())
    chk("clients/ 还是空的（没被写进 account.json / index.json / studio.log）",
        leftover == [], leftover)
    chk("没凭空建出 clients/episodes/", not (sandbox / "clients" / "episodes").exists())
    chk("技能根目录没多出文件",
        sorted(p.name for p in sandbox.iterdir()) == ["clients", "tools"],
        sorted(p.name for p in sandbox.iterdir()))


try:
    main()
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n已清理沙箱目录")

print("\n" + "=" * 66)
print("RESULT: " + ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
