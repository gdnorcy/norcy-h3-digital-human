#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
package.py — 把本技能目录打包成可分享的 zip

用法
----
    # 打包到当前工作目录（默认排除客户数据）
    python tools/package.py

    # 指定输出路径
    python tools/package.py -o D:\\share\\NORCY H3数字人口播版_v1.0.zip

    # 先看看会打包哪些文件，不真的打
    python tools/package.py --list

    # 把某个客户的整套数据也带上（只在自己复用时用！）
    python tools/package.py --keep-clients

为什么默认排除 clients/
----------------------
`clients/<客户>/` 里是**真实客户数据**：主播形象图、场景图、音色样本、生成的片段与成片。
打包分发时带上它，等于把 A 客户的素材和成片交给 B 客户 —— 既是隐私问题也是专业问题。
所以默认只保留 `clients/README.md`（说明目录结构），其余一律不进包。

同样排除的还有：
  · `__pycache__/` `*.pyc`      编译产物
  · `bin/`                      bootstrap 自动下载的 ffmpeg（体积大，且客户机能自己装）
  · `*.log` `*.tmp`             运行日志与半截文件
  · **`.apikey`（含 `*.apikey`）**  🔴 见下
  · `<期>/videos/` `<期>/tasks/` `<期>/audio/`  生成的媒体（在 --keep-clients 下才会走到）

🔴 为什么必须排除 `.apikey`（2026-09-20 修：以前**漏了**）
-------------------------------------------------------
`.apikey` 里是**NORCY自己的真 API Key**。打包分发时带上它 =
**每个客户拿到的包里都躺着一把能被用的真 Key** —— 他们跑片扣的是NORCY账号的额度，
而且一旦外传就是持续漏财。客户应该走「**找NORCY要测试 Key**」那条路（见 SKILL.md 铁律 29）。
所以：① 打包**排除** `.apikey`；② 打完**自校验**：包里既不许有 `.apikey`，
也不许任何文本文件里出现 32 位十六进制的 key 形状字符串（防"文档里写死真 key"，SKILL.md 就踩过）。

打包前建议先跑一遍自检：
    python tests/run_all.py
    python tools/build_prompt.py examples/episode.sample.json --dry-run
