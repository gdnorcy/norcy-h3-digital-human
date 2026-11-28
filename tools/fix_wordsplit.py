#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fix_wordsplit.py —— 检出并剪除 TTS 输出的**词内异常静音**（2026-09-30 实锤新增）

【为什么需要它】
IndexTTS2 会在极少数位置插入 0.3~0.5s 的**死静音**，位置恰好落在**同一个词的两个字之间**，
听感是把词劈成两半（user 2026-09-30 原话：「语音朗读将清水这个词分开了」）。

HELIUS 洁颜蜜单实测（本工具诞生的那一单）：
  · 两次独立克隆（emo_alpha=1.0 / 0.3）**都在**「清」↔「水」之间插了 0.400s
  · 静音段能量 **-180 dBFS（纯数字零）**，9.318→9.635
  · 而同片第二处「清水」（11.93/12.05）gap = **0.000s** 完美连读
  → 不是模型读不了这个词，是**偶发插入**，与措辞、emo_alpha、音色样本都无关
    （放慢音色样本再克隆，问题照旧）。所以**事后剪除**才是确定性解法。

【判"词内"的三层判据（越靠前越硬）】
① **原文标点层**（需 `--script`）：ASR 相邻两字在**口播原文**里跨标点 → 正常语义停顿，放行。
   ⚠ 必须用**原文**标点，不能用 ASR 恢复的标点 —— ASR 会把逗号挪位置
   （本单 ASR 把「清水，随便」恢复成「清水随便…脸，糊弄自己」），拿它判会误放行。
② **jieba 词层**（装了 jieba 才启用）：两字同属一个 jieba 词 → 词内断裂（FIX）。
③ **长度层**：不跨标点 且 静音 ≥ `--warn-sil`（默认 0.25s）→ 判为词内断裂（FIX，标注为启发式）。

【怎么剪才安全（这四条是硬约束，别改）】
1. **只剪真静音**：剪切边界必须落在 RMS 低于「底噪+8dB」的帧内，绝不碰发音衰减区。
   本单「清」尾音到 9.310 才衰到 -40dB，9.318 起才是零 —— 边界取 9.325 才安全。
2. **保留 `--keep-ms`（默认 40ms）自然间隔**，不然听起来像吞字。40ms 正是正常人
   「清→水」这种跨音节过渡的间隔量级。
3. **一次 concat**：多个修复点按累加偏移一次切完，不做多轮重编码（避免累积劣化）。
4. **剪完复验两件事**：① 接缝区最大相邻样本跳变必须为 0（真数字静音接缝 = 零爆音）；
   ② **重跑 ASR**，确认该词 gap 已落到 <0.20s。两条都过才算修好。

【用法】
    # 只扫描出报告，不写文件（默认）
    python tools/fix_wordsplit.py --audio 克隆.wav --words asr_words.json --script-file 文案.txt
    # 执行修复
    python tools/fix_wordsplit.py --audio 克隆.wav --words asr_words.json --script-file 文案.txt \
        -o 克隆_fixed.wav
    # 只查用户点名的那一个词
    python tools/fix_wordsplit.py --audio a.wav --words w.json --focus 清水

