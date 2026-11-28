#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""color_match.py — 分段校色（闭环）：把一条多段成片里各段的色彩拉到同一基准。

为什么要它（2026-11-14 第17期实测）：
  多段分别生成时，每段的饱和度/亮度/色温都不一样；接力模式还会**逐代衰减**
  （每代参考图 = 上一代的视频帧，模型按自己的曝光重画）：
    饱和 33.0 → 31.2 → 28.9 → 26.4，亮度 51.6 → 47.5 → 45.3 → 44.0，
    红绿通道一路掉、蓝相对升高 → 画面越来越灰越来越冷。
  线性增益靠手算一定不准（`eq` 的 brightness 压暗反而会把「相对饱和度」抬高），
  所以这里走**闭环**：渲染 → 测量 → 修正参数 → 再渲染，2~3 轮收敛。

用法：
  python tools/color_match.py 成片.mp4 成片_校色.mp4
  python tools/color_match.py 成片.mp4 成片_校色.mp4 --cuts "14.133,25.033"
  python tools/color_match.py ... --max-it 4 --tol 0.6

目标基准取**各段中位数**（不是最艳那段、也不是原图），这样每段都只动一小步，
不会把某一镜拉爆。
"""
import argparse
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h3_common import find_media_tool      # noqa: E402

W, H = 320, 180


def _ff():
    return find_media_tool("ffmpeg")


def gray_frames(p, fps=30, w=160, h=90):
    r = subprocess.run([_ff(), "-v", "error", "-i", p, "-vf", "scale=%d:%d,fps=%d" % (w, h, fps),
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
    b = r.stdout
    n = len(b) // (w * h)
    return np.frombuffer(b[: n * w * h], dtype=np.uint8).reshape(n, h, w).astype(np.float32), n / fps


def auto_cuts(p, expect=2):
    """在整片里找 expect 个最大跳变当切点（相隔 ≥2s）"""
    arr, total = gray_frames(p)
    if len(arr) < 3:
        return [], total
    diff = np.abs(np.diff(arr, axis=0)).mean(axis=(1, 2))
    idx = np.argsort(diff)[-max(12, expect * 4):][::-1]
    cuts = []
    for i in idx:
        t = float((i + 1) / 30.0)
        if all(abs(t - c) > 2 for c in cuts):
            cuts.append(round(t, 3))
        if len(cuts) == expect:
            break
    return sorted(cuts), total


def measure(p, a, b):
    r = subprocess.run([_ff(), "-v", "error", "-ss", "%.3f" % a, "-to", "%.3f" % b, "-i", p,
                        "-vf", "scale=%d:%d,fps=2" % (W, H), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True)
    bb = r.stdout
    n = len(bb) // (W * H * 3)
    if n == 0:
        return None
    arr = np.frombuffer(bb[: n * W * H * 3], dtype=np.uint8).reshape(n, H, W, 3).astype(np.float32)
    mx = arr.max(axis=3)
    mn = arr.min(axis=3)
    sat = float(np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0).mean() * 100)
    v = float((mx / 255).mean() * 100)
    rgb = arr.reshape(-1, 3).mean(axis=0)
    return sat, v, rgb


def main():
    ap = argparse.ArgumentParser(description="分段校色（闭环迭代）")
    ap.add_argument("src")
    ap.add_argument("out")
    ap.add_argument("--cuts", default="", help="切点秒，逗号分隔；不给就自动检测")
    ap.add_argument("--max-it", type=int, default=4)
    ap.add_argument("--tol", type=float, default=0.6, help="饱和度收敛容差（百分点）")
    ap.add_argument("--ref", default="",
                    help="参考图（原始形象照）。给了就用它的统计值当**绝对基准**；"
                         "不给才回落到各段中位数 —— 🔴 2026-11-19 实测：5 段一起偏暗时，"
                         "中位数也偏暗，于是「大家一致地偏暗」，永远回不到原素材色域")
    a = ap.parse_args()

    if a.cuts:
        cuts = sorted(float(x) for x in a.cuts.split(",") if x.strip())
        total = float(subprocess.run([find_media_tool("ffprobe"), "-v", "error", "-show_entries",
                                      "format=duration", "-of", "default=nw=1:nk=1", a.src],
                                     capture_output=True, text=True).stdout.strip())
    else:
        cuts, total = auto_cuts(a.src)
    segs = []
    prev = 0.0
    for c in cuts + [total]:
        segs.append(c if c > total else c)
    bounds = [(0.0, cuts[0])] if cuts else [(0.0, total)]
    for i in range(len(cuts)):
        end = cuts[i + 1] if i + 1 < len(cuts) else total
        bounds.append((cuts[i], end))
    names = ["s%d" % (i + 1) for i in range(len(bounds))]
    print("切点 %s ｜ 总长 %.2fs ｜ %d 段" % (cuts, total, len(bounds)))

    base = {}
    for nm, (x, y) in zip(names, bounds):
        base[nm] = measure(a.src, x, y)
    if a.ref:
        import ref_color as RC
        _rs, _rv, _rrgb = RC.frame_stats(a.ref)
        t_sat, t_v, t_rgb = float(_rs), float(_rv), np.array(_rrgb)
        print("基准：**原素材**（%s）" % os.path.basename(a.ref))
    else:
        t_sat = float(np.median([base[n][0] for n in names]))
        t_v = float(np.median([base[n][1] for n in names]))
        t_rgb = np.median(np.array([base[n][2] for n in names]), axis=0)
        print("基准：各段中位数（⚠️ 会「一致地偏」，要回原素材请用 --ref）")
    print("目标：饱和 %.1f%%  亮度 %.1f%%  RGB %.0f/%.0f/%.0f" % (t_sat, t_v, *t_rgb))

    params = {n: {"g": [1.0, 1.0, 1.0], "s": 1.0} for n in names}
    cur = a.src
    for it in range(1, a.max_it + 1):
        parts = []
        for nm, (x, y) in zip(names, bounds):
            p = params[nm]
            if len(bounds) == 1:
                win = "gte(t,0)"
            elif nm == names[0]:
                win = "lt(t,%.3f)" % cuts[0]
            elif nm == names[-1]:
                win = "gte(t,%.3f)" % cuts[-1]
            else:
                i = names.index(nm)
                win = "between(t,%.3f,%.3f)" % (cuts[i - 1], cuts[i])
            parts.append("colorchannelmixer=rr=%.4f:gg=%.4f:bb=%.4f:enable='%s'"
                         % (p["g"][0], p["g"][1], p["g"][2], win))
            parts.append("eq=saturation=%.4f:enable='%s'" % (p["s"], win))
        tmp = a.out.replace(".mp4", "_it%d.mp4" % it)
        subprocess.run([_ff(), "-y", "-v", "error", "-i", a.src, "-vf", ",".join(parts),
                        "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-c:a", "copy", tmp], check=True)
        done = True
        print("--- 第 %d 轮 ---" % it)
        for nm, (x, y) in zip(names, bounds):
            m = measure(tmp, x, y)
            print("   %-4s 饱和%.1f%% 亮度%.1f%% RGB %.0f/%.0f/%.0f" % (nm, m[0], m[1], *m[2]))
            if abs(t_sat - m[0]) > a.tol or np.abs(t_rgb - m[2]).max() > 1.6:
                done = False
                p = params[nm]
                p["s"] = round(p["s"] * float(np.clip(t_sat / max(m[0], 1e-6), 0.9, 1.1)), 4)
                for i in range(3):
                    p["g"][i] = round(p["g"][i] * float(np.clip(t_rgb[i] / max(m[2][i], 1e-6), 0.94, 1.06)), 4)
        cur = tmp
        if done:
            print("已收敛")
            break

    subprocess.run([_ff(), "-y", "-v", "error", "-i", cur, "-c:v", "libx264", "-crf", "21",
                    "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "copy",
                    "-movflags", "+faststart", a.out], check=True)
    print("参数：", json.dumps(params, ensure_ascii=False))
    for nm, (x, y) in zip(names, bounds):
        m = measure(a.out, x, y)
        print("最终 %-4s 饱和%.1f%% 亮度%.1f%% RGB %.0f/%.0f/%.0f" % (nm, m[0], m[1], *m[2]))
    for f in os.listdir(os.path.dirname(a.out) or "."):
        if f.startswith(os.path.basename(a.out).replace(".mp4", "_it")):
            try:
                os.remove(os.path.join(os.path.dirname(a.out) or ".", f))
            except OSError:
                pass


if __name__ == "__main__":
    main()
