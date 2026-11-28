#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_win_encoding.py — Windows 中文环境的 stdio 编码防线（看板「一闪就没」的根因）

为什么必须有这个测试（真实事故，2026-09-18）
--------------------------------------------
客户双击 `启动看板.bat`，黑窗口几秒后自己关了，`http://127.0.0.1:8787` 打不开，
**全程没有任何提示**。`clients/NORCY/studio.log` 里躺着崩栈：

    UnicodeEncodeError: 'gbk' codec can't encode character '\\u25b6' in position 17
      h3_studio.py:945  in loop → log("▶ 后台启动 · …")   →  h3_studio.py:106  print(line)
      h3_studio.py:1503 in main → print("  🎬 数字人成片台已启动")

根因：`--background` 用 `DETACHED_PROCESS` 起子进程 —— **它没有控制台**。此时 Python 按
locale 编码（简体中文 = GBK/cp936）建 `sys.stdout`，`▶`(U+25B6)、`🎬`(U+1F3AC)、`✅`
全都编不出来 → 抛异常。调度线程死在第一行日志、主线程紧接着死在「已启动」那行 →
**进程在 `serve_forever()` 之前就退出了**，端口从未开始监听。

🔴 关键认知：`.bat` 里的 `chcp 65001` **救不了** —— chcp 只改控制台代码页，而
   DETACHED 子进程压根没有控制台。真正决定子进程 stdio 编码的只有
   `PYTHONUTF8` / `PYTHONIOENCODING` 这两个环境变量。

本套件锁死四件事（全部零网络、零花费、零真实提交）：
  ① 雷是真的：GBK stdout 上 print('▶') 必抛（基线，防止有人以为这是玄学）
  ② `patch_stdio()` 之后不再抛，且 `log()` 写**文件**仍是完整 UTF-8（文件不许被降级）
  ③ `spawn_env()` 必须带 `PYTHONUTF8` + `PYTHONIOENCODING`
  ④ 事故现场的两个崩溃点（loop 第一行日志 / 「已启动」横幅）在 GBK 下真能跑通；
     并且真起一个服务实例，端口必须连得上 —— 这才是「看板能打开」的正面验证

⚠️ 本套件会临时建一个客户目录 `_tENC编码`，结束即清（与其他套件同规矩）。
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
sys.path.insert(0, str(Path(__file__).resolve().parent))   # 为了 import _env
import _env as _tenv                                          # noqa: E402
_tenv.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
sys.path.insert(0, str(TOOLS))

import h3_common as HC                                                # noqa: E402

PORT = 8797                    # ⚠️ 与其他套件错开端口
CLIENT = "_tENC编码"
PY = sys.executable
# 探针日志一律落 %TEMP%，**不写进技能目录** —— 否则会污染交付包，还会踩
# test_empty_state 的「技能根目录没多出文件」那条断言。
TMPDIR = Path(tempfile.gettempdir()) / "h3_enc_test"
TMPDIR.mkdir(parents=True, exist_ok=True)

PASS = FAIL = 0


def rm(p):
    """删探针文件。本机 unlink 被 safe-delete 接管，句柄没关时会失败 —— 一律吞掉，
    它落在 %TEMP% 里，残留无害。"""
    try:
        Path(p).unlink(missing_ok=True)
    except Exception:                                                 # noqa: BLE001
        pass


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✅ " + msg)
    else:
        FAIL += 1
        print("  ❌ " + msg)


