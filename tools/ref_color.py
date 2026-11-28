#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ref_color.py — 把一帧/一张图的色彩统计归一到「参考图」（零第三方依赖）。

为什么需要它（2026-11-19 张艳第01期实测，接力模式）：
  接力模式第 2 段起，首帧 = 上一段成片的末帧。而**上一段末帧本身已经偏了**，
  模型再以它为参考重画 → 偏差**逐代累积**。实测（相对原素材）：

      s1 亮度 −5.9  R/B −0.034
      s2 亮度 −10.6 R/B −0.060
      s3 亮度 −13.8 R/B −0.066
      s4 亮度 −15.2 R/B −0.077
      s5 亮度 −18.7 R/B −0.099      ← 越往后越暗、越冷（蓝相对升高）

  `color_match.py` 只能**事后**把各段拉到**段间中位数** —— 5 段一起偏暗时，
  中位数也偏暗，于是「大家一致地偏暗」，永远回不到原素材色域。

  本工具补的正是**源头那一步**：每代取到末帧后，先把它归一化回**原始形象图**，
  再交给下一段当首帧。这样参考图始终处在原素材色域，误差不再累积。

用法（命令行）：
    python tools/ref_color.py 帧.jpg --ref 形象照.jpg            # 只看能不能对齐（不写文件）
    python tools/ref_color.py 帧.jpg --ref 形象照.jpg -o out.jpg  # 真的写出去

用法（作为模块）：
    from ref_color import normalize_frame
    params = normalize_frame("帧.jpg", "out.jpg", "形象照.jpg")   # 原地归一化

口径与 `color_match.measure()` 一致（320×180、RGB24、sat = mean((max-min)/max)、
v = mean(max)/255），两者可以互相比较，也可以串联使用。
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from h3_common import find_media_tool
except Exception:                                       # 允许独立运行
    def find_media_tool(name):
        import shutil
        return shutil.which(name) or name

W, H = 320, 180


def _ff():
    return find_media_tool("ffmpeg")


