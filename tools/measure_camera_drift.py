#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""measure_camera_drift.py —— 量「镜头到底有没有在推拉」的客观验收工具。

【为什么需要它】（2026-09-26 实测建立）
用户反馈：「目前跑下来镜头还是在轻微前推或者后拉，需要固定镜头」。
肉眼看容易吵（"感觉有点动"说不清是主体在动还是镜头在动），所以做成可量的指标。

对 `clients/*/episodes/*/videos/s*_v*.mp4` 全量实测（20 个单镜成片）：
    · 15/20 → 主体面积净变化 < 2%（✅ 静止）
    · 5/20  → 真漂移：**后拉** −2.2% / −5.9% / −7.8%，**前推** +2.1% / +3.3%
→ 结论：这是**真现象、发生率约 25%、双向都有、量级最大 ±8%**，
  即使提示词里已经写了 locked off / held completely steady 也会发生。

【三个指标 —— 🔴 2026-10-27 主判据再次更换，别搞反】（只依赖 ffmpeg + numpy，不引入 cv2）

★★ **主判据：自动抠背景掩膜法**（`measure_bg` / `verdict_bg`）

【这一天换了两版，两版都留下教训，别退回任何一版】
  第 0 版（整幅统计）：一段**完全静止**的片子被读到 +9.0%，另一段整幅平均差读到 35。
    根因：整幅统计 = 「主体占比 × 主体变化量」——人物占画面一半时，她自己衣服重绘就能把读数拉爆。
  第 1 版（固定外圈，距任一边 ≤12%）：**当天就被证伪** —— 构图一紧（头顶贴上沿、手臂触边），
    人物侵占外圈，一段静止片读到 66%。**"人物在哪"不能写死。**
  第 2 版（现在这版）：**不预设人在哪**，用开头连续两帧（相隔 1/24 秒，人物来不及移动）自动抠背景：
      · 两帧几乎相同的像素 = **背景候选**（机位不动时背景逐帧恒定）
      · 两帧不同的像素     = 人物（嘴、眉、微动）
    再在背景候选里量 |首帧 − 末帧|。机位一动，背景被整体重采样 → 读数飙升；
    慢速推拉同样抓得到（相邻帧差极小，背景仍算候选，但首末帧差很大）。

  读数：① `背景区%`（掩膜大小，正常 92~99）② `背景变化%` ③ **`背景中位差`（主判据，抗局部污染）**

  阈值校准（2026-10-27 全样本）：静止 **0.9 / 1.2 / 1.8 / 2.0 / 2.0 / 2.0 / 3.0**
                              轻微重绘 **5.8** ｜ 真推近 **15.0** ｜ 大幅后拉 **54.6**
  → 静止线 **3.5**、坏线 **10.0**，中间留"可疑"档（不计入退出码 1，让人眼看一眼）。

  ⚠️ 边界：**背景必须是静态实景**（演播室/办公室/室内）。走路自拍那种背景本身在动的镜头，
     此法会一直报警，必须回落人眼 + 剖面法。
  ⚠️ 它**不区分"相机动"和"背景被重绘"** —— 两者都叫"背景变了"，都对成片有害，都需要重跑或人眼裁决。

★ **旁证：1-D 剖面配准测缩放倍率**（`measure_zoom` / `measure_zoom_verdict`）
  🔴 2026-10-27 起**降级为旁证**：它在会说话的人脸画面上**误报率高**（同一段实测 +9.0%，实际 0%）。
  只在主判据报警时用它判"推"还是"拉"，**不要单独用它下结论**。
   把每帧压成「行亮度剖面 + 列亮度剖面」，以首帧为基准搜一个缩放系数 k，
   使两帧剖面相关性最高。k>1 = 内容被拉大 = **前推**；k<1 = **后拉**；k≈1 = 静止。
   **跟背景变不变无关**，这条是唯一可靠的判据。

⚠️ **参考指标：静态背景板 + 主体掩膜**（`measure`）—— **背景一变就会判反，别单独用**
   取全片逐帧中位数当背景板，逐帧求 |frame − plate| > 阈值 得当帧掩膜，看面积随时间变化。
   🔴 2026-09-26 实测事故：C1 第01期 s2 那条片子，背景从「清晰树叶 + 栏杆」变成
   「虚化光斑」，背景板被**后期帧**主导 → **早期帧差异最大** → 掩膜被撑大 →
   算出来是"**后拉 −34%**"，而画面明明是**前推**（剖面配准量到 x1.000→x1.400，+33%，
   且已顶到搜索上限）。所以它只作旁证，两者冲突时**以剖面配准为准**。

