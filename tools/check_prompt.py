#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""check_prompt.py —— **只验一份手写提示词**，不用先跑完整条 episode。

【为什么需要它（2026-09-28 新增）】
本版流程规定提示词由 agent 现写（`shot.promptEn`）。但在此之前，想验证一份手写稿
**必须先把 episode.json / cuts / shots 都摆好**，再跑 `build_prompt.py` 才轮到
`self_check()` —— 代价高到没人会为"改一句话"去做，于是大家靠肉眼读稿。
而肉眼读不出三件最要命的事：
  · `NO ZOOM / NO PAN` 这类否定式罗列（编码器读不懂"不"，等于递运镜菜单）
  · `must remain` 等自造约束块
  · "<Picture 1> 参考范围"漏列 pose / hand positions / prop（漏了 = 允许模型自由发挥）

本脚本把 `build_prompt.self_check()` **原样搬过来**（不另写一套判据，避免两套标准漂移），
配上临时占位素材，让依赖文件的检查（#10 槽位 / #10.5 duration 一致性 / #12 素材存在）
也能真的跑到。

【用法】
    # 最简：只要一份 prompt 文件
    python tools/check_prompt.py my_prompt.txt

    # 带上本镜台词 → 才会真的做 <d> 逐字比对（强烈建议）
    python tools/check_prompt.py my_prompt.txt --line "每天早晨的清新感……"

    # 台词写在文件里（台词含换行/长文本时用）
    python tools/check_prompt.py my_prompt.txt --line-file line.txt

    # 真实素材（不给我就自动造占位素材，素材层结论标 N/A）
    python tools/check_prompt.py my_prompt.txt --host-image host.png --audio seg1.wav

    # 量"静止类"表述密度（§2.0 的堆叠体检）
    python tools/check_prompt.py my_prompt.txt --stats

