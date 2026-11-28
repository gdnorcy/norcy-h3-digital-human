#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plan_cuts.py — 把整条克隆语音按**语义**切成每段 ≤DUR_MAX（默认 20s）的片段

用户 2026-09-17 定的切割规则：
    每段长度接近且不大于 DUR_MAX（默认 20s），不能切断语句；尽量一句话一个完整语义。

做法（三步，缺一不可）
---------------------
① **切句 → 最小单元**：优先在句末标点（。！？；…）断；某句预估 >MAX_SYLLABLES 才退到逗号；
   再超就按字数硬切并**明确告警**（硬切 = 可能切在话中间，必须亲听）。
② **吸附真实停顿**：按累积音节估算每个单元边界的时刻，再到音频里找**真实静音点**
   吸附过去（复用 split_audio 的 silence_runs / snap_cuts）。
   估算点只用于"消歧"——**音频里的停顿才是事实**。
③ **DP 装箱**：把单元分组成 K 段（K = ceil(总时长/15)），在「段长尽量接近平均值」
   的目标下做动态规划，约束每段 ≤max_seg。这样得到的是**接近等长**的段，
   而不是贪心装箱那种"前几段满、最后一段一点点"。

🔴 为什么不按字数估算就完事
--------------------------
TTS 的句间停顿长度不固定（句末长、逗号短），纯按字数比例切会落到停顿之外 ——
轻则每段头尾带杂音，重则把半个字切掉。所以**必须**回头看音频里的真实停顿。

用法
----
    # 预览切割方案（不写任何文件）—— 这一步要给用户过目
    python tools/plan_cuts.py --audio 克隆.wav --text-file 口播.txt

    # 确认后真切 + 回写 episode.json
    python tools/plan_cuts.py --audio 克隆.wav --episode episode.json --write

    # 只看分段，不出文件（给看板/agent 拿 JSON）
    python tools/plan_cuts.py --audio 克隆.wav --text-file 口播.txt --json

