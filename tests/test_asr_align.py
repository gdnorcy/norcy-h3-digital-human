#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_asr_align.py — ASR 字级对齐（切割文案精修）回归测试

盯什么：
  ① char_time_map 能用 ASR 时间戳给**原文**定位（含英文词的多字符单位）
  ② 未对齐字符（ASR 把「它」听成「他」这类同音字）会被**插值补齐**，不留缺口
  ③ refine_lines_by_asr 改写后的各段 line **首尾相接、逐字覆盖全文**（不丢字、不重复）
  ④ 时间边界（start/end/durationSec）**不被改写** —— 那是音频真实停顿，动不得
  ⑤ 没有 ASR 时行为与原来完全一致（零依赖、不报错）

为什么值得单独一套：2026-09-17 首跑实锤，切点被静音吸附挪了 +2.7~+3.9s，
文字分配却没跟着挪，导致**每段字幕落后音频一句**（s1 字幕写到"比如我今天要做一条内容"，
音频却已念到"我就问它"）。纯比例算法无法自纠，只有 ASR 能给真实「字 ↔ 时刻」对应。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import plan_cuts as PC                                          # noqa: E402

OK = FAIL = 0


def check(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print(f"  [ok]   {name}" + (f" | {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" | {extra}" if extra else ""))


def main():
    print("① char_time_map：用 ASR 时间戳给原文定位")
    text = "我今天说AI很好。"
    # ASR 把「AI」当成一个 unit（占 2 字符），并漏掉「很」字
    words = [
        {"word": "我", "start": 0.0, "end": 0.3},
        {"word": "今", "start": 0.3, "end": 0.5},
        {"word": "天", "start": 0.5, "end": 0.8},
        {"word": "说", "start": 0.8, "end": 1.0},
        {"word": "AI", "start": 1.0, "end": 1.4},
        {"word": "好", "start": 1.4, "end": 1.7},
    ]
    tmap = PC.char_time_map(text, words)
    check("返回非空", bool(tmap), f"{len(tmap)} 个字符有时间")
    # 「AI」占 2 字符 → 两个字符各自分到时间
    ai_idx = [i for i, ch in enumerate(text) if ch == "A"]
    if ai_idx:
        check("英文词 A 有时间", ai_idx[0] in tmap)
    # 「很」没被 ASR 识别 → 靠插值补上，不能缺
    hen = [i for i, ch in enumerate(text) if ch == "很"]
    if hen:
        check("漏识别的「很」被插值补齐", hen[0] in tmap,
              f"{tmap.get(hen[0])}")
        lo = tmap[[i for i, ch in enumerate(text) if ch == "说"][0]]
        hi = tmap[[i for i, ch in enumerate(text) if ch == "好"][0]]
        check("插值落在前后邻居之间", lo[0] <= tmap[hen[0]][0] <= hi[1] + 1e-6)
    check("标点不占时间（不参与对齐）",
          all(text[i] not in "。" for i in tmap))

    print()
    print("② refine_lines_by_asr：改写后必须连续覆盖全文")
    r = {
        "total": 10.0,
        "segments": [
            {"id": "s1", "start": 0.0, "end": 5.0, "durationSec": 5.0,
             "line": "占位一。", "syllables": 3},
            {"id": "s2", "start": 5.0, "end": 10.0, "durationSec": 5.0,
             "line": "占位二。", "syllables": 3},
        ],
    }
    long_text = "今天天气很好。我们出去走走吧。顺便买点水果。回来做饭吃。"
    # 每字 0.4s 均匀铺设，让两个边界正好落在句子之间
    chars = [c for c in long_text if c not in "。"]
    words = []
    t = 0.0
    for c in chars:
        words.append({"word": c, "start": round(t, 3), "end": round(t + 0.39, 3)})
        t += 0.4
    before_bounds = [(s["start"], s["end"], s["durationSec"]) for s in r["segments"]]
    PC.refine_lines_by_asr(r, long_text, words)

    got = "".join(s["line"] for s in r["segments"])
    src = "".join(chars)
    check("无 ASR 缺字 → 全文逐字覆盖",
          src == "".join(c for c in got if c not in "。"),
          f"原文 {len(src)} vs 拼回 {len(''.join(c for c in got if c not in '。'))}")
    check("两段都带 lineSrc=asr",
          all(s.get("lineSrc") == "asr" for s in r["segments"]))
    after_bounds = [(s["start"], s["end"], s["durationSec"]) for s in r["segments"]]
    check("时间边界**未被改写**", before_bounds == after_bounds, str(after_bounds))
    check("syllables 按新文案重算",
          all(s["syllables"] > 0 for s in r["segments"]),
          str([s["syllables"] for s in r["segments"]]))

    print()
    print("③ 同音字缺口（实测事故：ASR 把「它」听成「他」）")
    r2 = {
        "total": 4.0,
        "segments": [
            {"id": "s1", "start": 0.0, "end": 2.0, "durationSec": 2.0,
             "line": "x", "syllables": 1},
            {"id": "s2", "start": 2.0, "end": 4.0, "durationSec": 4.0 - 2.0,
             "line": "y", "syllables": 1},
        ],
    }
    t2 = "我就问它它说好"                       # 原文用「它」，ASR 会听成「他」
    w2 = [
        {"word": "我", "start": 0.0, "end": 0.4},
        {"word": "就", "start": 0.4, "end": 0.8},
        {"word": "问", "start": 0.8, "end": 1.2},
        {"word": "他", "start": 1.2, "end": 1.6},   # ← 实为「它」
        {"word": "他", "start": 1.6, "end": 2.0},   # ← 实为「它」
        {"word": "说", "start": 2.0, "end": 2.4},
        {"word": "好", "start": 2.4, "end": 2.8},
    ]
    PC.refine_lines_by_asr(r2, t2, w2)
    joined = "".join(s["line"] for s in r2["segments"])
    check("同音字缺口被补齐，全文不丢字",
          "".join(c for c in joined if c.strip() and c not in "。") == t2,
          repr(joined))

    print()
    print("④ 无 ASR / 坏数据：行为与原来一致，不抛错")
    r3 = {
        "total": 3.0,
        "segments": [{"id": "s1", "start": 0.0, "end": 3.0, "durationSec": 3.0,
                      "line": "原样保留", "syllables": 4}],
    }
    notes = []
    PC.refine_lines_by_asr(r3, "原样保留", [], notes)
    check("空 ASR → line 不动", r3["segments"][0]["line"] == "原样保留")
    check("空 ASR → 有条告警", any("ASR" in n for n in notes), str(notes[:1]))

    notes2 = []
    words_ok = [{"word": "原", "start": 0.0, "end": 1.0},
                {"word": "样", "start": 1.0, "end": 2.0},
                {"word": "保", "start": 2.0, "end": 3.0},
                {"word": "留", "start": 3.0, "end": 4.0}]
    r4 = {
        "total": 3.0,
        "segments": [{"id": "s1", "start": 0.0, "end": 3.0, "durationSec": 3.0,
                      "line": "原样保留", "syllables": 4}],
    }
    PC.refine_lines_by_asr(r4, "原样保留", words_ok, notes2)
    check("正常 ASR → 有精修统计", any("🎯" in n for n in notes2), str(notes2[-1:]))
    check("load_asr_words 容错：不存在的文件返回 None",
          PC.load_asr_words("__no_such_file__.json") is None)

    print()
    print("=" * 66)
    if FAIL:
        print(f"HAS FAILURE — 失败 {FAIL} 项 / 通过 {OK} 项")
        return 1
    print(f"RESULT: ALL OK — {OK} 项全过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
