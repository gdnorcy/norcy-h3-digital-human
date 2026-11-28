#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_silence_fit.py — 跨语种切点拟合自测（**自包含、零成本**：不联网、不提交任何任务、不花一个币）

为什么要这个套件（2026-09-29 换音轨那单的教训）：
  `silence_fit.py` 的两个判据很容易被后人"顺手改回去"，而改回去**不报错、只漂切点**：
    · `RATE_HI` 从 13.5 改回 12.5 → 唯一正确解被拒，切点从 21.055 漂到 22.955（差 1.9s）；
    · 去掉「数字零接缝优先」→ 退回只看 CV，而 **CV 会被句级平均速率骗过去**
      （曾选出把 18 mora/s 挤进 0.6s 的"最优解"）。
  这两件事都不会让别的套件变红，只会让成片里多一段错位的口播 → 所以必须专门盯住。

覆盖：
  ① 常量守卫：`ZERO_DB = -100.0` / `SEAM_MIN_FRAMES = 2` / `RATE_HI = 13.5` / `MIN_GAP = 0.10`
  ② `pauses()` 能区分「数字零接缝」与「普通停顿」，并算对 dur / mid / zeros
  ③ `SEAM_MIN_FRAMES` 是**边界值**：1 帧数字零不算接缝、2 帧才算（防被改小）
  ④ ⭐ `fit()` 的**接缝优先**真的压过 CV：接缝组合 CV 更差也必须选它；关掉接缝则回到 CV
  ⑤ `RATE_HI` 必须是 13.5：12.9 mora/s 的真句速在 13.5 下放行、在 12.5 下被拒（实锤依据）
  ⑥ `mora()` 数假名（这是整条链路的根 —— 不数假名就会退化成"比例法劈音节"）
  ⑦ `split_sentences()` / `group()` 正常
  ⑧ 源码守卫：`--no-seam` 开关与"接缝优先"的分支不许被删掉

用法：python tests/test_silence_fit.py   （退出码 0 = 全绿）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import silence_fit as SF                                          # noqa: E402

OK, BAD = 0, 0
SRC = (ROOT / "tools" / "silence_fit.py").read_text(encoding="utf-8")

# 用真实那单的实测值当场景参数（底噪 / 阈值 / 帧长都对齐，免得测试与生产口径漂移）
NOISE = -63.8
TH = NOISE + SF.SILENCE_DB                                        # -55.8


def chk(cond, msg):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ✅ {msg}")
    else:
        BAD += 1
        print(f"  ❌ {msg}")


def build(spec):
    """[(时长秒, 该段 dBFS)] → 10ms 一格的包络帧数组（与 HOP_MS 口径一致）"""
    frames = []
    for dur, db in spec:
        frames += [db] * int(round(dur * 1000 / SF.HOP_MS))
    return frames


def prep(frames):
    """帧数组 → (runs, th, pauses)，口径与 main() 完全一致"""
    runs, th = SF.speech_runs(frames, NOISE)
    return runs, th, SF.pauses(runs, frames, SF.MIN_GAP)