退出码：0 正常 / 1 出错 / 3 有段超上限或存在硬切（需人工确认）
"""
import argparse
import bisect
import difflib
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import (SENT_END, CLAUSE_END, DUR_MAX, syllables, audio_duration,  # noqa: E402
                       safe_unlink, save_json)
import split_audio as SA                                          # noqa: E402

SEG_MIN = 1.0        # 低于这个时长的段建议并回上一段


def is_cjk_text(text):
    """文案是否以**中文**为主（判据：汉字占"实义字符"的比例 ≥ 0.2）。

    与 `refine_lines_by_asr()` 里"跳过英文精修"用的是**同一个口径**（2026-09-26 定），
    这里提出来给拼接处共用，避免两处判据各自漂移。
    没有任何实义字符时按中文处理（保守：不插空格）。
    """
    keep = [ch for ch in str(text) if re.match(r"[\u4e00-\u9fffA-Za-z0-9]", ch)]
    if not keep:
        return True
    cjk = sum(1 for ch in keep if re.match(r"[\u4e00-\u9fff]", ch))
    return cjk / len(keep) >= 0.2


def join_units(texts):
    """把若干语义单元拼回一整段文案（`episode.json` 的 `segments[].line`）。

    🔴 2026-09-29 修（英文口播实锤）：旧版是 `"".join(...)` —— 中文对，
       **英文会把两句粘成一坨**。实测（马来太阳能 第01期・英文口播）拼出
       `…getting higher every month?What if you could…`（问号后**没有空格**），
       而这串会被**原样**写进 `<d>[English] …</d>` 交给模型逐字朗读
       （自检第 9 条要求 `<d>` 与 `line` 逐字一致，所以错字面会一路带进 prompt）。
    口径：文案以中文为主 → 依旧**零分隔**（中文行为逐字节不变）；
          以非中文为主 → 单元之间补**一个空格**（英文相邻两句本来就有空格）。
    """
    parts = [str(t or "").strip() for t in texts]
    parts = [p for p in parts if p]
    if not parts:
        return ""
    sep = "" if is_cjk_text("".join(parts)) else " "
    return sep.join(parts)


def split_sentences(text):
    """按句末标点切句（保留标点）。"""
    out, buf = [], ""
    for ch in str(text or ""):
        buf += ch
        if ch in SENT_END or ch == "\n":
            if buf.strip():
                out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def split_clauses(s):
    """按从句标点继续切（仅在单句超上限时用）。"""
    out, buf = [], ""
    for ch in str(s or ""):
        buf += ch
        if ch in CLAUSE_END:
            if buf.strip():
                out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def hard_split(s, parts):
    """按字数均分成 parts 段（最后手段，一定会告警）。

    ⚠️ 2026-09-24 改进：**优先切在空白边界**。
    旧版纯按字符切，英文文案会被切在**单词中间**（本机实测切出
    `... and going glob` | `al. 中文一句也在这里。`），既难看、又让 `<d>` 更难与音频对齐。
    没有空白的纯中文**走原来的按字符切**（行为逐字节一致，不动既有中文期）。
    按词切完还会兜一道：某段明显超长（> 1.6×目标长度）就对该段回退按字符切 ——
    防止"词太长导致单元本身就超上限、DP 无解"。
    """
    s = str(s or "")
    n = max(1, int(parts))
    step = max(1, math.ceil(len(s) / n))
    if not re.search(r"\s", s.strip()):
        return [s[i:i + step] for i in range(0, len(s), step)]

    out, cur = [], ""
    for tok in re.findall(r"\S+\s*", s):
        if cur and len(cur) + len(tok) > step and len(out) < n - 1:
            out.append(cur.strip())
            cur = tok
        else:
            cur += tok
    if cur.strip():
        out.append(cur.strip())

    fixed = []
    for seg in out:
        if len(seg) > step * 1.6:                       # 兜底：别让某段明显超长
            fixed.extend(seg[i:i + step] for i in range(0, len(seg), step))
        elif seg.strip():
            fixed.append(seg.strip())
    return fixed or [s.strip()]


def make_units(text, total, notes):
    """文案 + 音频总长 → 最小单元列表（每单元不超上限）"""
    units = []
    for sent in split_sentences(text):
        syl_s = syllables(sent)
        if not syl_s:
            # 🔴 一个字都不该丢（2026-09-24）：旧版这里直接 continue —— 而当时
            #    `syllables()` 对英文字母串算 0，于是**纯英文行整行消失**，
            #    切割方案少了这句、line 与音频再不对应，机械自检却看不出来（静默错配）。
            #    `syllables()` 已补英文口径；这里再加一道兜底：只要还有实义字符就按 1 计入。
            if not re.search(r"[A-Za-z0-9\u4e00-\u9fa5]", sent):
                continue                          # 纯符号/空白 → 真的没内容
            notes.append(f"⚠ 「{sent[:18]}…」音节算出来是 0 → 已按 1 计入，**不丢这一行**；"
                         f"请亲听确认它的切割点")
            syl_s = 1
        # 该句在音频里大致占多久（按音节占比；仅用于判断"要不要再切"）
        est = total * syl_s / max(1, syllables(text))
        if est <= DUR_MAX + 0.4:
            units.append({"text": sent, "syl": syl_s})
            continue
        # 超限 → 退到逗号
        cl = split_clauses(sent)
        if len(cl) > 1:
            notes.append(f"⚠ 单句 {syl_s} 音节（约 {est:.1f}s）超 {DUR_MAX:g}s → 已退到逗号处切："
                         f"「{sent[:18]}…」")
        for c in cl:
            syl_c = syllables(c)
            est_c = total * syl_c / max(1, syllables(text))
            if est_c <= DUR_MAX + 0.4:
                units.append({"text": c, "syl": syl_c})
                continue
            k = math.ceil(est_c / DUR_MAX)
            notes.append(f"❌ 「{c[:18]}…」逗号切完仍约 {est_c:.1f}s > {DUR_MAX:g}s → **按字数硬切 {k} 段**，"
                         f"可能切在话中间，务必亲听确认（更好的做法：把这句拆成两句文案重做）")
            for h in hard_split(c, k):
                units.append({"text": h, "syl": syllables(h) or 1, "hard": True})
    return units


def pack_units(bounds, units, max_seg=DUR_MAX):
    """DP 装箱：把 n 个单元分成 K 段，段长尽量接近平均值，且每段 ≤ max_seg。

    bounds: 单元边界时刻，长度 n+1（bounds[0]=0, bounds[n]=total）
    返回 (分组列表 [(i0,i1), ...], 说明)；无解返回 (None, 原因)
    """
    n = len(units)
    total = bounds[-1]
    if n == 0:
        return None, "没有可用的文案单元"
    if total <= max_seg:
        return [(0, n)], f"整条 ≤{max_seg:g}s，不分段"

    K = max(1, min(n, math.ceil(total / max_seg)))
    avg = total / K
    INF = float("inf")
    dp = [[INF] * (n + 1) for _ in range(K + 1)]
    par = [[-1] * (n + 1) for _ in range(K + 1)]
    dp[0][0] = 0.0
    for k in range(1, K + 1):
        for i in range(1, n + 1):
            for j in range(k - 1, i):
                if dp[k - 1][j] == INF:
                    continue
                seg = bounds[i] - bounds[j]
                if seg > max_seg + 1e-6:
                    continue
                c = (seg - avg) ** 2
                if dp[k - 1][j] + c < dp[k][i] - 1e-12:
                    dp[k][i] = dp[k - 1][j] + c
                    par[k][i] = j
    if dp[K][n] == INF:
        # 段数不够（多半有单个单元就超限）→ 允许增加段数再试
        for K2 in range(K + 1, n + 1):
            dp2 = [[INF] * (n + 1) for _ in range(K2 + 1)]
            par2 = [[-1] * (n + 1) for _ in range(K2 + 1)]
            dp2[0][0] = 0.0
            a2 = total / K2
            for k in range(1, K2 + 1):
                for i in range(1, n + 1):
                    for j in range(k - 1, i):
                        if dp2[k - 1][j] == INF:
                            continue
                        seg = bounds[i] - bounds[j]
                        if seg > max_seg + 1e-6:
                            continue
                        c = (seg - a2) ** 2
                        if dp2[k - 1][j] + c < dp2[k][i] - 1e-12:
                            dp2[k][i] = dp2[k - 1][j] + c
                            par2[k][i] = j
            if dp2[K2][n] != INF:
                K, dp, par = K2, dp2, par2
                break
        else:
            return None, f"有单元本身就超过 {max_seg:g}s，无法装箱 —— 请把长句拆成两句文案后重做"

    groups, i, k = [], n, K
    while k > 0:
        j = par[k][i]
        groups.append((j, i))
        i, k = j, k - 1
    groups.reverse()
    return groups, f"{n} 个语义单元 → {K} 段（目标段长 {avg:.1f}s）"


def plan(audio, text, max_seg=DUR_MAX, verbose=True, asr=None):
    """主计算：返回 dict（segments / notes / total）

    asr: 可选。ASR 字级时间戳 —— 传路径(str/Path)或已解析的 list。
        给了就用它精修每段 line，使文案与音频严格对应（见 refine_lines_by_asr 的说明）。
    """
    notes = []
    ana, is_tmp = SA.to_analysis_wav(audio)
    pcm, fr, total = SA.load_pcm(ana)
    if total <= 0:
        raise SystemExit("❌ 音频时长读出来是 0，文件可能损坏")
    if is_tmp:
        safe_unlink(ana)                     # 清理失败不许把切割判成失败（铁律 27 同源）

    units = make_units(text, total, notes)
    if not units:
        raise SystemExit("❌ 文案里没有可用内容（音节数为 0）")

    total_syl = sum(u["syl"] for u in units)
    # ① 按累积音节估算每个单元边界的时刻
    est, acc = [], 0
    for u in units[:-1]:
        acc += u["syl"]
        est.append(acc / total_syl * total)

    # ② 吸附到音频里的真实停顿
    rms = SA.rms_curve(pcm, fr)
    runs = SA.silence_runs(rms, fr)
    cuts, snap_notes = SA.snap_cuts(est, runs, total) if est else ([], [])
    if verbose:
        notes.append(f"🔍 音频 {total:.2f}s · 检出静音段 {len(runs)} 处 · "
                     f"吸附到真实停顿 {sum(1 for n in snap_notes if '✅' in n)}/{len(snap_notes)} 个边界")
    for n in snap_notes:
        if "✅" not in n:
            notes.append("   " + n)

    bounds = [0.0] + sorted(cuts) + [total]
    # 边界数必须 = 单元数+1；不等说明长度对不上，回退到纯估算
    if len(bounds) != len(units) + 1:
        notes.append(f"⚠ 边界数 {len(bounds) - 1} 与单元数 {len(units)} 对不上 → 回退纯估算切分")
        bounds = [0.0] + est + [total]

    groups, how = pack_units(bounds, units, max_seg)
    if not groups:
        raise SystemExit(f"❌ 无法装箱：{how}")
    notes.append("📦 " + how)

    segs = []
    for i, (a, b) in enumerate(groups, 1):
        t0, t1 = bounds[a], bounds[b]
        # 🔴 末段的 end 保留 6 位小数，其余仍 3 位（2026-09-29 修）。
        #    源音频真实总长常带 6 位小数（本次 21.223039s），`round(end, 3)` 会让末段
        #    少 0.000039s ≈ 0.86 个采样 → 「两段回接 = 源 PCM sha256 逐字节一致」
        #    这条**验收判据会假失败**（实锤：935936 vs 935934 字节）。
        #    ⚠ 只动末段；3 位小数对**显示**足够，但真切是按 `int(end*fr)` 取帧的。
        txt = join_units(u["text"] for u in units[a:b])   # 🔴 英文补空格，见 join_units()
        segs.append({
            "id": f"s{i}", "start": round(t0, 3),
            "end": round(t1, 6) if b == len(units) else round(t1, 3),
            "durationSec": round(t1 - t0, 3), "line": txt,
            "syllables": sum(u["syl"] for u in units[a:b]),
            "hard": any(u.get("hard") for u in units[a:b]),
        })

    # ④ 可选：用 ASR 字级时间戳精修每段 line（防"切点搬家了、文字没搬"）
    if asr:
        words = asr if isinstance(asr, list) else load_asr_words(asr)
        if words:
            refine_lines_by_asr({"segments": segs}, text, words, notes)

    bad = False
    for s in segs:
        if s["durationSec"] > max_seg + 0.05:
            s["flag"] = f"❌ 超 {max_seg:g}s"
            bad = True
        elif s["durationSec"] < SEG_MIN:
            s["flag"] = "⚠ 偏短"
        else:
            s["flag"] = "✅"
    return {"total": round(total, 3), "segments": segs, "notes": notes,
            "hardCut": any(s["hard"] for s in segs), "oversize": bad}


def render(r):
    lines = []
    lines.append(f"🎬 整条音频 {r['total']:.2f}s → 建议切 {len(r['segments'])} 段")
    for n in r["notes"]:
        lines.append("   " + n)
    lines.append("")
    lines.append("📋 切割方案（每段 = 一次 H3 提交）：")
    for s in r["segments"]:
        sp = s["syllables"] / s["durationSec"] if s["durationSec"] else 0
        lines.append(f"   {s['id']}  {s['start']:6.2f}s → {s['end']:6.2f}s  "
                     f"时长 {s['durationSec']:5.2f}s  语速 {sp:4.2f}  {s['flag']}")
        lines.append(f"        文本：{s['line']}")
    return "\n".join(lines)


# ==================== ASR 精修（可选，但强烈建议） ====================
# 为什么需要它（2026-09-17 实锤事故）：
#   ② 的"吸附真实停顿"只在「估算点附近确实就是该单元的停顿」时成立。可 TTS 的
#   局部语速并不均匀 —— 实测首跑前 11s 念了 58 个音节，而按音节占比只估到 52.8，
#   于是 snap 把第 5 个边界从 9.59s 挪到 11.26s，**跨过了 3 个单元**，
#   结果每段 line 都比音频落后一句（s1 字幕写到"比如我今天要做一条内容。"，
#   而音频 11.26s 处已经念到"我就问它"）。
#   纯比例算法**无法自纠**（它用的就是同一个比例假设），只有 ASR 的字级时间戳
#   能给出真实的「字 ↔ 时刻」对应。所以这里提供可选精修：有 ASR 就用它定 line，
#   没有就保持原行为（不报错、不降级、零依赖）。
#
# line 必须在**确认切割之前**修好 —— 因为 agent 是照着 line 写 `<d>[Chinese] …</d>` 的，
# 而自检要求 `<d>` 与本镜 line 逐字一致。line 错了，prompt 就跟着错。

def load_asr_words(path):
    """读 ASR 字级时间戳（`transcribe_paraformer.py` 的 --out 产物）。

    结构：[{"word": "长", "start": 0.19, "end": 0.41}, ...]
    读不出/格式不对返回 None（调用方据此回退，不抛错）。
    """
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                                           # noqa: BLE001
        return None
    if isinstance(d, dict):
        d = d.get("words") or d.get("units") or d.get("timestamps") or []
    if not isinstance(d, list) or not d:
        return None
    out = []
    for w in d:
        if not isinstance(w, dict):
            continue
        s = str(w.get("word") or w.get("text") or "")
        try:
            t0, t1 = float(w.get("start")), float(w.get("end"))
        except (TypeError, ValueError):
            continue
        if s:
            out.append({"word": s, "start": t0, "end": t1})
    return out or None


def char_time_map(text, words):
    """把 ASR 的「字 → 时刻」对齐到**原文**（原文可能含标点、ASR 有错字）。

    用 difflib 做序列比对，只取匹配块，返回 {原文索引: (start, end)}。
    ASR 的英文词是 1 个 unit 但占多字符 → unit 内按字符数均匀分摊时间。
    """
    a_chars, a_times = [], []
    for w in words:
        s = str(w.get("word") or "")
        n = len(s)
        if not n:
            continue
        t0, t1 = float(w["start"]), float(w["end"])
        span = t1 - t0
        for i, ch in enumerate(s):
            a_chars.append(ch)
            a_times.append((t0 + span * i / n, t0 + span * (i + 1) / n))

    keep = [i for i, ch in enumerate(str(text))
            if re.match(r"[\u4e00-\u9fffA-Za-z0-9]", ch)]
    o_chars = [text[i] for i in keep]
    if not a_chars or not o_chars:
        return {}

    sm = difflib.SequenceMatcher(None, o_chars, a_chars, autojunk=False)
    tmap = {}
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            oi = keep[blk.a + k]
            tmap[oi] = a_times[blk.b + k]

    # ★ 插值补齐「没对上的实义字符」。
    #   为什么必须补：ASR 会把「它」识别成「他」这类同音字，difflib 对不上就留下缺口。
    #   缺口处的字在时间表里没记录 → 按时间切文字时两边都取不到 → 段边界莫名少字
    #   （实测首跑 s1 结尾少一个「它」）。用前后最近已对齐字符的时间线性插值即可，
    #   缺口通常只有 1~2 个字，误差远小于一个字的时长。
    keylist = sorted(tmap)
    if keylist:
        for oi in keep:
            if oi in tmap:
                continue
            p = bisect.bisect_left(keylist, oi)
            lo = keylist[p - 1] if p > 0 else None
            hi = keylist[p] if p < len(keylist) else None
            if lo is not None and hi is not None:
                t_lo = tmap[lo][1]
                t_hi = tmap[hi][0]
                span = max(0.0, t_hi - t_lo)
                frac = (oi - lo) / float(hi - lo) if hi > lo else 0.5
                t = t_lo + span * frac
                w = max(0.02, span / max(1, hi - lo))
                tmap[oi] = (t, t + w)
            elif lo is not None:
                t = tmap[lo][1] + 0.08
                tmap[oi] = (t, t + 0.08)
            elif hi is not None:
                t = max(0.0, tmap[hi][0] - 0.08)
                tmap[oi] = (t, t + 0.08)
    return tmap


def text_slice(text, tmap, t0, t1):
    """取原文里时刻落在 [t0, t1) 的片段（连续子串，保留原标点）。"""
    marks = sorted(tmap.items())                 # [(原文索引, (s, e)), ...]
    if not marks:
        return ""
    a = None
    for i, (_, (s, _e)) in enumerate(marks):
        if s >= t0 - 1e-6:
            a = i
            break
    if a is None:
        return ""
    b = a
    for i in range(a, len(marks)):
        if marks[i][1][0] < t1 - 1e-6:
            b = i + 1
        else:
            break
    if b <= a:
        return ""
    return text[marks[a][0]: marks[b - 1][0] + 1]


def refine_lines_by_asr(r, text, words, notes=None):
    """用 ASR 时间戳**重写每段的 line**，使文案与音频严格对应。

    只改 line（和按新 line 重算的 syllables），**不动 start/end/durationSec** ——
    时间边界是音频里的真实停顿，由 ② 定，改不得。

    实现要点：先把每个**时间边界**映射成原文索引（单调、首尾相接），再按索引
    取**连续子串**。不能用「各段独立按时间取字」——ASR 会把「它」识别成「他」这类
    同音字，对齐缺口处的字会两边都取不到，段边界就莫名少一两个字。
    按索引切则天然连续，全文一字不落。

    覆盖率过低（对齐不上）时保持原样并给出告警。
    """
    # 🔴 2026-09-26 新增前置守卫：**非中文（英文）文案直接跳过精修**。
    #    Paraformer 是**中文**模型，对英文只能给出"按拼音近似"的字符序列，字↔时刻映射
    #    是错的 → 精修会把 line **切在单词中间**。实锤（C1 第01期・英文口播 81.6s）：
    #    精修后 7/7 段的 line 全被切坏 —— `just sixty three.`（上一句的尾巴）、
    #    `ly respected, and he had already…`（deeply 被劈开）、
    #    `e, life doesn't really care…`（are, life 被劈开）。
    #    **切点本身没问题**（来自静音吸附，15/15 吸附成功），坏的只是 line，
    #    所以跳过精修、保留 `make_units` 按句切分的原文即可。
    #    判据：文案里汉字占比 < 0.2 → 视为非中文文案（口径见 is_cjk_text()）。
    if not is_cjk_text(text):
        if notes is not None:
            notes.append("⚠ 文案以非中文为主 → **跳过 ASR 字级精修**（中文识别模型对英文的"
                         "字↔时刻映射不可用，精修会把句子切在单词中间）；"
                         "line 保持按句切分的原文，切点仍来自静音吸附")
        return r

    tmap = char_time_map(text, words)
    if not tmap:
        if notes is not None:
            notes.append("⚠ ASR 对齐失败（未能匹配到原文任何字符），line 保持估算值")
        return r

    segs = r.get("segments") or []
    if not segs:
        return r

    marks = sorted(tmap.items())                 # [(原文索引, (start, end)), ...]
    bounds = [segs[0]["start"]] + [s["end"] for s in segs]

    idxs, prev = [], 0
    for t in bounds:
        j = prev
        while j < len(marks) and marks[j][1][0] < t - 1e-6:
            j += 1
        idxs.append(max(j, prev))
        prev = idxs[-1]

    changed = 0
    for k, s in enumerate(segs):
        a, b = idxs[k], idxs[k + 1]
        if b <= a:
            continue
        seg_text = text[marks[a][0]: marks[b - 1][0] + 1].strip()
        if seg_text and seg_text != s.get("line"):
            s["line"] = seg_text
            s["syllables"] = syllables(seg_text)
            s["lineSrc"] = "asr"
            changed += 1

    keep_n = len([i for i, ch in enumerate(str(text))
                  if re.match(r"[\u4e00-\u9fffA-Za-z0-9]", ch)])
    cover = len(tmap) / max(1, keep_n)
    if notes is not None:
        notes.append(f"🎯 ASR 精修：原文覆盖 {cover * 100:.1f}% · "
                     f"修正 {changed}/{len(segs)} 段文案"
                     + ("（覆盖率偏低，请亲听复核）" if cover < 0.6 else ""))
    return r


def write_segments(audio, r, out_dir):
    """真切：生成 seg1.wav / seg2.wav ...，并量取**实际**时长回填

    🔴 解码走 `SA.to_cut_wav()` 而**不是** `to_analysis_wav()`（2026-09-29 修）：
       后者写死 `-ar 16000`，会让**所有非 wav 源**（clone 模式的 `clone.flac` 就是）
       切出来的段被静默降到 16 kHz —— 22.05k 的 TTS 产出直接丢掉 8–11 kHz，
       而旧文档还宣称"切片无损"。见 `split_audio.to_cut_wav()` 的注释。
    """
    ana, is_tmp = SA.to_cut_wav(audio)
    pcm, fr, _ = SA.load_pcm(ana)
    if is_tmp:
        safe_unlink(ana)                     # 清理失败不许把切割判成失败（铁律 27 同源）
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for s in r["segments"]:
        dst = out / f"{s['id']}.wav"
        SA.write_slice(pcm, fr, s["start"], s["end"], dst)
        real = audio_duration(dst)
        s["file"] = str(dst.as_posix())
        s["durationSec"] = round(real, 3)          # 🔴 以实际文件时长为准
        s["bytes"] = dst.stat().st_size
    return r


def to_episode(r, ep, audio):
    """把切割结果写进 episode.json 结构：shots + audio.segClips

    ★ 同时**透传** agent 写在段上的提示词（`promptEn` / `prompt`）与 `note`。
    为什么必须透传：agent 是在 stage=cuts（只有 cuts.plan.segments、还没有 shots）
    时就把 prompt 写好的，如果这里只挑 line/durationSec 等字段，prompt 会被静默丢掉，
    shots 里就变成空的 → 提交时回落模板。这个坑踩过一次，别删这两行。
    若用户在确认前改了段文案，透传进来的旧 prompt 会被 self_check 第 9 条
    （`<d>[Chinese]` 必须与本镜 line 逐字一致）拦下，不会静默错配。
    """
    ep = dict(ep or {})
    ep["shots"] = [{
        "id": s["id"], "label": f"镜{s['id'][1:]}", "line": s["line"],
        "durationSec": s["durationSec"], "syllables": s["syllables"],
        "audioFile": s.get("file"),
        **{k: s[k] for k in ("promptEn", "prompt", "note") if s.get(k)},
    } for s in r["segments"]]
    a = ep.get("audio") if isinstance(ep.get("audio"), dict) else {}
    a["mode"] = "full_track"
    a["file"] = str(Path(audio).as_posix())
    a["duration"] = r["total"]
    a["segClips"] = [{"segment": s["id"], "file": s.get("file"),
                      "start": s["start"], "end": s["end"],
                      "duration": s["durationSec"]} for s in r["segments"]]
    ep["audio"] = a
    ep["audioMode"] = "full_track"
    return ep


def main():
    ap = argparse.ArgumentParser(description=f"克隆语音 → 语义切割（每段 ≤{DUR_MAX:g}s、不切断语句）")
    ap.add_argument("--audio", required=True, help="整条克隆音频")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="口播文案")
    g.add_argument("--text-file", help="口播文案文件（UTF-8）")
    g.add_argument("--episode", help="episode.json（文案从里面取，用于回写时也能直接给）")
    ap.add_argument("--out-dir", default=None, help="切片输出目录（默认与音频同级的 audio/）")
    ap.add_argument("--write", action="store_true", help="真切 + 回写 episode.json")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（给看板/agent 用）")
    a = ap.parse_args()

    ep = None
    if a.episode:
        p = Path(a.episode)
        if p.exists():
            ep = json.loads(p.read_text(encoding="utf-8"))
    if a.text or a.text_file:
        text = a.text if a.text else Path(a.text_file).read_text(encoding="utf-8")
    elif ep:
        # 🔴 2026-10-16 修：建期后 shots 还是空的（首次切段时必然如此）——
        #    旧版只从 shots[].line 拼文案 → text 为空 → 报「文案里没有可用内容（音节数为 0）」，
        #    实际 ep["script"] 里明明有整篇文案。这里补 script 兜底。
        text = ("\n".join(sh.get("line") or "" for sh in (ep.get("shots") or []))
                or (ep.get("script") or ""))
    else:
        raise SystemExit("❌ 需要 --text / --text-file / --episode 之一来提供文案")

    r = plan(a.audio, text, verbose=not a.json)

    if re.search(r"\d", text):
        r["notes"].append("ℹ 文案含阿拉伯数字 —— H3 的 <d>[Chinese] 块里请写成**中文读音**"
                          "（98万 → 九十八万），否则 TTS 会歧义读错")

    out_dir = a.out_dir or (str(Path(a.audio).parent / "audio"))

    if not a.write:
        if a.json:
            print(json.dumps(r, ensure_ascii=False, indent=2))
        else:
            print(render(r))
            print()
            print(f"ℹ 以上仅为预览，**未写任何文件**。确认无误后加 --write：")
            print(f"   python tools/plan_cuts.py --audio {a.audio} "
                  + (f"--episode {a.episode}" if a.episode else f"--text-file <文案.txt>")
                  + " --write")
        return 3 if (r["hardCut"] or r["oversize"]) else 0

    r = write_segments(a.audio, r, out_dir)
    if not a.json:
        print(render(r))
    print()
    for s in r["segments"]:
        print(f"   ✍ {s['file']}  ({s['durationSec']:.2f}s / {s['bytes'] / 1024:.0f} KB)")

    if a.episode:
        ep2 = to_episode(r, ep, a.audio)
        Path(a.episode).write_text(json.dumps(ep2, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print(f"✅ 已回写 {a.episode}（shots × {len(r['segments'])} + audio.segClips）")
    else:
        save_json(Path(out_dir) / "cuts.json", r)
        print(f"✅ 切割方案 → {Path(out_dir) / 'cuts.json'}")

    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    return 3 if (r["hardCut"] or r["oversize"]) else 0


if __name__ == "__main__":
    sys.exit(main())
