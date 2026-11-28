#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""seam_check.py — 接力片「切点体检」：默认硬切，量尺寸差排查要不要重跑。

为什么需要它（2026-11-16 第18期实测，用户原话「切点处有轻微叠化运镜感」）：
  上一版把「0.16s 交叉淡化」当成了万能甜点，结果在这一期**反而成了问题本身** ——
  两段构图本来只差 1.5~2.3%，我却多叠了一层，叠化把背景（树/长椅/路人）的位移
  揉成了「镜头轻轻漂一下」，被一眼看穿。
  ⇒ **2026-11-17 用户定：接缝一律硬切，不做叠化。** 本工具现在只回答一件事 ——
     人像尺寸差大不大：差得小（<3%）直接硬切；差得大（>15%）说明该**重跑后一段**，
     不是该淡化。

两条实测教训（别再犯）：
  ① 量景别差要用**人脸检测（Haar）**，不能用「肤色列宽」——
     自拍视角的手臂是肤色，会把统计拉宽，第18期因此误报成 23~27%（真实 2%）。
  ② **半帧过渡（0.06s）最差**：既没软化（5.06x，比硬切 3.08x 还糟），
     又引入一张混合帧。（历史记录，已不再用淡化，留作反例。）

用法（需要 cv2，用共享 ASR 环境跑）：
  "<asr venv>/python.exe" tools/seam_check.py --video 成片.mp4 --cuts "11.633,19.433"
  # 不给 --cuts 就自动找最大的 2 处跳变
输出：每个切点的「人像尺寸差」「突兀度倍数」「建议」。
"""
import argparse
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h3_common import find_media_tool      # noqa: E402

FPS = 24
GW, GH = 240, 135          # 算像素差用的缩略尺寸


def ff():
    return find_media_tool("ffmpeg")


def probe_dur(p):
    r = subprocess.run([find_media_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", p], capture_output=True, text=True)
    return float((r.stdout or "0").strip() or 0)


def gray_frames(p):
    r = subprocess.run([ff(), "-v", "error", "-i", p, "-vf", "scale=%d:%d,fps=%d" % (GW, GH, FPS),
                        "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True)
    b = r.stdout
    n = len(b) // (GW * GH)
    return np.frombuffer(b[: n * GW * GH], dtype=np.uint8).reshape(n, GH, GW).astype(np.float32)


def auto_cuts(diff, expect=2):
    idx = np.argsort(diff)[-max(12, expect * 4):][::-1]
    cuts = []
    for i in idx:
        t = float((i + 1) / FPS)
        if all(abs(t - c) > 2 for c in cuts):
            cuts.append(round(t, 3))
        if len(cuts) == expect:
            break
    return sorted(cuts)


def face_w_png(video, t, cascade, w=1920, h=1088):
    import cv2
    r = subprocess.run([ff(), "-v", "error", "-ss", "%.3f" % max(0.0, t), "-i", video, "-frames:v", "1",
                        "-vf", "scale=%d:%d" % (w, h), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                       capture_output=True)
    raw = r.stdout[: w * h * 3]
    if len(raw) < w * h * 3:
        return None
    img = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    fs = cascade.detectMultiScale(g, 1.1, 6, minSize=(int(w * 0.06), int(w * 0.06)))
    if len(fs) == 0:
        return None
    x, y, fw, fh = max(fs, key=lambda b: b[2] * b[3])
    return fw / w


def advise(d_face, ratio):
    if d_face is None:
        if ratio > 2.5:
            return "硬切（像换机位）；别淡化", "看不清脸，只能看像素倍数"
        return "硬切即可", "看不清脸，像素差本身就小"
    d = abs(d_face)
    if d < 3 and ratio < 2.5:
        return "硬切即可（构图本来就对齐）", "尺寸差小、像素差也小"
    if d < 3 and ratio >= 2.5:
        return "硬切（当剪辑点），不要淡化", "尺寸对齐但内容差 → 淡化只会变成「漂移感」"
    if d < 15:
        return "硬切当剪辑点；差得明显就重跑后一段", "尺寸差中等，硬切会跳，但叠化更像穿帮"
    return "必须重跑后一段", "尺寸差过大，硬切和淡化都救不了"


def main():
    ap = argparse.ArgumentParser(description="接力片切点体检：默认硬切，量尺寸差判断要不要重跑")
    ap.add_argument("--video", required=True)
    ap.add_argument("--cuts", default="", help="切点秒，逗号分隔；不给就自动找最大的 2 处")
    a = ap.parse_args()

    total = probe_dur(a.video)
    arr = gray_frames(a.video)
    if len(arr) < 3:
        sys.exit("❌ 读不出帧")
    diff = np.abs(np.diff(arr, axis=0)).mean(axis=(1, 2))

    cuts = ([float(x) for x in a.cuts.split(",") if x.strip()] if a.cuts
            else auto_cuts(diff))
    cuts = sorted(cuts)
    mask = np.ones(len(diff), bool)
    for c in cuts:
        mask[max(0, int((c - 0.6) * FPS)):int((c + 0.6) * FPS)] = False
    base = float(diff[mask].mean()) if mask.any() else float(diff.mean())

    try:
        import cv2
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        has_cv = not cascade.empty()
    except Exception:                                            # noqa: BLE001
        has_cv, cascade = False, None

    print("片长 %.2fs ｜ 切点 %s ｜ 镜内基线帧差 %.2f ｜ 人脸检测 %s"
          % (total, cuts, base, "Haar ✓" if has_cv else "不可用（请用 ASR venv 跑）"))
    print("-" * 78)
    for c in cuts:
        # 🔴 差一帧就量错地方：diff[i] 是「第 i 帧 → 第 i+1 帧」，而切点 t=(i+1)/FPS，
        #    所以切点对应的索引是 t*FPS - 1。用 t*FPS 会量到切点**之后**那一帧，
        #    把突兀度算得偏小（第18期实测：错一位得 0.97x，对一位得 3.0x）。
        i = int(round(c * FPS)) - 1
        i = max(0, min(i, len(diff) - 1))
        ratio = float(diff[i]) / base if base else 0
        d_face = None
        if has_cv:
            A = face_w_png(a.video, c - 1.0 / FPS, cascade)
            B = face_w_png(a.video, c + 1.0 / FPS, cascade)
            if A and B:
                d_face = (B / A - 1) * 100
        s_face = "%.1f%%" % d_face if d_face is not None else "n/a"
        act, why = advise(d_face, ratio)
        print("切点 %6.3fs  人像尺寸差 %7s  突兀度 %5.2fx  →  %s" % (c, s_face, ratio, act))
        print("          理由：%s" % why)
    print("-" * 78)
    print("判据：接缝一律硬切，不做叠化（2026-11-17 用户定）。")
    print("      尺寸差 <3% → 直接硬切（<2.5x 更干净；≥2.5x 当剪辑点，别淡化）；")
    print("      3~15% → 先重跑后一段求构图一致，跑不动就当剪辑点硬切；>15% → 必须重跑。")
    print("      半帧过渡（0.06s）不用：实测比硬切更糟（5.06x vs 3.08x）。")


if __name__ == "__main__":
    main()
