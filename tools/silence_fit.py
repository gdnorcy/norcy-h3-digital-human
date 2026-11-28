#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""silence_fit.py —— **跨语种**切点实锤：按实测静音把"句子 ↔ 音频时间"对上，并给出推荐切点。

【为什么需要它（2026-09-29 真实事故）】
`plan_cuts.py` 的比例法把每句预估时长按 **syllables() / 全文字数** 摊到整条音频上。
`syllables()` 只数**汉字 + 阿拉伯数字**（英文另算），**假名一律不计** —— 于是日语文案
（「家里にゴキブリ…」）被算成 10 个音节/9.7s，比例严重失真。实测后果：
工具把第一刀放在 **9.570s**，而那里正落在 **9.42–9.63 的人声段内部**，会把一个音节劈成
两半（听感是短促咔声）。更隐蔽的是：那条日语语音 **13.05–13.22s 有一段全零
（-107 dBFS）数字静音**，说明它是**两段 TTS 拼接**出来的 —— 两段语速不同，
"全轨按字数比例"这个前提根本不成立。

【它怎么定切点（全是实测，没有估算）】
1. ffmpeg 解码成 24k 单声道 PCM → 10ms RMS 包络
2. 底噪 = 包络第 10 百分位；判定"有声" = 高于底噪 +8 dB
3. 相邻有声段之间 >MIN_GAP 的间隔 = 候选停顿（记时长、平均 dB、**数字零帧数**）
4. **数字零接缝检测**：停顿里含 ≥2 帧 ≤-100 dBFS = TTS 分段拼接的接缝
   （**帧级铁证，优先级高于 CV** —— CV 只看句级平均，会放行"句内分布不可能"的解）
5. 每句 mora 数（假名 1 / 汉字 2 / 长音 1 / 小写拗音 0 / 数字按读法）
6. **穷举**"哪 n-1 个停顿是句末"：先按速率硬筛 → **接缝命中最多优先** → CV 最小
   → CV 近似打平时取句末停顿更长者
7. 在句末停顿里选 N 段分组：**最小化最长段**（≤max-seg 优先）
8. 切点取停顿**正中**（两边留最大余量），并回报该点是否落在真静音里

【用法】
    python tools/silence_fit.py --audio seg.wav --script-file 文案.txt --segments 3
    python tools/silence_fit.py --audio a.wav --sentences "第一句。|第二句。" --max-seg 15
    python tools/silence_fit.py --audio a.wav --script-file t.txt --verify a.wav
