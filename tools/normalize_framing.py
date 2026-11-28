#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""normalize_framing.py —— 把多段数字人口播视频的取景统一对齐（ffmpeg + PIL + numpy，不引入 cv2）。

【为什么】（2026-11-13）
MiniMax-H3 Ref2Video 每次独立生成会各自选一个起始取景，导致段间尺度跳变
（实测镜1 肩宽~47% vs 镜2 ~57%，差~10pp）。提示词几何锚（build_prompt.CN_GEO_ANCHOR）
已改为「参考图量化硬约束」来压制；本工具是兜底：后期把每段取景对齐到同一基准
（默认某段视频，推荐镜1），接缝前应用，保证成片段间尺度一致、不跳。

【量法：人脸模板 NCC】电竞房背景有白色代码编辑器、橙/蓝霓虹，颜色法（肤色/白衬衫）
会被背景污染到饱和，不可靠。故改用「基准段首帧的人脸」作模板，对每段采样帧做
归一化互相关（NCC）搜索，定位人脸位置与尺度——背景再花也不会匹配人脸。
角色盒 = 人脸 top(头顶留白) / cx(水平居中) / width(脸宽≈尺度)。

【对齐】缩放 k = 目标脸宽 / 本段脸宽（肩宽随脸宽恒定）。
· k>=1（本段脸更小→推近）：crop 窗口落到人脸上、脸顶对齐目标 top，scale=W:H，无黑边。
· k<1（本段脸更大→拉远）：整帧缩小后 pad 到 W×H，脸顶对齐目标 top——目标脸更大时会留薄边
  （静态暗背景上几乎不可见）。这是「把更大的段缩到基准」的固有代价。

【用法】
  python normalize_framing.py --ref <基准段.mp4> --out <目录> s1.mp4 s2.mp4 s3.mp4
  不带 --ref 时默认以第一段为基准（推荐显式 --ref 镜1）。
  输出：每段对齐后的副本（保留原音轨 -c:a copy），并打印对齐前后脸宽差。
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

FFMPEG = shutil.which("ffmpeg") or (str(Path.home() / ".local/bin/ffmpeg")
                                    if (Path.home() / ".local/bin/ffmpeg").exists() else "ffmpeg")
FFPROBE = shutil.which("ffprobe") or (str(Path.home() / ".local/bin/ffprobe")
                                      if (Path.home() / ".local/bin/ffprobe").exists() else "ffprobe")
W_SAMPLE = 240
FPS = 6


def _probe(path):
    r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True)
    parts = [x for x in r.stdout.strip().splitlines() if x]
    if not parts:
        return None
    a, b, c = (parts[0].split(",") + ["0", "0", "0"])[:3]
    try:
        return int(a), int(b), float(c or 0)
    except ValueError:
        return None


def _frames_rgb(path, w=W_SAMPLE, fps=FPS):
    p = subprocess.run([FFMPEG, "-v", "error", "-i", path,
                        "-vf", f"scale={w}:-2,fps={fps}", "-f", "rawvideo",
                        "-pix_fmt", "rgb24", "-"], capture_output=True)
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    if buf.size == 0:
        return None, None
    _, _, dur = _probe(path) or (0, 0, 0)
    n = max(1, int(round(dur * fps)))
    h = buf.size // n // (w * 3)
    if h <= 1:
        return None, None
    return buf[:n * w * h * 3].reshape(n, h, w, 3), (w, h)


def _to_gray(rgb):
    return (0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]).astype(np.float32)