【退出码】0 = 无词内断裂；10 = 检出词内断裂（未加 -o 时）；1 = 出错
"""
import argparse
import array
import difflib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
except Exception:                                   # noqa: BLE001
    pass

# ---------------- 常量 ----------------
SR = 24000              # 分析采样率（与 silence_fit.py 保持一致）
HOP_MS = 10             # 包络帧长
SIL_DB = 8.0            # 高于底噪多少 dB 记作「有声」
MIN_SIL = 0.20          # 静音段最短长度才纳入候选（秒）
WARN_SIL = 0.25         # 无 jieba 时：不跨标点且超此长度 → 判词内断裂（秒）
# 🔴 为什么有 jieba 时长度层要大幅收紧到 HARD_SIL（2026-09-30 踩坑实录）：
#    「真的 | 别再用清水」——「真」「别」是**两个不同的词**，之间的停顿是**语气强调**
#    （「真的」后面自然带一下），原文里也没有标点。可 ASR 边界有 ±50ms 抖动：
#    修复前测到 0.220s（放行），修完重新 ASR 变 0.270s → **越过 0.25 阈值被误判成词内断裂**。
#    结论：**词内 / 词间**只有 jieba 说了算，长度只能当极端兜底。
#    典型的词内断裂（本单「清水」）是 0.400s，词间语气停顿一般在 0.30s 以内，HARD_SIL 能分开。
HARD_SIL = 0.45         # 有 jieba 时：非词内但静音超此长度 → 仍判异常（极端兜底）
KEEP_MS = 40            # 修复后保留的自然音节间隔（毫秒）
# ---------------- 「零区」= 绝对静音，剪切边界只能落在它里面 ----------------
# 🔴 为什么不能只用「底噪 + SIL_DB」这个相对阈值（2026-09-30 踩坑实录）：
#    这单克隆音频底噪被算成 **-26.4 dB**（语音密集，第 10 百分位不是环境底噪而是轻语音），
#    于是阈值抬到 -18.4 dB，把「清」的**尾音**（9.270 处 -19 dB）也判成静音。
#    按它剪 → 接缝落在 -19 dB 的余音上 → **会有轻微咔声**。
#    实测真零区是 **9.318→9.635**（≤-89 dB，其间只有两个 -68/-80 dB 的孤立伪影峰）。
#    所以：**候选检测**用相对阈值（宽松，宁可多报），**剪切边界**用绝对零区（严格）。
ZERO_DB = -55.0         # 「零区」绝对阈值：低于它视为无可闻声音
CJK = r"\u4e00-\u9fff\u3400-\u4dbf"
WORDCH = re.compile(rf"[{CJK}A-Za-z0-9]")
PUNCT = set("，。！？；：、,.!?;:…—－-~～\"'“”‘’（）()《》〈〉【】[]【】·/\\|")

FF_CANDIDATES = [
    r"C:/Program Files/ffmpeg/bin/ffmpeg.exe",
    r"D:/Program Files/ffmpeg/bin/ffmpeg.exe",
    "ffmpeg",
]


def find_ffmpeg():
    for c in FF_CANDIDATES:
        if os.path.sep in c or "/" in c:
            if Path(c).exists():
                return c
        elif shutil.which(c):
            return shutil.which(c)
    raise SystemExit("找不到 ffmpeg，请把路径加进 FF_CANDIDATES")


def decode_pcm(path, sr=SR):
    """解码成 24k 单声道 s16 样本数组（走管道，不落临时文件）"""
    ff = find_ffmpeg()
    p = subprocess.run(
        [ff, "-v", "error", "-i", str(path), "-f", "s16le", "-acodec", "pcm_s16le",
         "-ar", str(sr), "-ac", "1", "pipe:1"],
        capture_output=True, check=True)
    a = array.array("h")
    a.frombytes(p.stdout)
    return a


def rms_env(a, sr, hop_ms=HOP_MS):
    """返回 [(t_start, dBFS)]，dBFS 已归一化到 0 满刻度（纯零帧记 -180）"""
    hop = max(1, int(sr * hop_ms / 1000))
    n = len(a) // hop
    out = []
    for i in range(n):
        seg = a[i * hop:(i + 1) * hop]
        acc = 0
        for v in seg:
            acc += v * v
        rms = math.sqrt(acc / len(seg)) / 32768.0
        out.append((i * hop_ms / 1000.0,
                    -180.0 if rms <= 0 else 20 * math.log10(rms)))
    return out


def find_silences(env, min_sil=MIN_SIL):
    """按「底噪 + SIL_DB」找静音段 → [(start, end, dur, min_db, zero_frames)]"""
    dbs = sorted(d for _, d in env)
    floor = dbs[max(0, int(len(dbs) * 0.10))] if dbs else -90.0
    thr = floor + SIL_DB
    sil, cur = [], None
    for t, d in env:
        voiced = d > thr
        if not voiced:
            cur = [t, t + HOP_MS / 1000.0] if cur is None else [cur[0], t + HOP_MS / 1000.0]
        else:
            if cur:
                sil.append(cur)
                cur = None
    if cur:
        sil.append(cur)
    out = []
    for s, e in sil:
        if e - s < min_sil:
            continue
        win = [(t, d) for t, d in env if s <= t < e]
        out.append({"start": round(s, 4), "end": round(e, 4), "dur": round(e - s, 4),
                    "floor": round(floor, 1), "thr": round(thr, 1),
                    "min_db": round(min((d for _, d in win), default=-99), 1),
                    "zero_frames": sum(1 for _, d in win if d <= -100),
                    "zero_run": find_zero_run(env, s, e)})
    return out, floor, thr


def find_zero_run(env, s, e, zero_db=ZERO_DB):
    """在 [s,e) 内找出能量 ≤ zero_db 的**最长连续区** → (zs, ze)，没有则 None。
    剪切边界只允许落在这里面，才不会碰到发音衰减尾音。"""
    best, cur = None, None
    for t, d in env:
        if not (s <= t < e):
            continue
        if d <= zero_db:
            cur = [t, t + HOP_MS / 1000.0] if cur is None else [cur[0], t + HOP_MS / 1000.0]
        else:
            if cur and (best is None or cur[1] - cur[0] > best[1] - best[0]):
                best = cur
            cur = None
    if cur and (best is None or cur[1] - cur[0] > best[1] - best[0]):
        best = cur
    return [round(best[0], 4), round(best[1], 4)] if best else None


def load_words(path):
    """兼容多种 ASR JSON 结构 → [(char, start, end)]"""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    ws = d if isinstance(d, list) else (
        d.get("words") or d.get("items") or d.get("timestamps") or d.get("units") or [])
    out = []
    for w in ws:
        t = w.get("text") or w.get("word") or w.get("char") or w.get("unit")
        if not t:
            continue
        s = float(w.get("start", w.get("st", 0.0)))
        e = float(w.get("end", w.get("et", s)))
        out.append((str(t), s, e))
    return out


def punct_breaks(script):
    """返回 set(k)：原文去标点后的第 k 个字**之后**紧跟标点（即 P[k] 与 P[k+1] 之间有停顿依据）"""
    P, breaks, pi = [], set(), 0
    for ch in script:
        if WORDCH.match(ch):
            P.append(ch)
            pi += 1
        elif ch in PUNCT or (not ch.strip()):
            if pi > 0:
                breaks.add(pi - 1)
    return "".join(P), breaks


def map_asr_to_script(asr_chars, P):
    """difflib 对齐 ASR 逐字 → 原文去标点串，返回 {asr_idx: script_idx}"""
    sm = difflib.SequenceMatcher(None, P, "".join(asr_chars), autojunk=False)
    m = {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                m[j1 + k] = i1 + k
        else:
            for j in range(j1, j2):
                m[j] = min(i1, max(0, len(P) - 1))
    return m


def jieba_words(text):
    """jieba 可用则返回词表，否则 None"""
    try:
        import jieba                                       # noqa: PLC0415
        return list(jieba.cut(text))
    except Exception:                                      # noqa: BLE001
        return None


def classify(sil_list, words, script, warn_sil=WARN_SIL, focus=None):
    """把每个静音段落到「哪两个字之间」，并判是否词内断裂"""
    asr_chars = [w[0] for w in words]
    rep = []
    P, breaks = ("", set())
    a2p = {}
    if script:
        P, breaks = punct_breaks(script)
        a2p = map_asr_to_script(asr_chars, P)
    seg_words = jieba_words(script) if script else None

    for s in sil_list:
        mid = (s["start"] + s["end"]) / 2.0
        before = after = None
        for i, (c, _st, en) in enumerate(words):
            if en <= mid:
                before = (i, c)
            if _st >= mid and after is None:
                after = (i, c)
        if before is None or after is None:
            continue                                   # 头/尾静音，不是词内断裂
        # ASR 的 gap（文字边界到文字边界）—— 注意这不等于真实静音长度
        gap = words[after[0]][1] - words[before[0]][2]
        left, right = before[1], after[1]

        # ① 原文标点层
        if script and before[0] in a2p and after[0] in a2p:
            k1, k2 = a2p[before[0]], a2p[after[0]]
            if k2 == k1 + 1 and k1 in breaks:
                verdict = "OK_PUNCT"
                reason = f"原文「{P[k1]}」后是标点 → 正常语义停顿"
                rep.append(dict(s, left=left, right=right, left_i=before[0],
                                right_i=after[0], gap=round(gap, 3), verdict=verdict,
                                reason=reason))
                continue
        # ② jieba 词层：存在一个 jieba 词同时含这两个字 → 词内
        verdict, reason = None, None
        if seg_words:
            for wd in seg_words:
                if len(wd) >= 2 and left in wd and right in wd:
                    verdict = "FIX_WORD"
                    reason = (f"jieba 把「{left}{right}」判在同一个词「{wd}」内"
                              f" → 词内断裂")
                    break
        # ③ 长度层 —— 有 jieba 时只做极端兜底，没 jieba 才当主判据
        if verdict is None:
            bar = HARD_SIL if seg_words else warn_sil
            tag = "（jieba 未判为词内，但静音过长，仍按异常处理）" if seg_words else "（启发式）"
            if s["dur"] >= bar:
                verdict = "FIX_LEN"
                reason = (f"不跨原文档点 且 真实静音 {s['dur']:.3f}s ≥ {bar}s"
                          f" → 判为词内断裂{tag}")
            elif seg_words and s["dur"] >= warn_sil:
                verdict = "WARN_GAP"
                reason = (f"jieba 判为**词间**停顿（不是词内），真实静音 {s['dur']:.3f}s 偏长"
                          f" → 建议亲听，工具**不自动剪**")
            else:
                verdict = "OK_SHORT"
                reason = f"真实静音仅 {s['dur']:.3f}s < {bar}s → 正常音节间隔"
        rep.append(dict(s, left=left, right=right, left_i=before[0], right_i=after[0],
                        gap=round(gap, 3), verdict=verdict, reason=reason))
    # 给每条补上下文（左右各 2 字），便于 --focus 按词筛选与人工核对
    for r in rep:
        i, j = r["left_i"], r["right_i"]
        r["context"] = "".join(w[0] for w in words[max(0, i - 2):j + 3])
    if focus:
        f = focus.strip()
        rep = [r for r in rep if f in r["context"]]
    return rep


def plan_cuts(reps, keep_ms=KEEP_MS, zero_db=ZERO_DB):
    """把要修的静音段换算成剪切区间。

    优先用**零区**：剪 [zs, ze-keep]，即左边界贴零区起点（保留「前字」的全部衰减尾音）、
    右边界留 keep 作自然间隔 —— 这样接缝两侧都是 ≤zero_db 的样本，**零爆音**。
    找不到足够长的零区才退回相对阈值内缩，并打 ⚠️ 要求人工亲听。
    """
    keep = keep_ms / 1000.0
    plan = []
    for r in reps:
        if not r["verdict"].startswith("FIX"):
            continue
        s, e = r["start"], r["end"]
        zr = r.get("zero_run")
        if zr and (zr[1] - zr[0]) >= keep + 0.05:
            zs, ze = zr
            head, tail = zs, ze - keep
            note = f"零区（≤{zero_db:.0f}dB）内剪，右留 {keep_ms:.0f}ms"
        else:
            head, tail = s + keep / 2.0, e - keep / 2.0
            note = f"⚠️ 零区不足（{zr}），按相对阈值内缩 —— 剪后必须亲听"
        if tail - head < 0.02:
            continue
        plan.append({"left": r["left"], "right": r["right"],
                     "cut_from": round(head, 4), "cut_to": round(tail, 4),
                     "removed": round(tail - head, 4), "raw_sil": r["dur"],
                     "zero_run": zr, "note": note})
    return plan


def apply_cuts(src, plan, dst, sr=SR):
    """一次性 concat 掉所有剪切区间"""
    ff = find_ffmpeg()
    segs, cur = [], 0.0
    for p in sorted(plan, key=lambda x: x["cut_from"]):
        segs.append((cur, p["cut_from"]))
        cur = p["cut_to"]
    segs.append((cur, None))
    parts, filters = [], []
    for i, (a, b) in enumerate(segs):
        rng = f"atrim={a}" + (f":{b}" if b is not None else "")
        filters.append(f"[0:a]{rng},asetpts=PTS-STARTPTS[p{i}]")
        parts.append(f"[p{i}]")
    fc = ";".join(filters) + ";" + "".join(parts) + f"concat=n={len(parts)}:v=0:a=1[o]"
    subprocess.run([ff, "-y", "-v", "error", "-i", str(src), "-filter_complex", fc,
                    "-map", "[o]", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(dst)], check=True)


def check_seam(path, cuts, sr=44100):
    """复验①：接缝区最大相邻样本跳变必须为 0"""
    a = decode_pcm(path, sr)
    worst = 0
    for i, c in enumerate(cuts):
        pos = int((c["cut_from"] - sum(x["removed"] for x in cuts[:i])) * sr)
        seg = a[max(0, pos - 96):pos + 96]
        j = [abs(seg[k + 1] - seg[k]) for k in range(len(seg) - 1)] or [0]
        worst = max(worst, max(j))
    return worst


VERDICT_ICON = {"FIX_WORD": "❌", "FIX_LEN": "❌", "WARN_GAP": "⚠️",
                "OK_PUNCT": "✅", "OK_SHORT": "✅"}


def fmt(r):
    icon = VERDICT_ICON[r["verdict"]]
    zr = r.get("zero_run")
    zs = f"  零区 {zr[0]:.3f}→{zr[1]:.3f}（{zr[1]-zr[0]:.3f}s）" if zr else "  零区 无"
    ctx = r.get("context") or ""
    return (f"  {icon} {r['start']:7.3f}→{r['end']:7.3f}  候选静音 {r['dur']:.3f}s"
            f"  ASR gap {r['gap']:.3f}s  「{r['left']}」↔「{r['right']}」   …{ctx}…\n"
            f"       {r['reason']}\n"
            f"       {zs}")


def main():
    ap = argparse.ArgumentParser(description="检出/剪除 TTS 词内异常静音")
    ap.add_argument("--audio", required=True)
    ap.add_argument("--words", required=True, help="ASR 逐字时间戳 JSON")
    ap.add_argument("--script-file", default=None, help="口播原文（用它的标点判句读）")
    ap.add_argument("--script", default=None, help="或直接给原文串")
    ap.add_argument("-o", "--out", default=None, help="修复后输出 wav；不给则只扫描")
    ap.add_argument("--keep-ms", type=float, default=KEEP_MS)
    ap.add_argument("--warn-sil", type=float, default=WARN_SIL)
    ap.add_argument("--min-sil", type=float, default=MIN_SIL)
    ap.add_argument("--focus", default=None, help="只看含该词的位置（用户点名时用）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    script = args.script
    if not script and args.script_file:
        script = Path(args.script_file).read_text(encoding="utf-8").strip()

    a = decode_pcm(args.audio, SR)
    env = rms_env(a, SR)
    sil, floor, thr = find_silences(env, args.min_sil)
    words = load_words(args.words)
    reps = classify(sil, words, script, args.warn_sil, args.focus)

    fixes = plan_cuts(reps)
    if args.json:
        print(json.dumps({"noise_floor": floor, "threshold": thr, "samples": len(a),
                          "duration": round(len(a) / SR, 3), "silences": reps,
                          "plan": fixes}, ensure_ascii=False, indent=1))
    else:
        print(f"音频 {args.audio}")
        print(f"  时长 {len(a)/SR:.3f}s ｜ 底噪 {floor:.1f} dB ｜ 有声阈值 {thr:.1f} dB")
        print(f"  ASR 逐字 {len(words)} 个 ｜ 静音段候选（≥{args.min_sil}s）{len(sil)} 个")
        if script:
            print(f"  原文 {len(script)} 字符（用其标点判句读）")
        print()
        cands = [r for r in reps if r["verdict"].startswith("FIX")]
        warns = [r for r in reps if r["verdict"] == "WARN_GAP"]
        oks = [r for r in reps if r["verdict"] in ("OK_PUNCT", "OK_SHORT")]
        if cands:
            print(f"❌ 检出 {len(cands)} 处**词内断裂**（工具会自动剪）：")
            for r in cands:
                print(fmt(r))
            print()
        if warns:
            print(f"⚠️ {len(warns)} 处**词间**停顿偏长（工具不剪，要不要处理由你定）：")
            for r in warns:
                print(fmt(r))
            print()
        if oks:
            print(f"✅ 放行 {len(oks)} 处正常停顿：")
            for r in oks:
                print(fmt(r))
            print()
        if not cands:
            print("✅ 无词内断裂 —— 这条音频可以直接进切段流程。"
                  + ("（上面 ⚠️ 的几处是词间停顿，不剪不影响连读。）" if warns else ""))
        else:
            print(f"剪切方案（每处保留 {args.keep_ms:.0f}ms 自然间隔）：")
            tot = 0
            for p in fixes:
                print(f"  「{p['left']}」↔「{p['right']}」  剪 {p['cut_from']:.3f}→{p['cut_to']:.3f}"
                      f"  （{p['removed']:.3f}s / 原静音 {p['raw_sil']:.3f}s）  {p['note']}")
                tot += p["removed"]
            print(f"  合计剪除 {tot:.3f}s")
            print()

    if args.out and fixes:
        apply_cuts(args.audio, fixes, args.out)
        worst = check_seam(args.out, fixes)
        na = decode_pcm(args.out, SR)
        print(f"✅ 已写出 {args.out}")
        print(f"   新时长 {len(na)/SR:.3f}s（原 {len(a)/SR:.3f}s）")
        print(f"   复验① 接缝最大样本跳变 = {worst}"
              f"{'  ✅ 零爆音' if worst == 0 else '  ⚠️ 需检查'}")
        print("   复验② 请重跑 ASR 确认该词 gap 已 <0.20s：")
        print(f"     python tools/asr_transcribe.py --audio {args.out} --out /tmp/w.json")
        print(f"     python tools/fix_wordsplit.py --audio {args.out} --words /tmp/w.json"
              + (f" --script-file {args.script_file}" if args.script_file else ""))
        return 0

    return 10 if fixes else 0


if __name__ == "__main__":
    sys.exit(main())