"""

import argparse
import fnmatch
import os
import re
import sys
import zipfile
from pathlib import Path

# tools/package.py → tools/ → 技能根目录
SKILL_DIR = Path(__file__).resolve().parent.parent

# 目录级排除（相对技能根目录的路径前缀）
# 🔴 `%TEMP%/` 与 `_diag/` 必须在这里（2026-09-22 修：以前**漏了**，实测被打进客户包）：
#    · `%TEMP%/qc_sheets/*.jpg` 是历史某次把字面量 `%TEMP%` 当路径用、在技能根目录里
#      **真实建出来的**一个目录（第 01 期的抽帧 QC 条），纯垃圾；
#    · `_diag/` 是本机排障快照，含本机环境信息，对客户毫无用处。
#    两者一起混进 v1.16 包（共 17 个文件），客户拿到会莫名其妙。
# 🔴 `venv/` 必须在这里（2026-09-23 补）：成品语音模式（`voiceMode=direct`）要跑本地反听，
#    `direct_voice.asr_python_candidates()` 的**第一候选就是 `<技能目录>/venv`**
#    （沿用 `norcy-digital-human` 的惯例）。真在里面建过识别环境的话是 **3.5 GB** ——
#    漏排就是把一个 3.5 GB 的包发给客户。（本技能默认装到 `~/.workbuddy/.../envs/h3-asr`，
#    不在技能目录里；这条是防"用户/agent 手动在技能目录建过 venv"的情况。）
EXCLUDE_DIR_PREFIXES = ("bin/", "venv/", ".venv/", "__pycache__/", "%TEMP%/", "_diag/",
                        "dist/", ".git/", "node_modules/")
# 文件名 / 通配符级排除
# 🔴 `.apikey` 必须在这里：那是NORCY自己的真 Key，绝不能进分发包（见上面 docstring）
# 🔴 `.storage.json` 也必须在这里（2026-09-22 新增）：那是 `set_storage.py --local`
#    写在技能目录里的「客户数据存放目录」配置，属于**本机/本客户特有**的东西。
#    打进分发包会把上一个客户的 D 盘路径带给下一个客户 —— 对方一开跑就写错地方。
#    （默认写的是 `~/.workbuddy/norcy-h3-storage.json`，本来就不在技能目录里。）
EXCLUDE_PATTERNS = ("*.pyc", "*.pyo", "*.log", "*.tmp", "*.zip", "*.bak", "*.bak*",
                    ".apikey", "*.apikey", ".storage.json")

#: 32 位十六进制 = API Key 的形状（扫包用；四个一组更好认）
KEY_SHAPE_RE = re.compile(r"\b[0-9a-f]{32}\b", re.I)
TEXT_EXT = (".md", ".py", ".json", ".bat", ".txt", ".yaml", ".yml", ".cfg", ".ini", ".csv")
# 客户数据：默认整棵排除，只留 README
CLIENTS_KEEP = ("clients/README.md",)

#: `.packignore` 的路径（技能根目录下）
PACKIGNORE = SKILL_DIR / ".packignore"


def load_packignore():
    """读技能根目录的 `.packignore`（本机私有清单）。

    🔴 2026-10-14 补：**以前根本没读它** —— 而 `.packignore` 的文件头明写着
    「打包脚本会自动读本文件，并在报告里单独列出「排除了什么、为什么」」。
    结果是**文档写了、代码没做**：里面那条 `config.json`（2026-10-08 加的，
    🔴 里面是NORCY自己的真 apiKey）**一路被打进包**，`scan_key_leaks()` 于是每次都命中、
    `package.py` 每次都退 2 拒绝出包 —— `tests/test_empty_state.py` 的
    「打包脚本退出 0 且自称无 Key 泄漏」因此**红了两周**。
    同批被误发的还有 `tutorial-images/`（含NORCY本人的脸与品牌）与 `使用教程_单文件版.html`。

    语 义：每行一条**相对技能根目录**的路径；`#` 开头是注释；目录以 `/` 结尾；
           支持 `*` 通配（如 `_diag/*.log`）。
    返回：**原样的条目列表**（报告里要原样列出，方便对着 .packignore 核对）。
    """
    if not PACKIGNORE.exists():
        return []
    out = []
    for raw in PACKIGNORE.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        s = s.replace("\\", "/")
        # ⚠️ 别用 `lstrip("./")`：它会**把 `.packignore` 削成 `packignore`**、
        #    把 `.apikey` 削成 `apikey`（前缀字符集语义，不是"去掉 ./ 前缀"）。
        while s.startswith("./"):
            s = s[2:]
        out.append(s)
    return out


#: 进程内缓存（`--list` 与真正打包各调一次 should_skip，不必反复读盘）
_PACKIGNORE_CACHE = None


def packignore_hit(rel):
    """rel 命中 `.packignore` 的哪一条？没命中返回 None。"""
    global _PACKIGNORE_CACHE
    if _PACKIGNORE_CACHE is None:
        _PACKIGNORE_CACHE = load_packignore()
    for e in _PACKIGNORE_CACHE:
        if e.endswith("/"):
            d = e.rstrip("/")
            if rel == d or rel.startswith(d + "/"):
                return e
        elif fnmatch.fnmatch(rel, e) or fnmatch.fnmatch(rel, e + "/*"):
            return e
    return None


def should_skip(rel: str, keep_clients: bool) -> bool:
    """rel 是相对技能根目录的 posix 路径"""
    if keep_clients:
        return False
    if rel.startswith("clients/"):
        return rel not in CLIENTS_KEEP
    for p in EXCLUDE_DIR_PREFIXES:
        if rel.startswith(p) or ("/" + p) in rel or rel.startswith(p.rstrip("/")):
            return True
    base = rel.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatch(base, pat) for pat in EXCLUDE_PATTERNS):
        return True
    # ★ 2026-10-14：`.packignore` 是**本机私有清单**，优先于上面这些硬编码规则
    return bool(packignore_hit(rel))


def scan_key_leaks(z, limit=None):
    """扫已打好的 zip：文本成员里有没有 32 位十六进制（API Key 形状）的字符串。

    返回 [(成员名, 命中的串)]。**只报不删** —— 命中了就不许发这个包（`main()` 里退 2）。
    为什么需要它：光排除 `.apikey` 不够 —— 2026-09-20 实测 `SKILL.md` 的铁律 26 里
    就**明文写着一把真 key**，那种泄露照样会随包发出去。
    """
    out = []
    for n in z.namelist():
        if not n.lower().endswith(TEXT_EXT):
            continue
        try:
            txt = z.read(n).decode("utf-8", "replace")
        except Exception:                                    # noqa: BLE001
            continue
        for hit in KEY_SHAPE_RE.findall(txt):
            out.append((n, hit))
            if limit and len(out) >= limit:
                return out
    return out


def collect(keep_clients=False):
    out = []
    for base, dirs, files in os.walk(SKILL_DIR):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            fp = Path(base) / f
            rel = fp.relative_to(SKILL_DIR).as_posix()
            if should_skip(rel, keep_clients):
                continue
            out.append((fp, rel))
    return sorted(out, key=lambda x: x[1])


def _report_packignore(items, keep_clients):
    """把 `.packignore` 排掉了什么**原样列出来** —— 这是 `.packignore` 文件头承诺过的行为
    （「脚本会自动读本文件，并在报告里单独列出「排除了什么、为什么」」）。
    2026-10-14 之前这只是一句空话，现在补上：少了它，清单里漏了哪条**没人看得见**。
    """
    entries = load_packignore()
    if not entries:
        return
    packed = {rel for _, rel in items}
    print("\n`.packignore` 共 %d 条（命中即不进包）：" % len(entries))
    for e in entries:
        hit = "已排除" if (not keep_clients and packignore_hit(e)) or e not in packed else "未命中"
        # 目录条目：用「在包里有文件落在这个前缀下吗」反推是否真的生效
        if e.endswith("/"):
            d = e.rstrip("/")
            hit = "已排除" if not any(r == d or r.startswith(d + "/") for r in packed) else "未命中"
        print("    %-34s %s" % (e, hit))


def main():
    ap = argparse.ArgumentParser(description="打包技能目录为 zip（默认排除客户数据与编译产物）")
    ap.add_argument("-o", "--out",
                    help="输出 zip 路径（默认 <技能目录>/../dist/<技能名>_v<版本>_<YYYYMMDD>.zip）")
    ap.add_argument("--keep-clients", action="store_true",
                    help="把 clients/ 下的客户数据也打进去（⚠️ 只在自己复用时用）")
    ap.add_argument("--list", action="store_true", help="只列出会打包的文件，不写 zip")
    args = ap.parse_args()

    if not SKILL_DIR.is_dir():
        print("[ERROR] 找不到技能目录：%s" % SKILL_DIR, file=sys.stderr)
        return 1

    items = collect(args.keep_clients)

    if args.list:
        print("技能目录：%s" % SKILL_DIR)
        print("将打包 %d 个文件（keep_clients=%s）：" % (len(items), args.keep_clients))
        for _, rel in items:
            print("  " + rel)
        _report_packignore(items, args.keep_clients)
        print("\n排除规则见本文件顶部 docstring。")
        return 0

    root_name = SKILL_DIR.name
    # 🔴 v1.49：默认输出到**技能目录之外**的 dist/，文件名自带版本号 + 日期。
    #   在技能目录里打包 = 下次会把这个 zip 自己再包进去（包中包，越打越大）。
    if args.out:
        out = Path(args.out)
    else:
        import datetime as _dt
        _ver = "v0.0"
        try:
            _m = re.search(r"^> \*\*版本 (v\d+\.\d+)",
                           (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8"), re.M)
            if _m:
                _ver = _m.group(1)
        except Exception:
            pass
        _d = _dt.date.today()
        out = SKILL_DIR.parent / "dist" / (
            "%s_%s_%d%02d%02d.zip" % (root_name, _ver, _d.year, _d.month, _d.day))
    out.parent.mkdir(parents=True, exist_ok=True)

    total_raw = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for fp, rel in items:
            z.write(fp, os.path.join(root_name, rel))
            total_raw += fp.stat().st_size

    # 打包后自校验：包里不能有客户数据 / 编译产物 / **任何 Key**
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        leaks = scan_key_leaks(z)
    dirty = [n for n in names
             if "__pycache__" in n or n.endswith((".pyc", ".pyo"))
             or os.path.basename(n).endswith(".apikey") or os.path.basename(n) == ".apikey"
             or (n.startswith(root_name + "/clients/")
                 and not args.keep_clients
                 and n not in [root_name + "/" + k for k in CLIENTS_KEEP])]

    print("[OK] 打包完成：%d 个文件" % len(items))
    print("     输出：%s" % out)
    print("     大小：%.1f KB（原始 %.1f KB，压缩率 %.0f%%）"
          % (out.stat().st_size / 1024.0, total_raw / 1024.0,
             100.0 - out.stat().st_size * 100.0 / max(1, total_raw)))
    _report_packignore(items, args.keep_clients)
    if dirty:
        print("[WARN] 包里有 %d 个不该出现的文件：%s" % (len(dirty), dirty[:8]))
        return 2
    if leaks:
        print("[ERROR] 包里的文本文件里发现 %d 处 API Key 形状的字符串 ——"
              "**这个包不许发出去**：" % len(leaks))
        for name, hit in leaks[:6]:
            print("        %s → %s…" % (name, hit[:8]))
        print("        处理：把真 key 从文档/脚本里改成掩码（如 0faa5550…303d），"
              "或确认它确实是 key 而不是误报。")
        return 2
    print("     校验：无客户数据、无编译产物、**无 API Key 泄漏** ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