def _face_template_from_rgb(rgb):
    """取肤色框上半部（脸）作模板 → (T_gray, Th, Tw) 或 (None,None,None)"""
    r = rgb[:, :, 0].astype(np.float32)
    g = rgb[:, :, 1].astype(np.float32)
    b = rgb[:, :, 2].astype(np.float32)
    y = 0.299 * r + 0.587 * g + 0.114 * b
    cb = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b
    m = (y > 80) & (cb >= 100) & (cb <= 135) & (cr >= 135) & (cr <= 170)
    ys, xs = np.where(m)
    h, w = rgb.shape[:2]
    if len(ys) < 30:                       # 退化：用中央上半部
        ys = np.arange(int(h * 0.12), int(h * 0.45))
        xs = np.arange(int(w * 0.30), int(w * 0.70))
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    face_h = max(4, int((y1 - y0) * 0.8))  # 去脖子/衬衫，只留脸
    crop = rgb[y0:y0 + face_h, x0:x1]
    gray = _to_gray(crop).astype(np.uint8)
    from PIL import Image
    im = Image.fromarray(gray).resize((max(8, int(crop.shape[1] * 64 / crop.shape[0])), 64))
    T = np.asarray(im).astype(np.float32)
    return T, T.shape[0], T.shape[1]


def _ncc(patch, tnorm):
    p = patch - patch.mean()
    d = np.sqrt((p * p).sum())
    return float((p * tnorm).sum() / d) if d > 0 else 0.0


def _face_box_from_frames(frames, T, Tw, Th):
    """frames: list of rgb(240xH)。返回 median 盒 {top,cx,width} 归一化，或 None"""
    from scipy.ndimage import zoom
    tmean = T - T.mean()
    tnorm = tmean / (np.sqrt((tmean * tmean).sum()) + 1e-9)
    scales = np.arange(0.78, 1.32, 0.05)
    H, W = frames[0].shape[0], frames[0].shape[1]
    tops, cxs, widths = [], [], []
    for fr in frames:
        g = _to_gray(fr)
        best, by, bx, bs = -2.0, None, None, None
        for s in scales:
            rt = zoom(T, (s, s), order=1)
            rh, rw = rt.shape
            if rh < 3 or rw < 3 or rh >= H or rw >= W:
                continue
            tn = (rt - rt.mean()) / (np.sqrt(((rt - rt.mean()) ** 2).sum()) + 1e-9)
            for y in range(int(0.02 * H), int(0.45 * H), 5):
                if y + rh > H:
                    break
                for x in range(int(0.25 * W), int(0.75 * W), 5):
                    if x + rw > W:
                        break
                    sc = _ncc(g[y:y + rh, x:x + rw], tn)
                    if sc > best:
                        best, by, bx, bs = sc, y, x, s
        if bx is None:
            continue
        tops.append(by / H)
        cxs.append((bx + Tw * bs / 2.0) / W)
        widths.append(Tw * bs / W)
    if not tops:
        return None
    return {"top": float(np.median(tops)), "cx": float(np.median(cxs)),
            "width": float(np.median(widths))}


def ref_template_and_box(ref_path):
    if ref_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
        p = subprocess.run([FFMPEG, "-v", "error", "-i", ref_path,
                            "-vf", f"scale={W_SAMPLE}:-2", "-f", "rawvideo",
                            "-pix_fmt", "rgb24", "-"], capture_output=True)
        buf = np.frombuffer(p.stdout, dtype=np.uint8)
        w = W_SAMPLE
        h = buf.size // (w * 3)
        rgb = buf[:w * h * 3].reshape(1, h, w, 3)[0]
    else:
        fr, _ = _frames_rgb(ref_path)
        if fr is None:
            return None, None, None, None
        rgb = fr[0]
    T, Th, Tw = _face_template_from_rgb(rgb)
    if T is None:
        return None, None, None, None
    box = _face_box_from_frames([rgb], T, Tw, Th)
    return T, Tw, Th, box


def box_from_video(path, T, Tw, Th):
    fr, _ = _frames_rgb(path)
    if fr is None:
        return None
    idx = np.linspace(0, len(fr) - 1, min(8, len(fr))).astype(int)
    return _face_box_from_frames([fr[i] for i in idx], T, Tw, Th)