def gbk_env():
    """模拟 DETACHED 子进程的 stdio 环境：GBK，且不带任何 UTF-8 覆盖。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "gbk"
    env.pop("PYTHONUTF8", None)
    return env


def run_child(code, env, timeout=60):
    """跑一段子进程代码，stdout/stderr 都收回来。返回 (rc, 合并输出)"""
    r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=timeout,
                       cwd=str(SKILL))
    return r.returncode, (r.stdout or "") + (r.stderr or "")


print("准备：Windows 中文环境 stdio 编码防线（零网络、零花费）")
print(f"    Python  = {PY}")
print(f"    locale  = {sys.getfilesystemencoding()} / preferred={__import__('locale').getpreferredencoding(False)}")
print()

# ---------------------------------------------------------------- ① 基线：雷是真的
print("--- ① 基线：GBK stdout 上打印 ▶/🎬 必抛 UnicodeEncodeError（事故原理）---")
rc, out = run_child("print('\\u25b6 \\U0001f3ac \\u2705 ok')", gbk_env())
ck(rc != 0 and "UnicodeEncodeError" in out,
   f"GBK + print('▶ 🎬 ✅') → 抛 UnicodeEncodeError（rc={rc}）"
   + ("" if "UnicodeEncodeError" in out else "（没抛？说明本机 locale 已不是 GBK，此条基线失效）"))
print()

# ---------------------------------------------------------------- ② patch_stdio
print("--- ② patch_stdio() 之后：不抛，且文件副本仍为完整 UTF-8 ---")
tmp_log = TMPDIR / "_enc_tmp.log"
rm(tmp_log)
CHILD_PATCH = (
    "import sys\n"
    f"sys.path.insert(0, r'{TOOLS}')\n"
    "from h3_common import patch_stdio\n"
    "patch_stdio()\n"
    "print('\\u25b6 \\U0001f3ac \\u2705 中文照常')\n"
    "import h3_studio as ST\n"
    f"ST.log('\\u25b6 后台启动 \\u00b7 客户=NORCY \\u00b7 \u2705 中文完整', r'{tmp_log}')\n"
    "print('DONE')\n"
)
rc, out = run_child(CHILD_PATCH, gbk_env())
ck(rc == 0 and "DONE" in out and "UnicodeEncodeError" not in out,
   f"GBK 下 patch_stdio() + h3_studio.log() 全程不抛（rc={rc}）")
if tmp_log.exists():
    body = tmp_log.read_text(encoding="utf-8")
    ck("\u25b6 后台启动" in body and "客户=NORCY" in body,
       "**文件**里仍是完整 UTF-8（符号没被降级成 ?）")
    rm(tmp_log)
else:
    ck(False, "log() 没写出文件")
print()

# ---------------------------------------------------------------- ③ spawn_env
print("--- ③ spawn_env() 必须钉死 UTF-8（chcp 救不了无控制台子进程）---")
env = HC.spawn_env()
ck(env.get("PYTHONUTF8") == "1", f"PYTHONUTF8 = {env.get('PYTHONUTF8')!r}")
ck("utf-8" in str(env.get("PYTHONIOENCODING", "")).lower(),
   f"PYTHONIOENCODING = {env.get('PYTHONIOENCODING')!r}")
ck("replace" in str(env.get("PYTHONIOENCODING", "")),
   "PYTHONIOENCODING 带 errors=replace（再兜一层）")
print()

# ---------------------------------------------------------------- ④ 源码守卫
print("--- ④ 源码守卫：补丁与自检不许被删掉 ---")
studio_src = (TOOLS / "h3_studio.py").read_text(encoding="utf-8")
ck("patch_stdio()" in studio_src,
   "h3_studio.py 调用了 patch_stdio()（模块级，兜住所有 print）")
ck("env=spawn_env()" in studio_src,
   "h3_studio.py 给 DETACHED 子进程传了 env=spawn_env()")
ck("patch_stdio()" in (TOOLS / "bootstrap.py").read_text(encoding="utf-8"),
   "bootstrap.py 也打了补丁（它的提示里也有 ✅/❌/⚠）")
bat = (SKILL / "启动看板.bat").read_text(encoding="utf-8", errors="replace")
ck("PYTHONUTF8=1" in bat, "启动看板.bat 里设了 PYTHONUTF8=1")
ck("PYTHONIOENCODING" in bat, "启动看板.bat 里设了 PYTHONIOENCODING")
ck("wait_port.py" in bat, "启动看板.bat 会确认服务**真的**起来了（不再拉起来就当成功）")
print()

# ---------------------------------------------------------------- ⑤ 事故现场两个崩溃点
print("--- ⑤ 事故现场：两个崩溃点在 GBK 下必须能跑通 ---")
CHILD_SITE = (
    "import sys\n"
    f"sys.path.insert(0, r'{TOOLS}')\n"
    "import h3_studio as ST\n"
    "ST.log('\\u25b6 后台启动 \\u00b7 客户=NORCY \\u00b7 端口=8787 \\u00b7 key=0faa5550****303d')\n"
    "print('=' * 74)\n"
    "print('  \\U0001f3ac 数字人成片台已启动')\n"
    "print('     客户：NORCY')\n"
    "print('     API Key：\\u274c 未找到（提交会失败）')\n"
    "print('ALL_SITES_OK')\n"
)
rc, out = run_child(CHILD_SITE, gbk_env())
ck(rc == 0 and "ALL_SITES_OK" in out and "UnicodeEncodeError" not in out,
   f"崩溃点①(loop 首行日志) + ②(「已启动」横幅) 在 GBK 下都通过（rc={rc}）")
print()

# ---------------------------------------------------------------- ⑥ 真起服务
print("--- ⑥ 正面验证：真起服务，端口必须连得上 ---")
root = HC.client_dir(CLIENT)
if root.exists():
    shutil.rmtree(root, ignore_errors=True)
root.mkdir(parents=True, exist_ok=True)


def start_studio(env, log_name):
    """起一个真实服务实例，返回 (端口可连, 进程存活, 日志正文)；结束即关。

    ⚠️ 先 close 日志句柄再删文件 —— 句柄还开着时本机的 safe-delete 会拒绝删除。
    """
    log_path = TMPDIR / log_name
    proc = None
    logf = None
    try:
        logf = open(log_path, "w", encoding="utf-8", errors="replace")
        proc = subprocess.Popen(
            [PY, str(TOOLS / "h3_studio.py"), "--client", CLIENT, "--port", str(PORT)],
            stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            env=env, cwd=str(SKILL),
        )
        up = False
        for _ in range(40):
            time.sleep(0.5)
            if proc.poll() is not None:
                break
            s = socket.socket(); s.settimeout(1)
            try:
                s.connect(("127.0.0.1", PORT)); up = True
            except OSError:
                pass
            finally:
                s.close()
            if up:
                break
        alive = proc.poll() is None
        time.sleep(0.4)                       # 等服务把启动横幅 flush 下来
        logf.flush()
        body = log_path.read_text(encoding="utf-8", errors="replace")
        return up, alive, body
    finally:
        if proc and proc.poll() is None:
            try:
                proc.terminate(); proc.wait(timeout=8)
            except Exception:                                         # noqa: BLE001
                try:
                    proc.kill()
                except Exception:                                     # noqa: BLE001
                    pass
        if logf and not logf.closed:
            logf.close()
        rm(log_path)
        time.sleep(0.6)                                               # 等端口释放


# ⑥a 兜底层：就算子进程拿到 GBK（patch_stdio 单独扛），服务也必须能起来
up, alive, body = start_studio(gbk_env(), "_enc_gbk.log")
ck(up, f"GBK 环境（无 UTF-8 变量）下端口 :{PORT} 仍能监听（patch_stdio 兜住了）")
ck(alive, "进程没有在 serve_forever 之前退出（事故的直接症状）")
ck("Traceback" not in body and "UnicodeEncodeError" not in body,
   "GBK 环境下启动日志里没有 Traceback / UnicodeEncodeError")
print()

# ⑥b 正式层：真后台子进程拿的是 spawn_env()，日志必须是完整 UTF-8
up2, alive2, body2 = start_studio(HC.spawn_env(), "_enc_utf8.log")
ck(up2 and alive2, f"spawn_env 环境下端口 :{PORT} 已监听且进程存活")
ck("数字人成片台已启动" in body2, "「已启动」横幅在日志里是完整中文（UTF-8 未被降级）")
ck("\u25b6 后台启动 · 客户=" in body2, "调度线程第一行日志中文完整、▶ 符号保留")
ck("Traceback" not in body2, "spawn_env 环境下无 Traceback")

# 趁服务还活着，验 wait_port 的**成功**分支
proc2 = None
logf2 = None
try:
    wp_log = TMPDIR / "_enc_wp.log"
    logf2 = open(wp_log, "w", encoding="utf-8", errors="replace")
    proc2 = subprocess.Popen(
        [PY, str(TOOLS / "h3_studio.py"), "--client", CLIENT, "--port", str(PORT)],
        stdout=logf2, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
        env=HC.spawn_env(), cwd=str(SKILL),
    )
    for _ in range(40):
        time.sleep(0.5)
        if proc2.poll() is not None:
            break
        s = socket.socket(); s.settimeout(1)
        try:
            s.connect(("127.0.0.1", PORT)); break
        except OSError:
            pass
        finally:
            s.close()
    r_ok = subprocess.run([PY, str(TOOLS / "wait_port.py"),
                           "--port", str(PORT), "--timeout", "5"],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(SKILL), timeout=60)
    ck(r_ok.returncode == 0 and "已就绪" in r_ok.stdout,
       f"wait_port 对活着的服务返回 0（rc={r_ok.returncode}）")
finally:
    if proc2 and proc2.poll() is None:
        try:
            proc2.terminate(); proc2.wait(timeout=8)
        except Exception:                                             # noqa: BLE001
            try:
                proc2.kill()
            except Exception:                                         # noqa: BLE001
                pass
    if logf2 and not logf2.closed:
        logf2.close()
    rm(TMPDIR / "_enc_wp.log")
    time.sleep(0.6)
print()

# ---------------------------------------------------------------- ⑦ wait_port 自检
print("--- ⑦ wait_port.py：起不来要「自己说话」，而不是一闪而过 ---")
r = subprocess.run([PY, str(TOOLS / "wait_port.py"), "--port", "8796", "--timeout", "2"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   cwd=str(SKILL), timeout=60)
ck(r.returncode == 1, f"端口没人听 → 退出码 1（拿到 {r.returncode}）")
ck("没监听" in r.stdout and "常见原因" in r.stdout,
   "失败时打印了「没监听」+ 常见原因（不再是黑窗口一闪）")
print()

# ---------------------------------------------------------------- 收尾
shutil.rmtree(root, ignore_errors=True)
if not any(HC.clients_dir().iterdir()):
    print("已清理测试客户目录")
print()

print("=" * 66)
print(f"共 {PASS + FAIL} 项 · ✅ {PASS} · ❌ {FAIL}")
print("ALL OK" if FAIL == 0 else "HAS FAILURE")
sys.exit(1 if FAIL else 0)