【用法】
    python tools/measure_camera_drift.py <视频...>
    python tools/measure_camera_drift.py --curve <视频>      # 逐秒缩放曲线
    python tools/measure_camera_drift.py --thr 0.02 --json <视频>

退出码：0 = 没有"机位动了"的段（含可疑） / 1 = 至少一段判机位动了（可直接挂流水线做闸门）
🔴 2026-10-27 起：**"可疑"不算失败** —— 它只表示背景有局部重绘，需人眼复核；
   把它当失败会重跑本来没问题的片子（老判据就这么白扔过钱）。

【怎么用这个结果】
判漂移的那一镜**只重跑该镜**（单段约 0.53 元），不改整条 ——
提示词侧同时确认三件事（见 SKILL.md 规矩 3.5 第 ② 条）：
    ① 有没有用**官方运镜词表**里的 `Static Shot`（"camera position and lens remain still"）
    ② 有没有写 `closes in` / `opens out` 这类**暗示推拉**的词（哪怕是"不…"的写法，也会起反作用）
    ③ 有没有给**可校准的几何锚点**（眼睛在画面里的高度、距上边缘/左右边缘的距离），
       光写"同景别"这种抽象目标，模型反而会在整条片子里"慢慢找目标"= 看起来像推拉
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

FFMPEG = r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"
FFPROBE = r"C:\Program Files\ffmpeg\bin\ffprobe.exe"

FPS = 6                  # 采样帧率（够看趋势）
W = 192                  # 采样宽度
THR = 26                 # 单通道最大差值阈值（抗压缩噪点）
EDGE = 8                 # 首/尾各取 1/EDGE 的均值算"净变化"

# ---- 背景掩膜法（v1.35 起的主判据；2026-10-27 当天迭代到第 2 版） ----
# 🔴 第 1 版是"固定外圈"（距任一边 ≤12%），当天就被证伪：**构图一紧**（头顶贴近上沿、
#    手臂触到左右边），人物自己侵占外圈 → 一段明明静止的片子读到 66%。所以改成**自动抠背景**。
BG_W, BG_H = 576, 324       # 取帧尺寸（比剖面法的 192 宽精细，够看边缘重影）
BG_PIX_THR = 8              # 单像素"算变化"的灰度差阈值（0-255）
BG_CONSEC_THR = 4           # 开头相邻两帧"算同一像素"的阈值 —— 用它定义背景

# 阈值校准（2026-10-27 全样本，背景中位差）：
#   静止 0.9 / 1.2 / 1.8 / 2.2  ｜ 轻微重绘 5.8 ｜ 真推近 16.0 ｜ 大幅后拉 54.6
#   → 静止线 3.5、坏线 10.0，中间留"可疑"档让人眼看一眼。
BG_MED_OK = 3.5             # ≤ 此值 → 判静止
BG_MED_BAD = 10.0           # ≥ 此值 → 判机位动了