def build_vf(seg_box, ref_box, W, H):
    """→ (vf_string, bordered: bool)"""
    k = (ref_box["width"] / seg_box["width"]) if seg_box["width"] else 1.0
    if k >= 1.0:
        cw = W / k
        ch = H / k
        X = seg_box["cx"] * W - ref_box["cx"] * cw
        Y = seg_box["top"] * H - ref_box["top"] * ch
        X = max(0.0, min(X, W - cw))
        Y = max(0.0, min(Y, H - ch))
        vf = f"crop={cw:.1f}:{ch:.1f}:{X:.1f}:{Y:.1f},scale={W}:{H}"
        return vf, False
    nw = max(1, int(round(W * k)))
    nh = max(1, int(round(H * k)))
    pad_top = max(0, int(ref_box["top"] * H - seg_box["top"] * nh))
    pad_bottom = max(0, H - nh - pad_top)
    pad_x = max(0, (W - nw) // 2)
    vf = f"scale={nw}:{nh},pad={W}:{H}:{pad_x}:{pad_top}:color=black@0"
    return vf, True


def align_one(inp, outp, ref_box, T, Tw, Th):
    wh = _probe(inp)
    if not wh:
        return False, "probe失败"
    W, H, _ = wh
    seg_box = box_from_video(inp, T, Tw, Th)
    if not seg_box:
        return False, "人脸盒量不到"
    vf, bordered = build_vf(seg_box, ref_box, W, H)
    p = subprocess.run([FFMPEG, "-v", "error", "-i", inp, "-vf", vf,
                       "-c:a", "copy", "-y", outp], capture_output=True, text=True)
    if p.returncode != 0:
        return False, (p.stderr or "")[-500:]
    return True, ("bordered" if bordered else "ok")


def main():
    ap = argparse.ArgumentParser(description="把多段口播视频取景对齐到统一基准（人脸模板 NCC）")
    ap.add_argument("segs", nargs="+", help="待对齐的视频")
    ap.add_argument("--ref", help="基准段(mp4)；缺省用第一段")
    ap.add_argument("--out", default="aligned", help="输出目录")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    outdir = Path(a.out)
    outdir.mkdir(parents=True, exist_ok=True)

    ref_path = a.ref or a.segs[0]
    T, Tw, Th, ref_box = ref_template_and_box(ref_path)
    if T is None or ref_box is None:
        print(f"🔴 基准段量不到人脸盒：{ref_path}", file=sys.stderr)
        return 1
    tname = Path(ref_path).name

    rows = []
    for s in a.segs:
        outp = outdir / Path(s).name
        ok, msg = align_one(s, outp, ref_box, T, Tw, Th)
        after = box_from_video(str(outp), T, Tw, Th) if ok else None
        bw = box_from_video(s, T, Tw, Th)
        rows.append({
            "in": s, "out": str(outp), "ok": ok, "msg": msg,
            "before_width": round(bw["width"], 3) if bw else None,
            "after_width": round(after["width"], 3) if after else None,
            "ref_width": round(ref_box["width"], 3),
            "before_top": round(bw["top"], 3) if bw else None,
            "after_top": round(after["top"], 3) if after else None,
            "ref_top": round(ref_box["top"], 3),
            "before_diff%": round((bw["width"] / ref_box["width"] - 1) * 100, 1) if (bw and ref_box["width"]) else None,
            "after_diff%": round((after["width"] / ref_box["width"] - 1) * 100, 1) if (after and ref_box["width"]) else None,
        })

    if a.json:
        print(json.dumps({"target": tname, "rows": rows}, ensure_ascii=False, indent=1))
    else:
        print(f"目标基准：{tname}  脸宽={ref_box['width']:.3f}  头顶留白(top)={ref_box['top']:.3f}")
        for r in rows:
            if not r["ok"]:
                print(f"  {Path(r['in']).name:<14} 🔴 {r['msg']}")
                continue
            bd, ad, bt, at = r["before_diff%"], r["after_diff%"], r["before_top"], r["after_top"]
            print(f"  {Path(r['in']).name:<14} 脸宽差 {bd:+.1f}%→{ad:+.1f}%  "
                  f"头顶留白 {bt}→{at}  {'✅'+r['msg'] if r['msg']!='ok' else '✅'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