def frame_stats(path):
    """读一帧/一图的 (sat%, v%, [R,G,B])；口径与 color_match.measure 完全一致。"""
    r = subprocess.run([_ff(), "-v", "error", "-i", str(path),
                        "-vf", "scale=%d:%d" % (W, H), "-frames:v", "1",
                        "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
    b = r.stdout
    n = len(b) // 3
    if n <= 0:
        raise RuntimeError("读不到画面：%s\n%s" % (path, (r.stderr or b"").decode("utf-8", "replace")[-300:]))
    sr = sg = sb = 0
    sat_sum = 0.0
    v_sum = 0.0
    for i in range(0, n * 3, 3):
        R, G, B = b[i], b[i + 1], b[i + 2]
        sr += R; sg += G; sb += B
        mx = R if R >= G and R >= B else (G if G >= B else B)
        mn = R if R <= G and R <= B else (G if G <= B else B)
        sat_sum += 0.0 if mx == 0 else (mx - mn) / mx
        v_sum += mx / 255.0
    return sat_sum / n * 100.0, v_sum / n * 100.0, [sr / n, sg / n, sb / n]


def _apply(src, dst, g, s):
    """按通道增益 + 饱和度重渲染一帧。"""
    vf = "colorchannelmixer=rr=%.4f:gg=%.4f:bb=%.4f,eq=saturation=%.4f" % (g[0], g[1], g[2], s)
    r = subprocess.run([_ff(), "-y", "-v", "error", "-i", str(src), "-vf", vf,
                        "-frames:v", "1", "-q:v", "1", str(dst)], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError("渲染失败：%s" % (r.stderr or b"").decode("utf-8", "replace")[-300:])


def normalize_frame(src, dst, ref, iters=3, tol=0.9, verbose=False):
    """把 src 的色彩统计闭环拉向 ref；返回最终参数与前后统计。

    ⚠️ **这是「归一化」不是「调色」**：只动整体通道增益与饱和度（
    不碰对比度/曲线），所以不会把画面拉爆，也不会改变明暗结构。
    """
    t_sat, t_v, t_rgb = frame_stats(ref)
    s_sat, s_v, s_rgb = frame_stats(src)
    g = [1.0, 1.0, 1.0]
    s = 1.0
    cur = str(src)
    out = str(dst)
    tmp = out + ".tmp.jpg"
    hist = [(s_sat, s_v, list(s_rgb))]
    for it in range(iters):
        c_sat, c_v, c_rgb = hist[-1]
        # 🔴 2026-11-19：饱和度与通道增益**分开判断**。同一轮里"sat 已到位、rgb 还差"
        #    的情况下如果照旧乘 sat，就会把饱和一路压低（实测 39.6 → 36.2 过冲）。
        d_sat = t_sat - c_sat
        d_rgb = [t_rgb[i] - c_rgb[i] for i in range(3)]
        if abs(d_sat) <= tol and max(abs(x) for x in d_rgb) <= 1.6 and it > 0:
            break
        if abs(d_sat) > tol:
            s = round(s * max(0.85, min(1.15, t_sat / max(c_sat, 1e-6))), 4)
        for i in range(3):
            if abs(d_rgb[i]) > 1.6:
                g[i] = round(g[i] * max(0.88, min(1.12, t_rgb[i] / max(c_rgb[i], 1e-6))), 4)
        # 🔴 2026-11-19 修：**每轮都从原始 src 应用当前累积参数**。
        #    原先写 `_apply(cur, ...)`，而 cur 已经是套过参数的上一轮结果 → 增益被重复叠加
        #    （g²、g³…），迭代测出来过冲、最后一轮又只应用一次 g，结果比原图更暗更偏。
        _apply(src, tmp, g, s)
        cur = tmp
        hist.append(frame_stats(tmp))
        if verbose:
            print("   轮%d sat=%.1f v=%.1f rgb=%.0f/%.0f/%.0f" % ((it + 1,) + hist[-1][:2] + (hist[-1][2][0], hist[-1][2][1], hist[-1][2][2])))
    if cur != out:
        # 用最高质量、按**累积后的最终参数**从原图重出一遍（避免多轮 jpg 反复编码）
        _apply(src, out, g, s)
    # 🔴 2026-11-19：`after` 必须量**最终落盘的那个文件**。原先取 hist[-1]（上一轮中间结果），
    #    而 break 之后参数已经又调整过一次 —— 报出来的数与真实文件对不上，会误判"收敛/没收敛"。
    f_sat, f_v, f_rgb = frame_stats(out)
    return {"gain": g, "sat": s,
            "before": {"sat": round(hist[0][0], 2), "v": round(hist[0][1], 2),
                       "rgb": [round(x, 1) for x in hist[0][2]]},
            "after": {"sat": round(f_sat, 2), "v": round(f_v, 2),
                      "rgb": [round(x, 1) for x in f_rgb]},
            "ref": {"sat": round(t_sat, 2), "v": round(t_v, 2), "rgb": [round(x, 1) for x in t_rgb]}}


def main():
    ap = argparse.ArgumentParser(description="把帧/图的色彩归一到参考图（防接力逐代漂移）")
    ap.add_argument("src")
    ap.add_argument("--ref", required=True, help="参考图：原始形象照")
    ap.add_argument("-o", "--out", default="", help="输出路径；不给则只报告不写文件")
    ap.add_argument("--iters", type=int, default=3)
    ap.add_argument("--tol", type=float, default=0.9)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    out = a.out or a.src + ".normalized.jpg"
    r = normalize_frame(a.src, out, a.ref, iters=a.iters, tol=a.tol, verbose=a.verbose)
    print("参考图  sat=%.1f v=%.1f rgb=%.0f/%.0f/%.0f" % (r["ref"]["sat"], r["ref"]["v"], *r["ref"]["rgb"]))
    print("归一前  sat=%.1f v=%.1f rgb=%.0f/%.0f/%.0f" % (r["before"]["sat"], r["before"]["v"], *r["before"]["rgb"]))
    print("归一后  sat=%.1f v=%.1f rgb=%.0f/%.0f/%.0f" % (r["after"]["sat"], r["after"]["v"], *r["after"]["rgb"]))
    print("参数    gain=%s sat=%.4f" % (r["gain"], r["sat"]))
    if not a.out:
        print("（未给 -o，只报告，已写入临时文件 %s，可删）" % out)


if __name__ == "__main__":
    main()