def _probe_duration(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        return float([x for x in r.stdout.strip().splitlines() if x][0])
    except (IndexError, ValueError):
        return 0.0


def _grab(path, idx=None, last=False, dur=0.0):
    """取一帧灰度图：idx=第几帧；last=True 取末帧。失败返回 None"""
    import numpy as np
    if last:
        args = ["-ss", f"{max(dur - 0.2, 0):.2f}", "-i", path, "-vf", f"scale={BG_W}:{BG_H}"]
    else:
        args = ["-i", path, "-vf", f"select=eq(n\\,{idx}),scale={BG_W}:{BG_H}"]
    p = subprocess.run([FFMPEG, "-v", "error"] + args +
                       ["-vframes", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                       capture_output=True)
    b = np.frombuffer(p.stdout, dtype=np.uint8)
    if b.size != BG_W * BG_H:
        return None
    return b.reshape(BG_H, BG_W).astype(np.int16)


def measure_bg(path):
    """★ 主判据：**自动抠背景掩膜**法 → dict(bg_ratio / bg_chg_pct / bg_med / bg_mean) 或 None

    原理（不预设人在画面哪里，所以构图松紧都不影响）：
      取**开头连续两帧** f0 / f1（相隔 1/24 秒，人物来不及移动）：
        · 两帧几乎相同的像素 = **背景候选**（机位不动时背景逐帧恒定）
        · 两帧不同的像素     = 人物（嘴、眉、微动）
      再在**背景候选**里量 |f0 − f末帧|：
        · 静止   → 背景全程没变 → 中位差 ≈ 1~2
        · 机位动 → 背景被整体重采样 → 中位差 20~50
      慢速推拉同样抓得到：相邻两帧差极小（背景仍算候选），但首末帧差很大。

    校准（2026-10-27，已知好/坏）：
      静止 1.0 / 1.0 / 2.0 / 2.0（中位）↔ 机位动了 51.0，可疑档 6.0 / 15.0
    """
    import numpy as np
    dur = _probe_duration(path)
    f0, f1, fl = _grab(path, 0, dur=dur), _grab(path, 1, dur=dur), _grab(path, last=True, dur=dur)
    if f0 is None or fl is None:
        return None
    if f1 is None:                      # 极短片段拿不到第二帧 → 退化为全画幅
        bg = np.ones_like(f0, dtype=bool)
    else:
        bg = np.abs(f0 - f1) <= BG_CONSEC_THR
        if bg.mean() < 0.25:            # 兜底：掩膜太小说明开头就在剧烈变化，别信它
            bg = np.ones_like(f0, dtype=bool)
    d = np.abs(f0 - fl)[bg]
    return {"file": path, "bg_duration": round(dur, 2),
            "bg_ratio": float(bg.mean() * 100.0),
            "bg_chg_pct": float((d > BG_PIX_THR).mean() * 100.0),
            "bg_med": float(np.median(d)),
            "bg_mean": float(d.mean())}


def verdict_bg(r, med_ok=BG_MED_OK, med_bad=BG_MED_BAD):
    """→ (state, 中文判读)。state ∈ {"ok", "suspect", "bad"}

    ⚠️ "suspect" 不计入退出码 1 —— 它只代表"背景有局部重绘，需人眼复核一次"，
    直接判"重跑"会白扔钱（2026-10-27 教训：老判据把实际 0% 的片子判成 +9% 要重跑）。
    """
    med = r["bg_med"]
    if med <= med_ok:
        return "ok", "✅ 机位静止"
    if med >= med_bad:
        return "bad", f"🔴 机位动了（背景中位差 {med:.1f}）"
    return "suspect", "⚠️ 可疑（背景局部重绘，建议人眼看首末帧）"



def _frames(path):
    """→ (ndarray[n,h,w,3] int16, w, h, duration)；失败返回 (None, 0, 0, 0)"""
    import numpy as np
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        dur = float([x for x in r.stdout.strip().splitlines() if x][0])
    except (IndexError, ValueError):
        return None, 0, 0, 0.0
    p = subprocess.run([FFMPEG, "-v", "error", "-i", path,
                        "-vf", f"scale={W}:-2,fps={FPS}", "-f", "rawvideo",
                        "-pix_fmt", "rgb24", "-"], capture_output=True)
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    n = int(dur * FPS)
    if n <= 1 or buf.size == 0:
        return None, 0, 0, dur
    h = (buf.size // n) // (W * 3)
    if h <= 1:
        return None, 0, 0, dur
    buf = buf[:n * W * h * 3].reshape(n, h, W, 3).astype(np.int16)
    return buf, W, h, dur


def measure_zoom(path, ref=0, kmin=0.80, kmax=1.40, step=0.002):
    """★ 主指标：**1-D 剖面配准测真实缩放倍率**（跟背景变不变无关）。

    原理：把每帧压成「行亮度剖面（h 维）+ 列亮度剖面（w 维）」，以首帧为基准，
    在 [kmin, kmax] 搜一个缩放系数 k，使 `warp(第 i 帧, k)` 与首帧剖面相关性最高。
    k>1 = 内容被拉大 = **前推**；k<1 = **后拉**；k≈1 = 静止。

    🔴 为什么必须换成这个（2026-09-26 实测事故）：
    原来的"静态背景板 + 主体掩膜"法**判反了** —— 那条片子的背景从「清晰树叶+栏杆」
    变成「虚化光斑」，背景板被后期帧主导，早期帧反而差异最大 → 掩膜被撑大 →
    算出来是"后拉 −34%"，**而画面明明是前推**。剖面配准不受这种背景变化影响。
    """
    import numpy as np
    fr, w, h, dur = _frames(path)
    if fr is None:
        return None
    lum = (0.299 * fr[:, :, :, 0] + 0.587 * fr[:, :, :, 1]
           + 0.114 * fr[:, :, :, 2]).astype(np.float32)
    rowp, colp = lum.mean(axis=2), lum.mean(axis=1)

    def _warp(p, k, c):
        idx = np.clip(c + k * (np.arange(len(p)) - c), 0, len(p) - 1)
        return np.interp(idx, np.arange(len(p)), p)

    def _corr(a, b):
        a, b = a - a.mean(), b - b.mean()
        d = float(np.sqrt((a * a).sum() * (b * b).sum()))
        return float((a * b).sum()) / d if d else 0.0

    ks = np.arange(kmin, kmax + 1e-9, step)
    r0, c0 = rowp[ref], colp[ref]
    curve = []
    for i in range(len(rowp)):
        best, bk = -2.0, 1.0
        for k in ks:
            s = 0.5 * (_corr(r0, _warp(rowp[i], k, h / 2.0))
                       + _corr(c0, _warp(colp[i], k, w / 2.0)))
            if s > best:
                best, bk = s, float(k)
        curve.append(bk)
    curve = np.asarray(curve, dtype=np.float64)
    q = max(1, len(curve) // 4)
    # 🔴 用**首尾各 1/4 的中位数**而不是均值：单帧抖动（首帧曝光异常 / 一次误配准）
    #    会把均值带偏 —— 实测第06期 s1 的开头有一帧掉到 x0.888，用均值算出 +4.2% 假漂移，
    #    换成中位数后是 +1.4%（判静止）。抗单点异常是必须的。
    first, last = float(np.median(curve[:q])), float(np.median(curve[-q:]))
    t = np.arange(len(curve)) / float(FPS)
    slope = float(np.polyfit(t, curve, 1)[0])
    hit_rail = float(curve[-q:].max()) >= kmax - step or float(curve[-q:].min()) <= kmin + step
    return {"file": path, "duration": round(dur, 2), "frames": len(curve),
            "zoom_first": first, "zoom_last": last,
            "zoom_net": (last / first - 1.0) if first else 0.0,
            "zoom_slope_per_sec": slope, "hit_rail": hit_rail, "curve": curve.tolist()}


def measure_zoom_verdict(z, limit):
    """→ (ok, 中文判读)"""
    n = z["zoom_net"]
    if abs(n) < limit:
        return True, "✅ 基本静止"
    d = "前推" if n > 0 else "后拉"
    rail = "（已顶到搜索上限，实际更大）" if z["hit_rail"] else ""
    return False, f"🔴 {d} x{z['zoom_first']:.3f}→x{z['zoom_last']:.3f} = {n*100:+.1f}%{rail}"


def _skin_mask(fr):
    """YCbCr 肤色掩膜（脸+手）—— **比背景板法稳**，见文件头 §为什么有两个指标。"""
    import numpy as np
    r = fr[:, :, 0].astype(np.float32)
    g = fr[:, :, 1].astype(np.float32)
    b = fr[:, :, 2].astype(np.float32)
    y = 0.299 * r + 0.587 * g + 0.114 * b
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    return (y > 55) & (cb >= 74) & (cb <= 130) & (cr >= 130) & (cr <= 178)


def measure_skin(path):
    """按肤色区域量尺度：脸/手变大 = 前推。→ dict 或 None"""
    import numpy as np
    fr, w, h, dur = _frames(path)
    if fr is None:
        return None
    frac, top, wid = [], [], []
    for i in range(len(fr)):
        m = _skin_mask(fr[i])
        frac.append(float(m.sum()) / (w * h))
        ys, xs = np.where(m)
        top.append(float(ys.min()) / h if len(ys) else 1.0)
        wid.append(float((xs.max() - xs.min()) + 1) / w if len(xs) else 0.0)
    t = np.arange(len(fr)) / float(FPS)

    def slope(v):
        return float(np.polyfit(t, np.asarray(v, dtype=np.float64), 1)[0])

    def net(v):
        v = np.asarray(v, dtype=np.float64)
        k = max(1, len(v) // EDGE)
        return float(v[-k:].mean() - v[:k].mean())

    return {"file": path, "duration": round(dur, 2), "frames": len(fr),
            "skin_frac_first": frac[0], "skin_frac_net": net(frac),
            "skin_frac_slope_per_sec": slope(frac),
            "skin_w_net": net(wid), "skin_w_slope_per_sec": slope(wid),
            "skin_top_first": top[0], "skin_top_net": net(top),
            "curve_frac": frac, "curve_top": top, "curve_w": wid}


def measure(path, thr=THR):
    """→ dict(面积斜率/净变化/包围盒斜率 …) 或 None"""
    import numpy as np
    fr, w, h, dur = _frames(path)
    if fr is None:
        return None
    plate = np.median(fr, axis=0)                       # 背景板
    area, bh, bw = [], [], []
    for i in range(len(fr)):
        m = np.abs(fr[i] - plate).max(axis=2) > thr
        area.append(float(m.sum()) / (w * h))
        ys, xs = np.where(m)
        bh.append((ys.max() - ys.min()) / float(h) if len(ys) else 0.0)
        bw.append((xs.max() - xs.min()) / float(w) if len(xs) else 0.0)
    t = np.arange(len(fr)) / float(FPS)

    def slope(v):
        return float(np.polyfit(t, np.asarray(v, dtype=np.float64), 1)[0])

    def net(v):
        v = np.asarray(v, dtype=np.float64)
        k = max(1, len(v) // EDGE)
        return float(v[-k:].mean() - v[:k].mean())

    return {"file": path, "duration": round(dur, 2), "frames": len(fr),
            "area_slope_per_sec": slope(area), "area_net": net(area),
            "area_first": area[0], "h_net": net(bh), "w_net": net(bw),
            "h_slope_per_sec": slope(bh), "w_slope_per_sec": slope(bw)}


def verdict(r, limit):
    """→ (ok, 中文判读)"""
    n = r["area_net"]
    if abs(n) < limit:
        return True, "✅ 基本静止"
    d = "前推（主体变大）" if n > 0 else "后拉（主体变小）"
    return False, f"🔴 {d} {n*100:+.1f}%"


def main():
    ap = argparse.ArgumentParser(description="量视频镜头是否在推拉（固定机位客观验收）")
    ap.add_argument("videos", nargs="+", help="mp4 路径（可多个）")
    ap.add_argument("--thr", type=float, default=0.02,
                    help="【旁证】剖面法净变化阈值（默认 0.02 = 2%%）")
    ap.add_argument("--bg-med", type=float, default=BG_MED_OK,
                    help="【主判据】背景区中位差上限，超过不判静止（默认 3.5）")
    ap.add_argument("--curve", action="store_true", help="额外打印逐秒缩放曲线")
    ap.add_argument("--json", dest="as_json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    rows, bad, suspect = [], 0, 0
    for f in a.videos:
        rg = measure_bg(f)
        if not rg:
            rows.append({"file": f, "ok": False, "state": "bad", "note": "读取失败"})
            bad += 1
            continue
        state, note = verdict_bg(rg, a.bg_med)
        z = measure_zoom(f)          # 旁证：只用来判"推"还是"拉"
        z_ok, z_note = (measure_zoom_verdict(z, a.thr) if z else (True, "（剖面法读取失败）"))
        row = {"file": f, "ok": state == "ok", "state": state, "note": note,
               "bg_ratio": rg["bg_ratio"], "bg_chg_pct": rg["bg_chg_pct"],
               "bg_med": rg["bg_med"], "duration": rg["bg_duration"],
               "zoom_first": z["zoom_first"] if z else None,
               "zoom_last": z["zoom_last"] if z else None,
               "zoom_net": z["zoom_net"] if z else None,
               "zoom_note": z_note}
        if state == "bad":
            bad += 1
        elif state == "suspect":
            suspect += 1
        rows.append(row)
        if a.curve and z:
            print(f"\n  {Path(f).name} 逐秒缩放（旁证）：")
            for i in range(0, len(z["curve"]), FPS):
                print(f"    {i/FPS:5.1f}s   x{z['curve'][i]:.3f}")

    if a.as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        print(f"{'文件':<40}{'时长':>7}{'背景区%':>9}{'背景变化%':>10}{'背景中位':>9}"
              f"{'剖面净变化':>11}  判读")
        print("-" * 100)
        for r in rows:
            name = r["file"].replace("\\", "/").split("/")[-1]
            if name == r["file"]:
                name = r["file"][-40:]
            if "bg_med" not in r:
                print(f"{name:<40}{'-':>7}{'-':>9}{'-':>10}{'-':>9}{'-':>11}  {r['note']}")
                continue
            zn = (f"{r['zoom_net']*100:>+10.1f}%" if r["zoom_net"] is not None else "-")
            print(f"{name:<40}{r['duration']:>6.2f}s"
                  f"{r['bg_ratio']:>9.1f}{r['bg_chg_pct']:>10.1f}{r['bg_med']:>9.1f}{zn}  {r['note']}")
            # 只在主判据报警时，才把旁证的"推/拉"补在后面（它是方向指示，不是判据）
            if r["state"] != "ok" and r["zoom_net"] is not None and abs(r["zoom_net"]) >= a.thr:
                print(f"{'':<40}    ↳ 剖面法旁证：{r['zoom_note']}"
                      f"（🔴 仅在背景本身在动时可信，别单独用）")
        print(f"\n{len(rows) - bad - suspect}/{len(rows)} 段判静止"
              + (f"，{suspect} 段可疑（人眼复核首末帧，别急着重跑）" if suspect else "")
              + (f"，{bad} 段判漂移 → **只重跑这几段**（每段约 0.53 元）" if bad else ""))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
