#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plan_shots.py — 中文口播文案 → H3 固定机位口播分镜规划

🔴🔴 **【已废弃 · 通用版 v1.0 起不再使用】🔴🔴**

    本版的主链路是**先出语音、再按真实音频切割**（`tools/plan_cuts.py`）——
    因为"文案字数"估不准真实语速，估出来的段落边界会和音频对不上，
    进而导致 `node85.duration` 与音频不匹配（尾音被剪）。

    保留本文件仅作**历史参考**：它的三条核心规则（少切镜 / 不切断语句 / 15s 硬上限）
    仍然是有效的设计原则，但**产物 `storyboard.json` 的镜头结构与当前版本不兼容**。
    现在分段请看：`references/segmentation-rules.md` + `tools/plan_cuts.py`。

    ⚠️ 不要把它接回 `new_episode.py`。

---

三段核心规则（用户 2026-09-16 定）
----------------------------------
① **尽量少切镜**：能一条装下就一条。时长按文案反算 —— 10s / 14s 都正常，
   不为了「凑满 15s」拉长镜头（念完晒空档 → H3 会在空档里自加口型和加戏）。
② **绝不切断文案**：只在**句末标点**处断句（。！？；…）；
   一整句装不下 15s 时，才退到**从句标点**（，、）处切，并明确告警；
   连从句标点都没有才硬切并告警。
③ **15s 是 MiniMax-H3 单次生成的硬上限**（模型限制，与 instanceType 无关）——
   超过必须拆成多个提交单元。

用法
----
    # 直接给文案
    python tools/plan_shots.py --client 启元科技 --episode 第01期 --text "每天接进两百个咨询。"

    # 从文件读（长文案推荐）
    python tools/plan_shots.py --client 启元科技 --episode 第01期 --text-file 口播.txt

    # 写进指定客户/期目录
    python tools/plan_shots.py --client 启元科技 --episode 第01期 --text-file 口播.txt \\
        --host-desc "30岁男性，短发，藏青西装，白色衬衫，戴黑框眼镜" --scene 办公室

    # 只算不写盘（预览）
    python tools/plan_shots.py --text-file 口播.txt --dry-run

    # 内置用例自测
    python tools/plan_shots.py --self-test

退出码：0 正常 / 1 出错（文案为空等）
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import (  # noqa: E402
    CLAUSE_END, DEFAULT_INSTANCE, DUR_MAX, INSTANCE_TYPES, MAX_SYLLABLES, SENT_END,
    SPEED_TARGET, WORKFLOW_ID, client_dir, dur_of, episode_dir, now_str, raw_dur,
    resolve_aspect, save_json, speed_flag, speed_of, syllables,
)


# ==================== 断句 ====================
def split_sentences(text: str):
    """切成最小语义单元（一整句）。标点跟在前句尾部，绝不丢字。"""
    units = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        buf = ""
        for ch in line:
            buf += ch
            if ch in SENT_END:
                units.append(buf.strip())
                buf = ""
        if buf.strip():
            units.append(buf.strip())
    return units


def split_clauses(sentence: str):
    """把一整句拆成从句（保留标点）。用于「单句就超 15s」的兜底。"""
    parts, buf = [], ""
    for ch in sentence:
        buf += ch
        if ch in CLAUSE_END:
            parts.append(buf.strip())
            buf = ""
    if buf.strip():
        parts.append(buf.strip())
    return parts


# ==================== 规划 ====================
def pack_units(units, on_warn=None):
    """贪心装箱：尽量把句子塞进同一条，直到再加一句会超上限。

    返回 [[unit, ...], ...]，每个内层列表 = 一条镜头（= 一个提交单元）。
    """
    groups, cur, cur_syl = [], [], 0

    def flush():
        nonlocal cur, cur_syl
        if cur:
            groups.append(cur)
            cur, cur_syl = [], 0

    for u in units:
        s = syllables(u)
        if s > MAX_SYLLABLES:                     # 单句就超上限 → 必须在从句处拆
            flush()
            clauses = split_clauses(u)
            sub, sub_syl = "", 0
            if len(clauses) <= 1:
                if on_warn:
                    on_warn("hard", f"这一整句 {s} 音节、{raw_dur(s):.1f}s 超过 {DUR_MAX:g}s 上限，"
                                    f"且句内没有逗号可切 → 只能硬切，请人工确认切点：\n"
                                    f"      {u[:40]}{'…' if len(u) > 40 else ''}")
                # 硬切：按 72 音节强行分段
                txt = u
                while syllables(txt) > MAX_SYLLABLES:
                    k = MAX_SYLLABLES
                    acc, cut = 0, 0
                    for i, ch in enumerate(txt):
                        acc += syllables(ch)
                        if acc >= k:
                            cut = i + 1
                            break
                    if cut <= 0:
                        cut = len(txt)
                    groups.append([txt[:cut]])
                    txt = txt[cut:]
                if txt.strip():
                    groups.append([txt])
                continue
            for cl in clauses:
                cs = syllables(cl)
                if sub and sub_syl + cs > MAX_SYLLABLES:
                    groups.append([sub])
                    sub, sub_syl = "", 0
                sub += cl
                sub_syl += cs
            if sub.strip():
                groups.append([sub])
            if on_warn:
                on_warn("clause", f"这一整句 {s} 音节、{raw_dur(s):.1f}s 超过 {DUR_MAX:g}s 上限，"
                                  f"已在逗号处切成 {len(groups)} 段（文案未被截断，但请确认断点自然）")
            continue

        if cur and cur_syl + s > MAX_SYLLABLES:
            flush()
        cur.append(u)
        cur_syl += s

    flush()
    return groups