def main():
    print("=" * 64)
    print("  silence_fit.py 自测（跨语种切点拟合 · 数字零接缝判据）")
    print(f"  技能目录：{ROOT}")
    print("=" * 64)

    # ---------------- ① 常量守卫 ----------------
    print("\n① 常量守卫（这几条被改回去不会报错，只会让切点悄悄漂）")
    chk(SF.ZERO_DB == -100.0, f"ZERO_DB = {SF.ZERO_DB}（判数字零的阈值，必须 -100.0）")
    chk(SF.SEAM_MIN_FRAMES == 2, f"SEAM_MIN_FRAMES = {SF.SEAM_MIN_FRAMES}（必须 2）")
    chk(SF.RATE_HI == 13.5, f"RATE_HI = {SF.RATE_HI}（必须 13.5，不能回退到 12.5）")
    chk(SF.MIN_GAP == 0.10, f"MIN_GAP = {SF.MIN_GAP}（必须 0.10，真句末口袋只有 0.12s）")
    chk(SF.RATE_LO == 3.5, f"RATE_LO = {SF.RATE_LO}（必须 3.5）")
    chk(SF.HOP_MS == 10, f"HOP_MS = {SF.HOP_MS}（帧长，全篇索引口径都靠它）")

    # ---------------- ② pauses() 区分接缝 / 普通停顿 ----------------
    print("\n② pauses()：接缝 vs 普通停顿（实测那单就是靠 15 dB 断层分辨的）")
    # 2.00s 人声 → 0.20s 普通停顿（无数字零）→ 2.00s 人声 → 0.20s 接缝（10 帧数字零）→ 2.00s 人声
    frames = build([(2.00, -20),
                    (0.05, -75), (0.10, -62), (0.05, -75),
                    (2.00, -20),
                    (0.05, -80), (0.10, -120), (0.05, -80),
                    (2.00, -20), (0.20, -70)])
    runs, th, ps = prep(frames)
    chk(len(runs) == 3, f"识别出 3 段人声（实际 {len(runs)}）")
    chk(abs(th - TH) < 1e-9, f"有声阈值 = 底噪 + {SF.SILENCE_DB} dB = {th:.1f} dBFS")
    chk(len(ps) == 2, f"识别出 2 处候选停顿（实际 {len(ps)}）")
    p_shallow, p_seam = ps[0], ps[1]
    chk(abs(p_shallow["mid"] - 2.095) < 1e-6, f"普通停顿 mid = {p_shallow['mid']}（≈2.095）")
    chk(abs(p_seam["mid"] - 4.295) < 1e-6, f"接缝停顿 mid = {p_seam['mid']}（≈4.295）")
    chk(abs(p_shallow["dur"] - 0.21) < 1e-6 and abs(p_seam["dur"] - 0.21) < 1e-6,
        f"两处停顿时长都算对（{p_shallow['dur']}s / {p_seam['dur']}s）")
    chk(p_shallow["zeros"] == 0 and p_shallow["seam"] is False,
        f"普通停顿：0 帧数字零 → seam = False（最低 {p_shallow['db']} dBFS）")
    chk(p_seam["zeros"] == 10 and p_seam["seam"] is True,
        f"接缝停顿：10 帧数字零 → seam = True（平均 {p_seam['db']} dBFS）")
    chk(p_seam["db"] < p_shallow["db"] - 10,
        f"两类停顿 dB 断层 > 10 dB（{p_shallow['db']} vs {p_seam['db']}）—— 这是分辨力的来源")

    # ---------------- ③ SEAM_MIN_FRAMES 边界值 ----------------
    print("\n③ SEAM_MIN_FRAMES 边界：1 帧不算、2 帧才算")
    for n, want in ((0, False), (1, False), (2, True), (3, True)):
        f = build([(1.00, -20), (0.05, -75)] + [(0.01, -120)] * n
                  + [(0.15 - 0.01 * n, -70), (1.00, -20), (0.10, -70)])
        _r, _t, _ps = prep(f)
        got = _ps[0]
        chk(got["zeros"] == n and got["seam"] is want,
            f"{n} 帧数字零 → zeros={got['zeros']}, seam={got['seam']}（期望 {want}）")

    # ---------------- ④ ⭐ 接缝优先压过 CV ----------------
    print("\n④ ⭐ fit()：接缝优先必须压过 CV（CV 会被句级平均骗过去）")
    # 场景：2 句，2 个候选停顿（左=普通、右=接缝）。
    #   切在「普通停顿」→ 速率 [10.0, 6.0] → CV = 0.250（更自洽）
    #   切在「接缝」    → 速率 [ 5.0, 12.0] → CV = 0.412（更差），但命中真接缝
    # 接缝优先开着 → 必须选接缝那组；关掉 → 回到 CV 那组。
    frames = build([(2.00, -20),
                    (0.05, -75), (0.10, -62), (0.05, -75),
                    (2.00, -20),
                    (0.05, -80), (0.10, -120), (0.05, -80),
                    (2.00, -20), (0.20, -70)])
    runs, th, ps = prep(frames)
    sents = ["あ" * 20, "い" * 24]                      # mora = 20 / 24
    total = len(frames) * SF.HOP_MS / 1000.0
    best, err = SF.fit(sents, ps, total, frames, th, 15.0)
    chk(err is None, f"拟合成功（err={err}）")
    chk(best is not None and abs(best["bounds"][1] - 4.295) < 1e-6,
        f"接缝优先 → 切在接缝 {best['bounds'][1] if best else None}（期望 4.295）")
    chk(best is not None and best["nSeam"] == 1 and best["nSeamTotal"] == 1,
        f"命中接缝 {best['nSeam']}/{best['nSeamTotal']}（期望 1/1）")
    chk(best is not None and best["cv"] > 0.3,
        f"该解的 CV = {best['cv'] if best else None}（确实比 CV 那组 0.250 差 —— 说明接缝真的压过了 CV）")

    no_seam = [dict(p, seam=False) for p in ps]         # 等价于 CLI 的 --no-seam
    best_ns, err_ns = SF.fit(sents, no_seam, total, frames, th, 15.0)
    chk(err_ns is None and best_ns is not None and abs(best_ns["bounds"][1] - 2.095) < 1e-6,
        f"关掉接缝 → 退回 CV 最优 {best_ns['bounds'][1] if best_ns else None}（期望 2.095）")
    chk(best is not None and best_ns is not None and best["bounds"][1] != best_ns["bounds"][1],
        "两种模式的结论**必须不同**（否则说明接缝判据没生效）")
    chk(best_ns is not None and best_ns["nSeam"] == 0,
        "关掉接缝后 nSeam = 0（分支真的被绕过了）")

    # ---------------- ⑤ RATE_HI 必须是 13.5 ----------------
    print("\n⑤ RATE_HI = 13.5：12.9~13.0 mora/s 的真句速不能被判成「不可能」")
    # 场景：2 句，1 个候选。第 2 句 13 mora / 1.00s = 13.0 mora/s（实锤：两版录音快读列举句 11.8~12.9）
    frames2 = build([(2.00, -20),
                     (0.05, -75), (0.10, -62), (0.05, -75),
                     (1.00, -20), (0.20, -70)])
    runs2, th2, ps2 = prep(frames2)
    sents2 = ["あ" * 16, "い" * 13]                     # mora = 16 / 13
    total2 = len(frames2) * SF.HOP_MS / 1000.0
    hi, err_hi = SF.fit(sents2, ps2, total2, frames2, th2, 15.0, rate_hi=13.5)
    lo, err_lo = SF.fit(sents2, ps2, total2, frames2, th2, 15.0, rate_hi=12.5)
    chk(hi is not None and err_hi is None,
        f"rate_hi=13.5 → 放行（句速 {hi['rates'] if hi else None} mora/s，含 13.0）")
    chk(lo is None and err_lo,
        "rate_hi=12.5 → 直接拒掉（这就是旧值让切点漂到 22.955 的机制）")

    # ---------------- ⑥ mora() 数假名 ----------------
    print("\n⑥ mora()：不数假名 = 退化成「比例法劈音节」（整条链路的根）")
    chk(SF.mora("あいうえお") == 5, f"'あいうえお' → {SF.mora('あいうえお')}（期望 5）")
    chk(SF.mora("きょう") == 2, f"'きょう' → {SF.mora('きょう')}（小写拗音 ょ 不计数，期望 2）")
    chk(SF.mora("東京") == 4, f"'東京' → {SF.mora('東京')}（汉字按 2，期望 4）")
    chk(SF.mora("") == 1, f"空串 → {SF.mora('')}（下限 1，不许 0）")
    chk(SF.mora(None) == 1, f"None → {SF.mora(None)}（下限 1，不许炸）")
    real = "家里にゴキブリ、アリ、ノミが出て困っていませんか？"
    chk(SF.mora(real) >= 20, f"真实首句 mora = {SF.mora(real)}（≥20，与实测 25 同量级）")

    # ---------------- ⑦ split_sentences / group ----------------
    print("\n⑦ split_sentences() 与 group()")
    s = SF.split_sentences("あ。い？う！\nえ。")
    chk(s == ["あ。", "い？", "う！", "え。"], f"按 。？！ 断句并去空白：{s}")
    g = SF.group([0.0, 3.0, 4.0, 10.0], 2, 15.0)
    chk(g is not None and abs(g[1][0] - 4.0) < 1e-6,
        f"group(2 段) 挑「最长段最短」的刀：{[round(x, 3) for x in g[1]] if g else None}（期望 [4.0]）")
    chk(g is not None and abs(max(g[2]) - 6.0) < 1e-6,
        f"两段最长 {max(g[2]) if g else None}s（期望 6.0s）")
    chk(SF.group([0.0, 3.0, 4.0, 10.0], 2, 5.0) is None,
        "max_seg=5.0 时两段都装不进 → 返回 None（不得静默给出超限方案）")

    # ---------------- ⑧ 源码守卫 ----------------
    print("\n⑧ 源码守卫：关键分支不许被删掉")
    chk('ZERO_DB = -100.0' in SRC, "源码里留着 ZERO_DB = -100.0")
    chk('SEAM_MIN_FRAMES = 2' in SRC, "源码里留着 SEAM_MIN_FRAMES = 2")
    chk('RATE_HI = 13.5' in SRC, "源码里留着 RATE_HI = 13.5")
    chk('RATE_HI = 12.5' not in SRC, "源码里不许再出现旧值 RATE_HI = 12.5")
    chk('--no-seam' in SRC and 'p["seam"] = False' in SRC,
        "源码里留着 --no-seam 开关（对照/回归要用）")
    chk('top_seam' in SRC and 's["nSeam"] == top_seam' in SRC,
        "源码里留着「接缝命中数优先」的分支（这是压过 CV 的那一步）")
    chk('ZERO_DB' in SRC.split('def pauses')[1].split('def mora')[0],
        "pauses() 真的用 ZERO_DB 判接缝（不是只在文件头写着）")

    print()
    print("=" * 64)
    print(f"{'✅ 全绿' if not BAD else '❌ 有失败'}  通过 {OK} / 失败 {BAD}")
    print("=" * 64)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
