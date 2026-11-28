#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bootstrap.py — 环境自举：客户机器上缺什么就补什么（H3 通用版）

检查 / 处理顺序
--------------
① Python 版本（本技能要 ≥3.8；WorkBuddy 自带 3.13，一般无需处理）
② **ffmpeg** —— 合并片段 / 抽帧自检要用。没有就自动装：
     先试 winget，失败则从 **npmmirror 国内镜像** 下 zip 解压到本技能 `bin/ffmpeg/`
③ API Key 是否配好
④ clients/ 是否已有客户
⑤ 看板端口 8787 是否被占

用法
----
    python tools/bootstrap.py            # 检查 + 按需安装
    python tools/bootstrap.py --check     # 只体检，不动任何东西
    python tools/bootstrap.py --quiet     # 静默（被 启动看板.bat 调用）
"""

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import SKILL_DIR, clients_dir, load_json, patch_stdio, safe_rmtree   # noqa: E402

# 本文件的提示里带 ✅/❌/⚠ 等符号，在 GBK stdout（无控制台的 .bat 子进程）上会
# UnicodeEncodeError → 整个引导过程静默中止。见 h3_common.patch_stdio 的实锤事故。
patch_stdio()

NPM_MIRROR_LIST = "https://registry.npmmirror.com/-/binary/ffmpeg-builds/"
BIN_DIR = SKILL_DIR / "bin" / "ffmpeg"


def say(msg, quiet=False, force=False):
    if not quiet or force:
        print(msg, flush=True)


# ---------------------------------------------------------------- 检查项
def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p, "PATH"
    for c in (BIN_DIR / "bin" / "ffmpeg.exe", BIN_DIR / "ffmpeg.exe",
              Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
              Path(r"C:\ffmpeg\bin\ffmpeg.exe")):
        if c.exists():
            return str(c), "技能自带/常见位置"
    return "", ""


def ffmpeg_ok(exe):
    try:
        r = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=20)
        return r.returncode == 0, (r.stdout or "").splitlines()[0] if r.stdout else ""
    except Exception:                                            # noqa: BLE001
        return False, ""


# ---------------------------------------------------------------- 安装 ffmpeg
def try_winget(quiet=False):
    if not shutil.which("winget"):
        return False, "本机没有 winget"
    say("      → 尝试 winget 安装（可能需要几十秒）…", quiet)
    for pkg in ("Gyan.FFmpeg", "FFmpeg"):
        try:
            r = subprocess.run(
                ["winget", "install", "--id", pkg, "-e", "--silent",
                 "--accept-source-agreements", "--accept-package-agreements"],
                capture_output=True, text=True, timeout=1200)
            if r.returncode == 0:
                return True, f"winget 安装 {pkg} 成功"
        except Exception as e:                                   # noqa: BLE001
            return False, f"winget 异常：{e}"
    return False, "winget 安装未成功"


def npmmirror_url():
    """从 npmmirror 二进制镜像里挑最新的 win64-gpl.zip（不硬编码版本号）"""
    req = urllib.request.Request(NPM_MIRROR_LIST, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        items = json.loads(r.read().decode("utf-8"))
    cands = [x for x in items if str(x.get("name", "")).lower().endswith("win64-gpl.zip")]
    if not cands:
        return "", ""
    cands.sort(key=lambda x: str(x.get("date") or ""), reverse=True)
    top = cands[0]
    return str(top.get("url") or ""), str(top.get("name") or "")


def download_ffmpeg(quiet=False):
    if os.name != "nt":
        return False, "非 Windows 系统，请用系统包管理器装 ffmpeg（apt install ffmpeg / brew install ffmpeg）"
    try:
        url, name = npmmirror_url()
    except Exception as e:                                       # noqa: BLE001
        return False, f"取镜像列表失败：{e}"
    if not url:
        return False, "镜像里没找到 win64-gpl.zip"
    say(f"      → 从国内镜像下载 {name}（约 100MB，稍等）…", quiet)
    tmp = Path(tempfile.mkdtemp(prefix="h3ff_"))
    zp = tmp / name
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=900) as r, open(zp, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, mark = 0, 0
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total and got * 10 // total > mark:
                    mark = got * 10 // total
                    say(f"        {mark * 10}%", quiet, force=(mark % 5 == 0))
        say("      → 解压 …", quiet)
        if BIN_DIR.exists():
            safe_rmtree(BIN_DIR)
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zp) as z:
            z.extractall(BIN_DIR)
    except Exception as e:                                       # noqa: BLE001
        return False, f"下载/解压失败：{e}"
    finally:
        safe_rmtree(tmp)

    exe = list(BIN_DIR.rglob("ffmpeg.exe"))
    if not exe:
        return False, "解压后没找到 ffmpeg.exe"
    return True, str(exe[0])


def first_client():
    # 🔴 必须走 clients_dir()，不能是 SKILL_DIR / "clients"（2026-09-24 修）：
    #    数据目录是**可配置**的（set_storage.py，客户常挪到 D 盘）。写死技能目录的话，
    #    数据一挪走，这里就报「还没有客户目录」—— 客户明明有客户，体检却说没有。
    d = clients_dir()
    if not d.is_dir():
        return ""
    for p in sorted(d.iterdir()):
        if p.is_dir() and not p.name.startswith(("_", ".")):
            return p.name
    return ""


def api_key_ok():
    """按**与 `h3_studio.find_api_key()` 相同的优先级**判断有没有 key。

    🔴 2026-09-20 修：以前这里**漏了技能根目录的 `.apikey`**（也不看客户 `account.json`），
    结果 `.apikey` 明明配好了，体检却报「❌ 没找到」—— 客户第一眼就被误导。
    顺序：config.json → 环境变量 → **技能 `.apikey`** → 客户 `account.json`。

    🔴 2026-11-07 安全整改：**不再读 `~/.workbuddy/MEMORY.md`**（越界读宿主记忆文件、
    且正则抓到的可能是别的账号的 key）。缺 key 就是缺，交给话术去要。
    """
    cfg = load_json(SKILL_DIR / "config.json", {}) or {}
    if cfg.get("apiKey"):
        return True, "config.json"
    for k in ("H3_API_KEY", "RUNNINGHUB_API_KEY", "RH_API_KEY"):
        if os.environ.get(k):
            return True, f"环境变量 {k}"
    own = SKILL_DIR / ".apikey"                                   # ★ 技能自带（本版权威来源）
    try:
        if own.exists() and own.read_text(encoding="utf-8").strip():
            return True, ".apikey"
    except OSError:
        pass
    c = first_client()
    if c:
        acc = load_json(clients_dir() / c / "account.json", {}) or {}
        if acc.get("apiKey"):
            return True, f"clients/{c}/account.json"
    return False, ""


def port_free(port=8787):
    with socket.socket() as sk:
        sk.settimeout(0.5)
        return sk.connect_ex(("127.0.0.1", port)) != 0


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="H3 通用版环境自举")
    ap.add_argument("--check", action="store_true", help="只体检，不安装")
    ap.add_argument("--quiet", action="store_true", help="安静模式")
    ap.add_argument("--port", type=int, default=8787)
    args = ap.parse_args()
    q = args.quiet
    issues = []

    say("=" * 66, q, force=True)
    say("  数字人成片台 · 环境体检", q, force=True)
    say("=" * 66, q, force=True)

    # ① Python
    v = sys.version_info
    ok_py = v >= (3, 8)
    say(f"  ① Python      {'✅' if ok_py else '❌'} {v.major}.{v.minor}.{v.micro}", q, force=True)
    if not ok_py:
        issues.append("Python 版本过低（需 ≥3.8）")

    # ② ffmpeg
    exe, where = find_ffmpeg()
    good, ver = (ffmpeg_ok(exe) if exe else (False, ""))
    if good:
        say(f"  ② ffmpeg      ✅ {ver[:64]}", q, force=True)
        say(f"                 （{where}：{exe}）", q)
    elif args.check:
        say("  ② ffmpeg      ⚠ 没找到（合并/抽帧要用）", q, force=True)
        issues.append("缺 ffmpeg（只影响合并与抽帧，单条生成不受影响）")
    else:
        say("  ② ffmpeg      ⚠ 没找到 → 开始自动安装", q, force=True)
        done, info = try_winget(q)
        if not done:
            say(f"      winget 不行（{info}），改用国内镜像", q)
            done, info = download_ffmpeg(q)
        if done:
            if "exe" in info.lower() or Path(info).exists():
                os.environ["PATH"] = str(Path(info).parent) + os.pathsep + os.environ.get("PATH", "")
            say(f"     ✅ 安装完成：{info}", q, force=True)
            say("     ⚠ 若当前窗口还用不了，重新打开 启动看板.bat 即可（PATH 已写入）", q)
        else:
            say(f"     ❌ 自动安装失败：{info}", q, force=True)
            say("     手动安装（1 分钟）：", q)
            say("       1) 打开 https://registry.npmmirror.com/binary.html?path=ffmpeg-builds/", q)
            say("       2) 下载 ffmpeg-*-win64-gpl.zip 解压", q)
            say(f"       3) 把里面的 bin 文件夹整个放到：{BIN_DIR / 'bin'}", q)
            issues.append("ffmpeg 未装成功，合并功能不可用")

    # ③ API Key
    ok_key, src = api_key_ok()
    say(f"  ③ API Key     {'✅ 已配置（' + src + '）' if ok_key else '❌ 没找到'}", q, force=True)
    if not ok_key:
        # 🔴 接入话术（用户 2026-09-20 定）：**不给客户指路第三方平台**。
        #    没 key = 找NORCY要测试 key → 先充 10 元跑测试 → 满意了再谈付费独立部署。
        say("       还没配 API Key。在 WorkBuddy 里说一句「**我要测试 Key**」即可 ——"
            " 我会给你一个NORCY提供的测试 Key。", q, force=True)
        say("       ⚠ 拿到后先充 10 元额度再开跑（提交渲染要扣费，余额不足会直接失败）。",
            q, force=True)
        say("       测试满意、能用在你自己生产上之后，再找NORCY安排付费独立部署（独立接口）。",
            q, force=True)
        issues.append("还没配 API Key —— 说一句「我要测试 Key」找NORCY要测试 Key"
                      "（先充 10 元额度再测；满意后找NORCY做付费独立部署）")

    # ④ 客户
    c = first_client()
    say(f"  ④ 客户        {'✅ ' + c if c else '⚠ 还没有客户目录'}", q, force=True)
    if not c:
        issues.append("还没建客户（跑：python tools/new_episode.py --client <客户名> --init）")

    # ⑤ 端口
    pf = port_free(args.port)
    say(f"  ⑤ 端口 {args.port}   {'✅ 可用' if pf else 'ℹ 已被占用（说明看板已经在跑了）'}", q, force=True)

    say("", q, force=True)
    if issues:
        say("  ⚠ 待处理：", q, force=True)
        for i in issues:
            say(f"     · {i}", q, force=True)
    else:
        say("  ✅ 一切就绪，可以直接跑。", q, force=True)
    say("=" * 66, q, force=True)
    return 0 if not issues else (0 if args.check else 1)


if __name__ == "__main__":
    sys.exit(main())
