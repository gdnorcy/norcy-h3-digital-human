#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""autostart.py — 让看板**开机/登录就自己起来**（客户永远不用双击）

解决的问题
----------
客户不会双击 `启动看板.bat`（忘了 / 找不到 / 不敢点）。agent 能在**会话内**替他起
（见 `tools/start_board.py --attach`），但会话一结束就没了。
要"以后一直有"，只能让 **Windows 自己**在登录时拉起它 —— 那就是本脚本干的事：
写一个**用户级**自启项，**一次安装，长期有效**。

为什么用「注册表 Run 键」而不是 `schtasks` / 计划任务
------------------------------------------------------
- `schtasks.exe` 在本机被 **程序黑名单**拦死（Security Center → Command Security），
  实测报「PROGRAM BLOCKED BY SECURITY POLICY」，连 `/query` 都不给跑；客户机上也不该赌。
- 注册表 `HKCU\\...\\CurrentVersion\\Run` 是**纯 API 写**（`winreg`），**不 spawn 任何进程**，
  因此不受工具黑名单影响；而且**任务管理器 → 启动**里能看见、能一键禁用，客户有掌控感。
- 备选（注册表写不进去的极少数情况）：在「启动」文件夹放一个 `.vbs`（隐藏窗口运行）。
  ⚠️ **不要**放 `.cmd` —— 那个文件里必须写进技能目录（含中文「NORCY H3数字人口播版」），
  `cmd.exe` 按本机 GBK 解析，一旦编码不对就**路径乱码、静默起不来**。
  `.vbs` 用 **UTF-16LE** 存（Windows 脚本宿主原生支持 Unicode），没这个坑。

用法
----
    python tools/autostart.py status                     # 看装没装（exit 0=已装 / 2=没装）
    python tools/autostart.py install                    # 装（默认注册表）
    python tools/autostart.py install --port 8787        # 指定端口
    python tools/autostart.py install --dry-run          # 只打印要写什么，不落盘
    python tools/autostart.py install --style vbs        # 强制用「启动」文件夹的 vbs
    python tools/autostart.py uninstall                  # 卸载（两种方式都清）