【退出码】0 = 拟合成功且切点全落静音；1 = 有问题（无停顿 / 切点切到人声 / 装不进）
"""
import argparse
import array
import io
import itertools
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
except Exception:                                   # noqa: BLE001
    pass

SR = 24000          # 分析采样率
HOP_MS = 10         # 帧长
MIN_GAP = 0.10      # 算作"停顿"的最短间隔（秒）
                    # 🔴 默认 0.10 不是 0.15 —— 2026-09-29 实测：日语这条真正的句末口袋里
                    #    只有 0.12s（9.63–9.75），设 0.15 会把它排除在候选之外，
                    #    拟合就只能退而选一个"浅停顿"当句末，CV 从 0.20 恶化到 0.37，
                    #    切点随之从 9.69 漂到 13.94。
SILENCE_DB = 8.0    # 高于底噪多少 dB 记作"有声"
# ---------------- 「数字零接缝」检测（2026-09-29 第二单日语实锤新增） ----------------
# 🔴 为什么必须有这条：**CV 会被"句子级平均速率"骗过去**。第二单日语音频
#    （MiniMax TTS，33.665s）在 CV 口径下选出的最优解，把 S1 的末子句
#    「出て困っていませんか？」(11 mora) 挤进一个 0.60s 的有声块里
#    = 18 mora/s，生理上不可能 —— 但句级平均 9.7 mora/s 落在舒适区，硬筛照样放行。
#    （想用"句尾子句速率"补判据也试过：**不成立**。子句会跨块，1:1 对应是错前提。）
# ✅ 真正决定性的是**帧级证据**：TTS 分段/拼接会在接缝处写**数字零**（≤-100 dBFS）。
#    实测那条音频里：6 处深停顿含 14~15 帧数字零（长度几乎全等 0.14~0.15s），
#    12 处浅停顿**一帧都没有**（最低 -63.9 dBFS）—— 两类停顿 15 dB 断层、界限干净。
#    → 6 条接缝 = 引擎把它切成 7 段 = **这 6 处必是段界**，剩下的段界只能靠 CV 补。
ZERO_DB = -100.0    # 判"数字零"的阈值
SEAM_MIN_FRAMES = 2  # 一个停顿里至少这么多帧 ≤ ZERO_DB 才算"接缝"
RATE_LO = 3.5       # mora/s 合理下界（低于此说明这段被划得太长）
RATE_HI = 13.5      # mora/s 合理上界（高于此说明这段被划得太短 → 一定切错）
                    # 🔴 12.5 → 13.5（2026-09-29 第二单日语实锤）。原来 12.5 太紧：
                    #    同一段文案**两版录音**（旧 flac / 新 MiniMax）在"快读的列举句"
                    #    上都跑到 11.8~12.9 mora/s —— 旧版 11.8/11.9、新版 12.9/12.3。
                    #    卡在 12.5 会把**唯一正确解**（6/6 接缝全命中的那组）直接拒掉，
                    #    工具只能退而选一个"牺牲一条接缝"的次优解（切点从 21.055 漂到 22.955）。
                    #    13.5 仍能拒掉真正离谱的组合（>15 mora/s 那种把句子切碎的）。
KANA = r"[\u3040-\u309f\u30a0-\u30ff]"          # 平假名 + 片假名
SMALL = "ゃゅょぁぃぅぇぉっャュョァィゥェォッヮ"
KANJI = r"[\u4e00-\u9fa5]"


# ---------------- ① 解码 + 包络 ----------------
def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if not exe:
        sys.stderr.write("找不到 ffmpeg —— 无法解码音频（本机实测路径 "
                         "C:\\Program Files\\ffmpeg\\bin\\ffmpeg.EXE）\n")
        sys.exit(2)
    return exe


def envelope(path, rate=SR, hop_ms=HOP_MS):
    """返回 (frames_dB, 底噪dB, 总时长s)。frames 每格 hop_ms 的 RMS（dBFS）。"""
    hop = int(rate * hop_ms / 1000)
    raw = subprocess.run([ffmpeg_exe(), "-v", "error", "-i", str(path),
                          "-f", "s16le", "-ac", "1", "-ar", str(rate), "-"],
                         capture_output=True).stdout
    pcm = array.array("h")
    pcm.frombytes(raw[:len(raw) // 2 * 2])
    frames = []
    for i in range(0, len(pcm) - hop, hop):
        acc = 0
        for v in pcm[i:i + hop]:
            acc += v * v
        r = math.sqrt(acc / hop) / 32768.0
        frames.append(20 * math.log10(r) if r > 1e-9 else -120.0)
    noise = sorted(frames)[len(frames) // 10] if frames else -120.0
    return frames, noise, len(pcm) / rate


def speech_runs(frames, noise, th_off=SILENCE_DB):
    th = noise + th_off
    runs, i, n = [], 0, len(frames)
    while i < n:
        if frames[i] > th:
            j = i
            while j + 1 < n and frames[j + 1] > th:
                j += 1
            runs.append((i, j))
            i = j + 1
        else:
            i += 1
    return runs, th


def pauses(runs, frames, min_gap=MIN_GAP):
    """相邻有声段之间的间隔 → [{'start','end','mid','dur','db','zeros','seam'}]

    `seam` = 这个停顿里含 ≥SEAM_MIN_FRAMES 帧数字零（≤ZERO_DB）→ 是**引擎的分段接缝**。
    """
    out = []
    for k in range(len(runs) - 1):
        g0, g1 = runs[k][1], runs[k + 1][0]
        dur = (g1 - g0) / 100.0
        if dur >= min_gap:
            seg = frames[g0:g1] or [0]
            zeros = sum(1 for f in seg if f <= ZERO_DB)
            out.append({"start": g0 / 100.0, "end": g1 / 100.0,
                        "mid": (g0 + g1) / 200.0, "dur": round(dur, 3),
                        "db": round(statistics.mean(seg), 1),
                        "zeros": zeros, "seam": zeros >= SEAM_MIN_FRAMES})
    return out


# ---------------- ② 音节（mora）计数 ----------------
def mora(text):
    """日语 mora 近似：假名 1（小写拗音 0，长音 1）/ 汉字 2 / 数字按读法 / 拉丁词 2。

    纯中文/纯英文文本**不用这个函数**（那两种口径在 h3_common.syllables 里已有既有语义，
    不许改）。这里只服务"含假名"的文本。
    """
    s = str(text or "")
    n = 0
    n += sum(1 for c in s if (re.match(KANA, c) and c not in SMALL))
    n += 2 * len(re.findall(KANJI, s))
    n += 3 * len(re.findall(r"\d+\.\d+|%", s))      # 0.5% → れいてんごパーセント 量级
    n += 2 * len(re.findall(r"[A-Za-z]{2,}", s))
    return max(1, n)


def split_sentences(text):
    """按日/中句末标点断句（保留标点，供 <d> 用）"""
    parts = re.split(r"(?<=[。？！?!!])", re.sub(r"[ \t]+", " ", text.replace("\r", " ")))
    out = [p.strip() for p in parts if p.strip()]
    return out or [text.strip()]


# ---------------- ③ 拟合 ----------------
def fit(sentences, pauses_, total, frames, th, max_seg=15.0,
        rate_lo=RATE_LO, rate_hi=RATE_HI):
    """穷举"哪 n-1 个停顿是句末"，取「每秒 mora 数」最自洽的一组。

    评分口径（2026-09-29 两次修）：
      ① **先按速率合理性硬筛** —— 任一句落在 [rate_lo, rate_hi] 之外的组合直接丢弃。
         实测价值：不筛的时候，工具会把一个 0.15s 的逗号停顿当句末，
         于是某句被划成 1.6s/25 mora（15.5 mora/s）、相邻句 9.6s（3.3 mora/s），
         CV 反而"看起来还行"，切点却整体漂到 13.94s（错）。
      ② ⭐ **再接缝优先（2026-09-29 第二单日语新增，比 CV 更强）**：先取"句末落在
         数字零接缝上的数量"最多的那批组合。原因见文件头 ZERO_DB 段 —— CV 只看
         句级平均，会放行"句内分布不可能"的解；接缝是**帧级铁证**。
         若音频没有接缝（真人录音），这一步自动退化为无操作。
      ③ 余下组合取 CV 最小；④ CV 近似打平时，**优先句末停顿更长的那组**
         （真人朗读里句末停顿本来就比逗号停顿长，这是很强的先验）。
    """
    moras = [mora(s) for s in sentences]
    need = len(sentences) - 1
    cands = [p["mid"] for p in pauses_]
    if len(cands) < need:
        return None, ("停顿只有 %d 处，句子 %d 句需要 %d 个句末 → 无法一一对应；"
                      "可尝试调低 --min-gap 或核对文案断句" % (len(cands), len(sentences), need))
    dur_of_pause = {round(p["mid"], 3): p["dur"] for p in pauses_}
    seam_mids = {round(p["mid"], 3) for p in pauses_ if p.get("seam")}

    def speech_between(a, b):
        i0, i1 = int(a / (HOP_MS / 1000.0)), int(b / (HOP_MS / 1000.0))
        return sum(1 for f in frames[i0:i1] if f > th) * HOP_MS / 1000.0

    scored = []
    for combo in itertools.combinations(cands, need):
        bounds = [0.0] + list(combo) + [total]
        rates, ok = [], True
        for k in range(len(sentences)):
            sf = speech_between(bounds[k], bounds[k + 1])
            if sf < 0.6:
                ok = False
                break
            r = moras[k] / sf
            if not (rate_lo <= r <= rate_hi):        # ① 速率必须落在可信区间
                ok = False
                break
            rates.append(r)
        if not ok:
            continue
        m = statistics.mean(rates)
        cv = statistics.pstdev(rates) / m
        pause_sum = sum(dur_of_pause.get(round(c, 3), 0.0) for c in combo)
        scored.append({"cv": round(cv, 4), "bounds": bounds,
                       "rates": [round(r, 2) for r in rates],
                       "meanRate": round(m, 2), "pauseSum": round(pause_sum, 3),
                       "nSeam": sum(1 for c in combo if round(c, 3) in seam_mids)})
    if not scored:
        return None, ("没有任何组合能让每句速率都落在 [%.1f, %.1f] mora/s —— "
                      "文案断句或音频可能对不上" % (rate_lo, rate_hi))
    # ② 接缝命中最多的一批（没接缝时等于全部）
    top_seam = max(s["nSeam"] for s in scored)
    near = [s for s in scored if s["nSeam"] == top_seam]
    best_cv = min(s["cv"] for s in near)
    near = [s for s in near if s["cv"] <= best_cv + 0.02]   # ③ 打平 → ④ 取句末停顿更长者
    best = max(near, key=lambda s: (s["pauseSum"], -s["cv"]))
    best["nJudged"] = len(scored)
    best["nSeamTotal"] = len(seam_mids)
    return best, None


def group(bounds, n_seg, max_seg):
    """在句末里选 n_seg-1 刀，最小化最长段（且每段 ≤max_seg）"""
    inner = bounds[1:-1]
    if n_seg - 1 > len(inner):
        return None
    best = None
    for combo in itertools.combinations(inner, n_seg - 1):
        seg = [0.0] + list(combo) + [bounds[-1]]
        durs = [seg[k + 1] - seg[k] for k in range(n_seg)]
        if max(durs) > max_seg + 1e-6:
            continue
        key = (round(max(durs), 3), round(max(durs) - min(durs), 3))
        if best is None or key < best[0]:
            best = (key, list(combo), durs)
    return best


def quiet_at(frames, noise, t, ms=60):
    i = int(t / (HOP_MS / 1000.0))
    half = int(ms / HOP_MS)
    around = frames[max(0, i - half):i + half + 1] or [0]
    return min(around) <= noise + SILENCE_DB


def main():
    ap = argparse.ArgumentParser(description="跨语种切点实锤：静音检测 + 句末拟合 + 分组建议")
    ap.add_argument("--audio", required=True, help="整条音频（wav/mp3/flac/m4a 都行，走 ffmpeg）")
    ap.add_argument("--script-file", help="文案文件（UTF-8，一行一句或整段都行）")
    ap.add_argument("--sentences", help="直接给句子，用 | 分隔")
    ap.add_argument("--segments", type=int, default=3, help="要切几段（默认 3）")
    ap.add_argument("--max-seg", type=float, default=15.0, help="单段时长上限（H3 硬限 15s）")
    ap.add_argument("--min-gap", type=float, default=MIN_GAP,
                    help="算作停顿的最短间隔秒数（默认 %.2f；日语这类语音真正的句末口袋可能只有 "
                         "0.1s 出头，别调大）" % MIN_GAP)
    ap.add_argument("--rate-lo", type=float, default=RATE_LO, help="mora/s 合理下界")
    ap.add_argument("--rate-hi", type=float, default=RATE_HI, help="mora/s 合理上界")
    ap.add_argument("--no-seam", action="store_true",
                    help="关掉「数字零接缝优先」（默认开启；真人录音没有接缝，开了也无影响）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    if a.script_file:
        text = Path(a.script_file).read_text(encoding="utf-8")
    elif a.sentences:
        text = a.sentences.replace("|", "\n")
    else:
        print("要 --script-file 或 --sentences", file=sys.stderr)
        return 2
    sentences = split_sentences(text)
    frames, noise, total = envelope(a.audio)
    runs, th = speech_runs(frames, noise)
    ps = pauses(runs, frames, a.min_gap)
    if a.no_seam:                                  # 关掉接缝优先（对照 / 自适应）
        for p in ps:
            p["seam"] = False
    n_seam = sum(1 for p in ps if p["seam"])
    print("音频 = %s" % a.audio)
    print("时长 = %.3fs | 帧 = %d | 底噪 = %.1f dBFS | 有声阈值 = %.1f dBFS"
          % (total, len(frames), noise, th))
    print("句子 = %d 句，mora = %s（合计 %d）" % (len(sentences), [mora(s) for s in sentences],
                                              sum(mora(s) for s in sentences)))
    print("候选停顿 %d 处（≥%.2fs），其中**数字零接缝** %d 处："
          % (len(ps), a.min_gap, n_seam))
    for p in ps:
        print("   %s %6.2f→%6.2f  %5.2fs  平均 %7.1f dBFS%s"
              % ("🔗" if p["seam"] else "  ", p["start"], p["end"], p["dur"], p["db"],
                 ("   ← 接缝（%d 帧数字零）" % p["zeros"]) if p["seam"] else ""))
    if n_seam:
        print("   ℹ 接缝 = TTS 分段拼接的接缝（帧级铁证）。引擎把音频切成 **%d 段**；"
              "若接缝数 < 句子数-1，说明有的引擎段里含 ≥2 句（正常，靠 CV 补那一刀）。"
              % (n_seam + 1))

    best, err = fit(sentences, ps, total, frames, th, a.max_seg,
                    rate_lo=a.rate_lo, rate_hi=a.rate_hi)
    if not best:
        print("\n❌ %s" % err)
        return 1
    print("\n★ 句末拟合：CV = %.3f（越低越自洽）· 平均 %.2f mora/s · 可信组合 %d 组 · "
          "句末命中接缝 %d/%d 处"
          % (best["cv"], best["meanRate"], best["nJudged"],
             best["nSeam"], best.get("nSeamTotal", 0)))
    if best.get("nSeamTotal") and best["nSeam"] < best["nSeamTotal"]:
        miss = best["nSeamTotal"] - best["nSeam"]
        print("   ⚠ 有 %d 处接缝没被选作句末 —— 若句子数 > 接缝数+1 属正常（有的引擎段含多句）；"
              "否则请人工核对文案断句。" % miss)
    for k, s in enumerate(sentences):
        print("   S%-2d %6.2f→%6.2f  有声 %5.2fs  %3d mora  %.1f mora/s  %s"
              % (k + 1, best["bounds"][k], best["bounds"][k + 1],
                 mora(s) / best["rates"][k], mora(s), best["rates"][k], s[:34]))

    g = group(best["bounds"], a.segments, a.max_seg)
    if not g:
        print("\n❌ %d 段装不进 %.1fs（段数给少了或停顿选点不足）" % (a.segments, a.max_seg))
        return 1
    _, cuts, durs = g
    print("\n★ 建议切 %d 段（最小化最长段）：" % a.segments)
    ok_all = True
    prev = 0.0
    for i, c in enumerate(list(cuts) + [best["bounds"][-1]]):
        q = quiet_at(frames, noise, c) if i < len(cuts) else True
        ok_all = ok_all and q
        print("   s%d  %6.3f → %6.3f  %6.3fs   %s"
              % (i + 1, prev, c, c - prev,
                 ("切点 %6.3fs 落静音 ✓" % c) if i < len(cuts) else "末段到音频结尾"))
        prev = c
    print("\n%s" % ("✅ 全部切点都落在静音里，可以切" if ok_all
                    else "⚠ 有切点落在人声上 —— 请换相邻停顿或调 --segments"))

    if a.json:
        print(json.dumps({"total": total, "cv": best["cv"], "bounds": best["bounds"],
                          "cuts": cuts, "durs": durs, "nSeam": best["nSeam"],
                          "nSeamTotal": best.get("nSeamTotal", 0),
                          "pauses": ps},
                         ensure_ascii=False, indent=2))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