【退出码】0 = 无 FAIL；1 = 有 FAIL（可直接用在 CI / 看板前置闸）
"""
import argparse
import io
import shutil
import struct
import sys
import tempfile
import wave
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_prompt as B                     # noqa: E402
from h3_common import SPEED_TARGET, syllables  # noqa: E402

try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
except Exception:
    pass


# ---------------- 占位素材（只为让文件类检查跑起来） ----------------
def make_placeholder_png(path):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                     + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff"))
                     + chunk(b"IEND", b""))


def make_placeholder_wav(path, seconds, rate=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(round(seconds * rate)))


# ---------------- 静止类密度体检（§2.0 同口径） ----------------
STATIC_GROUPS = [
    ("静止同义词", [r"\blocked off\b", r"\bfixed tripod\b", r"\bfixed position\b",
                r"\bcompletely steady\b", r"\bStatic Shot\b", r"\bremain(?:s)? still\b",
                r"\bstays locked\b", r"\bremains identical\b", r"\bremains constant\b",
                # ★ 2026-10-05 中文稿（否则改中文后这一栏全读 0，等于悄悄丢掉防漂移保护）
                r"静态镜头", r"静态机位", r"机位锁", r"镜头锁", r"机位固定", r"镜头固定",
                r"固定镜头", r"固定机位", r"全程静止", r"保持不动"]),
    ("首末帧锚", [r"first frame to the last frame", r"从头到尾保持一致", r"从头到尾保持不变",
              r"首末帧"]),
    ("主动要求手势", [r"hand gestures?", r"presents with", r"做出手势", r"手势"]),
    ("几何锚点", [r"same scale and position", r"same margin", r"same spacing",
              r"大小与位置", r"头顶留白", r"左右两侧边缘的间距"]),
    ("锁主体", [r"exactly the pose shown", r"torso, shoulders, hips",
             r"never changes the framing", r"保持<Picture 1>中的姿势", r"不会改变构图",
             # ★ 2026-10-10：极简式模板用**正面陈述**锁主体（「身体不移动」），
             #   旧正则只认否定式（「不会改变构图」）→ 会把极简式误判成"没锁"。
             r"身体不移动", r"身体保持不动"]),
]
# §2.0 诊断的基线（新范式模板实测值，见 references/prompt-paradigm.md §2.0）
BASELINE = {"静止同义词": 7, "首末帧锚": 2, "主动要求手势": 0,
            "几何锚点": 3, "锁主体": 4}
# ★ 中文模板实测基线（2026-10-05 新增；**2026-10-10 按极简式模板更新**）。
#   英文与中文的**句式完全不同**，用同一套数字比对会全栏假告警，所以按语种分别取基线 ——
#   口径与英文一致：基线 = 模板值。
#   🔴 2026-10-10：中文默认模板换成**极简式**（`promptStyle` 缺省 = "lean"），它用
#   「身体不移动」这类**正面陈述**锁主体，锚点天然更少 → 基线从 4/1/0/3/2 降到 3/1/0/0/1。
#   用旧堆叠式（`promptStyle="classic"`）写出来的稿会显示「▲ 偏高」，属**预期**，
#   不代表出错 —— classic 本来就是"多堆几层"的写法（实测 4/2/0/3/2）。
#   🔴 2026-10-13（v1.32）：静止声明收敛成**一句**「摄影机全程保持固定镜头。」
#   （`CN_LEAN_STATIC`），且 summary 不再写「固定机位」→ 模板实测值从 3/1/0/0/1 降到 **1/1/0/0/1**。
#   ⚠️ 拿旧堆叠稿（classic / 2026-10-13 之前的 lean 稿）来跑会显示「▲ 偏高」——
#       **那是预期，而且正是我们要的**：它就是"多处同义反复"的样本，应该被点出来。
#   🔴 2026-10-14（v1.33）：影调首句的风格词改成「**固定镜头**真人口播风格」（`CN_LEAN_STYLE`，
#   用户手改稿定稿），而「摄影机全程保持固定镜头。」仍在 → 静止同义词实测 **2**。
#   基线随之 1 → 2。**这是用户已知并接受的偏差**（与 v1.32「只写一处」有张力，见 SKILL v1.33 ⑦），
#   不是"又堆回去了" —— 别再顺手把基线改回 1，那样每份稿都会假告警。
BASELINE_CN = {"静止同义词": 2, "首末帧锚": 1, "主动要求手势": 0,
               "几何锚点": 0, "锁主体": 1}


def _is_cn(prompt):
    """是不是中文稿（与 build_prompt.is_cn_prompt 同口径，这里不引它以免循环依赖）"""
    import build_prompt as _B
    return _B.is_cn_prompt(prompt)


def print_stats(prompt):
    import re
    cn = _is_cn(prompt)
    base = BASELINE_CN if cn else BASELINE
    print("-" * 74)
    print("静止类密度体检（与 references/prompt-paradigm.md §2.0 同口径）")
    print("  语种：%s" % ("中文稿（比对中文基线）" if cn else "英文稿（比对英文基线）"))
    print("-" * 74)
    print("   %-14s %5s   %s" % ("类别", "本稿", "新范式基线"))
    for name, pats in STATIC_GROUPS:
        c = sum(len(re.findall(x, prompt, re.I)) for x in pats)
        b = base.get(name)
        flag = ""
        if b is not None:
            flag = "✓" if c <= b else "▲ 偏高（是不是又堆回去了？）"
        print("   %-14s %5d   %-10s %s" % (name, c, b if b is not None else "-", flag))
    if not cn:
        print("\n   ⚠️ 注意 `stays locked` 是 `stays locked off` 的子串，会被重复计数 —— "
              "静止同义词 7 里有 1 处是这种重复，**实际 6 个锚**。")
    else:
        print("\n   ⚠️ 中文基线 = 中文模板实测值。**偏高才是要看的** —— "
              "同义反复不累加约束力，只会稀释人物/表演的有效条件（v1.21 实锤）。")


def main():
    ap = argparse.ArgumentParser(
        description="手写 H3 提示词单独过闸（复用 build_prompt.self_check）")
    ap.add_argument("prompt_file", help="提示词文本文件（UTF-8）")
    ap.add_argument("--line", help="本镜台词（给了才做 <d> 逐字比对）")
    ap.add_argument("--line-file", help="从文件读台词")
    ap.add_argument("--host-image", help="形象照（不给则用占位图）")
    ap.add_argument("--audio", help="本段音轨（不给则按字数估时长造静音占位）")
    ap.add_argument("--aspect", default="9:16 (Portrait Widescreen)",
                    help="画幅（仅用于拼 summary，本脚本不改你写好的 prompt）")
    ap.add_argument("--duration", type=float,
                    help="本段时长秒（默认按音节数 / SPEED_TARGET 估算）")
    ap.add_argument("--allow-motion", action="store_true",
                    help="本期是运动镜头（用户明确要求走动/运镜）：机位静止从 FAIL 降为 WARN")
    ap.add_argument("--stats", action="store_true", help="打印静止类密度体检")
    a = ap.parse_args()

    pfile = Path(a.prompt_file)
    if not pfile.exists():
        print("找不到提示词文件：%s" % pfile)
        return 2
    prompt = pfile.read_text(encoding="utf-8").strip()

    line = a.line
    if a.line_file:
        line = Path(a.line_file).read_text(encoding="utf-8").strip()
    line_given = bool(line and line.strip())
    if not line_given:
        m = B.D_TAG_RE.search(prompt)
        line = (m.group(1).strip() if m else "")
        print("⚠ 没给 --line，台词临时取自 <d> 块 → **第 9 条逐字比对等于没验**。")
        print("  要真验逐字一致，请把 episode 里那一镜的 line 用 --line 传进来。\n")

    sy = syllables(line) if line else 0
    dur = a.duration or (round(sy / SPEED_TARGET, 2) if sy else 5.0)

    # 素材：没给就造占位（放系统临时目录，用完即删，不在技能目录留垃圾）
    tmp = Path(tempfile.mkdtemp(prefix="check_prompt_"))
    host, audio, placeholders = a.host_image, a.audio, []
    if not host:
        host = str(tmp / "placeholder_host.png")
        make_placeholder_png(Path(host))
        placeholders.append("形象照")
    if not audio:
        audio = str(tmp / "placeholder_audio.wav")
        make_placeholder_wav(Path(audio), dur)
        placeholders.append("音轨")

    shot = {"id": 1, "line": line, "syllables": sy, "durationSec": dur, "promptEn": prompt}
    ep = { "allowMotion": bool(getattr(a, "allow_motion", False)), "aspectRatio": a.aspect, "audioMode": "full_track", "allowTemplatePrompt": False}
    nodes = [
        {"nodeId": "36", "fieldName": "image", "fieldValue": str(host).replace("\\", "/")},
        {"nodeId": "34", "fieldName": "audio", "fieldValue": str(audio).replace("\\", "/")},
    ]
    items = [{"shot": shot, "prompt": prompt, "nodes": nodes, "quotesStripped": 0}]

    print("=" * 74)
    print("提示词：%s" % pfile.name)
    print("   %d 字符 / %d 词 ｜ 台词 %d 音节 ｜ 时长 %.2fs（%s）"
          % (len(prompt), len(prompt.split()), sy, dur,
             "指定" if a.duration else "按语速估算"))
    if placeholders:
        print("   ⚠️ %s 用的是**占位素材** → #10 / #10.5 / #12 只验流程不断言真实素材"
              % "、".join(placeholders))
    print("=" * 74)

    res = B.self_check(ep, items, "full_track")
    for lv, msg in res:
        print("[%-4s] %s" % (lv, msg))

    if a.stats:
        print()
        print_stats(prompt)

    fails = [m for lv, m in res if lv == "FAIL"]
    print()
    shutil.rmtree(tmp, ignore_errors=True)
    if fails:
        print("❌ FAIL %d 条 —— 提交前必须先修掉（上面每条都写了原因）" % len(fails))
        return 1
    print("✅ 无 FAIL —— 可以提交")
    return 0


if __name__ == "__main__":
    sys.exit(main())