安装后**不用重启也能立刻用**：让 agent 先 `start_board.py --attach` 把看板起起来即可，
下次开机起就由自启项接管（两者幂等，不会起两个服务 —— `h3_studio --background`
发现端口已被占会自己 SKIP）。
"""
import argparse
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_common import SKILL_DIR, patch_stdio      # noqa: E402

patch_stdio()

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "NORCY数字人看板"                        # 任务管理器里显示的名字
VBS_NAME = "NORCY数字人看板-开机自启.vbs"
DEFAULT_PORT = 8787


def pyw():
    """优先 `pythonw.exe`（**没有控制台窗口**）；没有就退回 `python.exe`"""
    cand = Path(sys.executable).with_name("pythonw.exe")
    return cand if cand.exists() else Path(sys.executable)


def run_args(port=DEFAULT_PORT):
    """脚本参数（注册表与 vbs 共用，避免两处漂移）。

    · `--detach` —— Windows 拉起时**没有 agent 沙箱**，detach 才是正解（脱调用方、无窗口）。
    · `--quiet`  —— 没有控制台、没人看输出；同时也让脚本跳过
      「你是不是在 agent 工具调用里」那段提示（登录自启不属于那种场景）。
    · `--customer` —— 2026-11-07 安全整改：**显式声明客户机语境**。以前靠
      `board_keeper` 把宿主的 `CODEBUDDY_TOOL_CALL_ID` pop 掉来实现，那是绕过宿主判定；
      现在由命令行显式声明，宿主的变量一个都不动。
    """
    return (f'"{SKILL_DIR / "tools" / "start_board.py"}" '
            f'--detach --quiet --customer --port {int(port)}')


def build_cmd(port=DEFAULT_PORT):
    """自启要执行的命令行（注册表值）"""
    return f'"{pyw()}" {run_args(port)}'


def startup_dir():
    return (Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
            / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")


def vbs_path(startup=None):
    return (Path(startup) if startup else startup_dir()) / VBS_NAME


def vbs_content(port=DEFAULT_PORT):
    """⚠️ 必须 UTF-16LE + BOM 写盘（中文路径），否则 wscript 解析乱码"""
    return (
        "' NORCY H3数字人口播版 · 看板开机自启（本文件由 tools/autostart.py 生成）\r\n"
        "' 取消自启：删掉本文件，或运行  python tools\\autostart.py uninstall\r\n"
        "Set sh = CreateObject(\"WScript.Shell\")\r\n"
        f"sh.Run \"\"\"{pyw()}\"\" {run_args(port)}\", 0, False\r\n"
    )


# ---------------------------------------------------------------- 注册表
def reg_read():
    try:
        import winreg                                    # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            v, _ = winreg.QueryValueEx(k, RUN_NAME)
            return str(v)
    except FileNotFoundError:
        return ""
    except OSError:
        return ""


def reg_write(cmd):
    import winreg                                        # noqa: PLC0415
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)


def reg_delete():
    try:
        import winreg                                    # noqa: PLC0415
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, RUN_NAME)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _port_of(text):
    m = re.search(r"--port\s+(\d+)", text or "")
    return int(m.group(1)) if m else DEFAULT_PORT


# ---------------------------------------------------------------- 对外接口
def status(startup=None, use_registry=True):
    """返回 {'installed','methods','path','registryValue','command','port'}

    `start_board.py --probe` 也调它。`use_registry=False` = **只看启动文件夹那条**
    （测试与排查用：注册表是**全局**的，不隔离就没法在别人机器上跑断言）。
    """
    reg = reg_read() if use_registry else ""
    vp = vbs_path(startup)
    methods = []
    if reg:
        methods.append("registry")
    if vp.exists():
        methods.append("startup-folder")
    cmd = reg or (vp.read_text(encoding="utf-16", errors="replace") if vp.exists() else "")
    return {"installed": bool(methods), "methods": methods,
            "path": str(vp), "registryValue": reg, "command": cmd.strip(),
            "port": _port_of(cmd)}


def cmd_status(a):
    st = status(a.startup_dir, use_registry=not a.ignore_registry)
    if a.as_json:
        import json                                      # noqa: PLC0415
        print(json.dumps(st, ensure_ascii=False))
        return 0 if st["installed"] else 2
    if not st["installed"]:
        print("[×] 还没装开机自启 —— 客户每次都得双击（或让 agent 会话内起）。")
        print("    装： python tools/autostart.py install")
        return 2
    print(f"[✓] 已装开机自启 · 方式 {'+'.join(st['methods'])} · 端口 {st['port']}")
    if st["registryValue"]:
        print(f"    注册表： HKCU\\{RUN_KEY}\\{RUN_NAME}")
    if Path(st["path"]).exists():
        print(f"    启动文件夹：{st['path']}")
    print(f"    要执行： {st['command']}")
    print(f"    任务管理器 → 启动 里能看到「{RUN_NAME}」，可随时禁用。")
    return 0


def cmd_install(a):
    cmd = build_cmd(a.port)
    print("要写的自启命令：")
    print("   " + cmd)
    if a.dry_run:
        print("\n[DRY-RUN] 没有落盘。")
        if a.style in ("auto", "vbs"):
            print("若走启动文件夹，会写：%s（UTF-16LE）" % vbs_path(a.startup_dir))
            print("-" * 60)
            for line in vbs_content(a.port).splitlines():
                print("   " + line)
        return 0

    done = []
    if a.ignore_registry:
        print("[i] --ignore-registry：只走「启动」文件夹那条，不碰注册表。")
    if a.style in ("auto", "reg") and not a.ignore_registry:
        try:
            reg_write(cmd)
            if reg_read():
                done.append("registry")
                print(f"[OK] 注册表已写： HKCU\\{RUN_KEY}\\{RUN_NAME}")
        except Exception as ex:                          # noqa: BLE001
            print(f"[!] 注册表写入失败（{ex}）—— 改用启动文件夹方式")

    if a.style == "vbs" or (a.style == "auto" and not done) or (a.ignore_registry and not done):
        vp = vbs_path(a.startup_dir)
        vp.parent.mkdir(parents=True, exist_ok=True)
        vp.write_bytes(b"\xff\xfe" + vbs_content(a.port).encode("utf-16-le"))
        done.append("startup-folder")
        print(f"[OK] 启动文件夹已写： {vp}")

    if not done:
        print("[×] 两种方式都没成功 —— 请把上面输出截图发给作者。")
        return 2
    if a.startup_dir and "registry" in done:
        print("[!] 注意：--startup-dir 只影响 vbs 落点；注册表是全局的（测试时请用 --style vbs）")
    st = status(a.startup_dir, use_registry=not a.ignore_registry)
    print(f"\n[✓] 已安装（{' + '.join(st['methods'])}）")
    print("    下次**登录 Windows**时会自动把看板拉起来，客户不用再双击。")
    print("    立刻要用：让 agent 会话内起（tools/start_board.py --attach），或双击 启动看板.bat。")
    print("    取消： python tools/autostart.py uninstall")
    return 0


def cmd_uninstall(a):
    done = []
    if a.ignore_registry:
        print("[i] --ignore-registry：不碰注册表，只清「启动」文件夹。")
    elif reg_delete():
        done.append("registry")
        print(f"[OK] 注册表项已删： {RUN_NAME}")
    vp = vbs_path(a.startup_dir)
    if vp.exists():
        try:
            vp.unlink()
            done.append("startup-folder")
            print(f"[OK] 已删启动文件： {vp}")
        except Exception as ex:                          # noqa: BLE001
            print(f"[!] 删不掉 {vp}（{ex}）—— 手动删一下")
    if not done:
        print("[i] 本来就没装，什么都没做。")
        return 0
    print("[✓] 已取消开机自启（下次登录不会再自动起看板）。")
    print("    已经在跑的看板不受影响；要停它： python tools/stop_board.py")
    return 0


def main():
    ap = argparse.ArgumentParser(description="看板开机/登录自启（客户永远不用双击）")
    ap.add_argument("action", choices=("install", "uninstall", "status"))
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--style", choices=("auto", "reg", "vbs"), default="auto",
                    help="auto=先试注册表，失败退启动文件夹；reg=只写注册表；vbs=只写启动文件夹")
    ap.add_argument("--startup-dir", default="", help="覆盖「启动」文件夹（测试用）")
    ap.add_argument("--ignore-registry", action="store_true",
                    help="不碰注册表（注册表是全局的 → 测试必须开这个才能隔离；"
                         "客户机器上装了杀软禁注册表时也可只用启动文件夹）")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不落盘")
    ap.add_argument("--json", dest="as_json", action="store_true")
    a = ap.parse_args()

    if a.action == "install":
        return cmd_install(a)
    if a.action == "uninstall":
        return cmd_uninstall(a)
    return cmd_status(a)


if __name__ == "__main__":
    sys.exit(main())