def plan(text: str, *, scene="", camera="固定机位", motion="简单手势",
         host_desc="", sheet=None):
    """文案 → 分镜规划。返回 (shots, warnings)"""
    warnings = []

    def warn(kind, msg):
        warnings.append({"kind": kind, "msg": msg})

    units = split_sentences(text)
    if not units:
        return [], [{"kind": "fatal", "msg": "文案是空的"}]

    groups = pack_units(units, on_warn=warn)

    shots = []
    for i, g in enumerate(groups, 1):
        line = "".join(g).strip()
        syl = syllables(line)
        dur = dur_of(syl)
        flag = speed_flag(syl, dur)
        if flag.startswith("⚠") or flag.startswith("❌"):
            warn("speed", f"镜{i} {syl} 音节 / {dur:.1f}s = {speed_of(syl, dur):.2f} 音节每秒 —— {flag}")
        if len(shots) and syl < 8:
            warn("short", f"镜{i} 只有 {syl} 音节，建议与相邻句合并（否则念完有明显空档）")
        shots.append({
            "id": f"s{i}",
            "no": i,
            "label": f"镜{i}",
            "line": line,
            "syllables": syl,
            "durationSec": dur,
            "speed": round(speed_of(syl, dur), 2),
            "scene": scene or "默认场景",
            "camera": camera,
            "motion": motion,
            "position": "画面中央，人物半身入画，头顶留少量空间",
        })

    tot_syl = sum(s["syllables"] for s in shots)
    tot_dur = round(sum(s["durationSec"] for s in shots), 2)
    if sheet:
        sheet["totalSyllables"] = tot_syl
        sheet["totalDuration"] = tot_dur
        sheet["targetSpeed"] = SPEED_TARGET
    return shots, warnings


# ==================== 主流程 ====================
def build_episode(args, text):
    shots, warnings = plan(text, scene=args.scene or "", host_desc=args.host_desc or "")
    if not shots:
        print("❌ 文案为空或全是标点，无法规划")
        return None, warnings

    def_name = args.episode or "第01期"
    ep = {
        "client": args.client or "",
        "episode": def_name,
        "episodeId": def_name,
        "createdAt": now_str(),
        "audioMode": args.audio_mode,
        "aspectRatio": resolve_aspect(args.aspect),
        "instanceType": args.instance,
        "workflowId": WORKFLOW_ID,
        "hostDesc": args.host_desc or "",
        "hostDescEn": args.host_desc_en or "",
        "audio": {
            "mode": args.audio_mode,
            "file": args.audio or None,
            "duration": None,
            "segClips": [],
        },
        "images": {
            "host": args.host_img or "assets/host.png",
            "scenes": ([{"name": args.scene, "file": args.scene_img,
                         "en": args.scene_en or ""}] if args.scene else []),
        },
        "shots": shots,
        "plan": {
            "totalSyllables": sum(s["syllables"] for s in shots),
            "totalDuration": round(sum(s["durationSec"] for s in shots), 2),
            "targetSpeed": SPEED_TARGET,
            "shotCount": len(shots),
        },
    }
    return ep, warnings


def print_report(ep, warnings):
    shots = ep["shots"]
    print("=" * 74)
    print(f"分镜规划 · {ep.get('episode') or '(未命名)'} · 音色参考/按语音朗读 = {ep['audioMode']}")
    print("=" * 74)
    print(f"{'镜':<4}{'时长':>7}{'音节':>6}{'语速':>7}  文案")
    print("-" * 74)
    for s in shots:
        line = s["line"]
        show = line if len(line) <= 34 else line[:33] + "…"
        print(f"{s['label']:<5}{s['durationSec']:>6.1f}s{s['syllables']:>6}{s['speed']:>7.2f}  {show}")
    print("-" * 74)
    tot = ep["plan"]
    print(f"合计 {tot['shotCount']} 镜 · {tot['totalDuration']:.1f}s · {tot['totalSyllables']} 音节"
          f" · 平均语速 {tot['totalSyllables'] / tot['totalDuration'] if tot['totalDuration'] else 0:.2f}")
    if tot["shotCount"] == 1:
        print("✅ 一条装得下 → 单镜单次提交（最省事、无拼接、无音色漂移）")
    else:
        print(f"ℹ {tot['shotCount']} 条各自独立提交，最后按顺序合并")
    print()
    if warnings:
        print("⚠ 提醒：")
        for w in warnings:
            print(f"   · {w['msg']}")
    else:
        print("✅ 无告警：语速、镜长、断句均正常")
    print()


def self_test():
    cases = [
        ("短文案单镜", "大家好，我是启元的数字人助手。", 1),
        ("两句并存", "每天接进两百个咨询，一半问题都是重复的。上线智能客服以后就轻松多了。", 1),
        ("四句四镜", "早上好。" * 4, 1),
        ("长文分镜", "第一句话讲清楚我们是谁，这是很重要的事情。第二句话说明我们在做什么，"
                     "让客户一听就明白能解决什么问题。第三句话给出一个具体的数字，"
                     "这个数字越具体越有说服力，客户会记住它。第四句话给一个明确的行动指令，"
                     "让客户知道下一步该做什么。最后一句收个尾，把前面的内容拢一下。", 2),
    ]
    fails = 0
    for name, text, want_min in cases:
        shots, warns = plan(text, scene="办公室")
        bad = [w for w in warns if w["kind"] in ("clause", "hard")]
        within = all(s["durationSec"] <= DUR_MAX for s in shots)
        intact = "".join(s["line"] for s in shots).replace(" ", "") == text.replace(" ", "").replace("\n", "")
        okk = within and intact and len(shots) >= want_min
        if not okk:
            fails += 1
        print(f"  {'[ok]  ' if okk else '[FAIL]'}{name}: {len(shots)} 镜 · "
              f"{sum(s['durationSec'] for s in shots):.1f}s · 文案完整={intact} · 未超上限={within}")
    # 关键负向测试：文案绝不能被丢掉任何字符
    text = "这是一个测试文案，用于确认工具不会吃掉任何字。第二句也要完整保留下来。"
    shots, _ = plan(text)
    joined = "".join(s["line"] for s in shots)
    if joined != text:
        fails += 1
        print(f"[FAIL] 文案完整性：{joined!r} != {text!r}")
    else:
        print("  [ok]  文案完整性（逐字无损）")
    print()
    print("RESULT:", "ALL OK" if fails == 0 else f"{fails} 项失败")
    return 0 if fails == 0 else 1


def main():
    ap = argparse.ArgumentParser(description="中文口播文案 → H3 固定机位分镜规划")
    ap.add_argument("--text", help="口播文案（短文案直接给）")
    ap.add_argument("--text-file", help="口播文案文件路径（长文案推荐）")
    ap.add_argument("--client", default="", help="客户名（决定输出目录 clients/<客户>/episodes/<期>/）")
    ap.add_argument("--episode", default="", help="期名，如 第01期-智能客服上线")
    ap.add_argument("--scene", default="", help="场景名（固定机位下全片共用同一个）")
    ap.add_argument("--scene-en", default="", help="场景英文描述（进 prompt 用；不写会导致中文渗进英文 prompt）")
    ap.add_argument("--scene-img", default="", help="场景图路径")
    ap.add_argument("--host-img", default="", help="主播形象图路径")
    ap.add_argument("--host-desc", default="", help="主播外观描述（中文，逐项写全，用于英文 subject_definitions）")
    ap.add_argument("--host-desc-en", default="", help="主播外观描述（英文，逐项无损翻译；缺省则回落中文原文）")
    ap.add_argument("--audio-mode", default="voice_clone", choices=["voice_clone", "full_track"],
                    help="音频用途：voice_clone=参考音色（默认）/ full_track=按语音朗读")
    ap.add_argument("--audio", default="", help="音频文件路径")
    ap.add_argument("--aspect", default="9:16", help="画幅（默认 9:16）")
    ap.add_argument("--instance", default=DEFAULT_INSTANCE, choices=list(INSTANCE_TYPES),
                    help="提交档位：plus（默认）/ ultra（需会员）")
    ap.add_argument("-o", "--out", default="", help="输出 episode.json 路径（默认写进客户端目录）")
    ap.add_argument("--dry-run", action="store_true", help="只算不写盘")
    ap.add_argument("--self-test", action="store_true", help="跑内置用例")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    text = args.text or ""
    if args.text_file:
        p = Path(args.text_file)
        if not p.exists():
            print(f"❌ 文案文件不存在：{p}")
            return 1
        text = p.read_text(encoding="utf-8")
    if not text.strip():
        print("❌ 请用 --text 或 --text-file 给文案（也可以 --self-test 看示例）")
        return 1

    ep, warnings = build_episode(args, text)
    if ep is None:
        return 1
    print_report(ep, warnings)

    if args.dry_run:
        print("ℹ --dry-run：未写盘")
        return 0

    if args.out:
        out = Path(args.out)
    elif args.client and args.episode:
        out = episode_dir(args.client, args.episode) / "episode.json"
    else:
        out = Path.cwd() / "episode.json"
    save_json(out, ep)
    print(f"✅ 已写入 {out}")
    if args.client and args.episode:
        print(f"   素材放这里：{client_dir(args.client) / 'assets'}")
        print(f"   下一步：python tools/build_prompt.py \"{out}\" --dry-run   （看 prompt 与自检）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
