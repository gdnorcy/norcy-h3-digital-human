#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_frames.py — 出片后抽帧自检（防「烧进画面的字幕」/ 防「背景漂移」）

为什么需要这个工具
------------------
`references/self-check-checklist.md` §2.5「画面纯净（防字幕）」是**必检项**，
但本技能以前**没有任何抽帧自检脚本** → 2026-09-18 首跑，s2_v1 的烧入字幕和
s2_v2 的背景漂移都是**用户先发现**的，不是流程发现的。本工具补上这一环。

两个信号（都经过真片验证，未验证的一律不塞进来）
----------------------------------------------
① **字幕**：底部字幕带的**边缘密度时序波动**。
   烧进画面的字幕会随台词逐句变化 —— 出现/消失/换行会让该带的笔画数跟着跳。
   实测（`clients/NORCY/episodes/第01期-我和AI谁是牛马`，6 个成片）：
   ```
   s2_v1（有字幕）  均值 10.1 · 采样点 7~13  → 波动 6   ← 报警
   其余 5 段（干净） 均值 6.0~7.6 · 波动 0~1            ← 不报警
   ```
   ⚠️ 曾经想用「字幕带**纵向行剖面**峰值比」做第二信号，**实测无效**
   （干净的 s2_v2 比值 2.09 反而高于有字幕的 s2_v1 的 1.70）→ 已弃用，别再加回来。

② **背景**：画面上部背景区的**平均灰度**，与形象照对比。
   实测：形象照 57；s2_v1=74（对）· 其余 v1 段 51~85（同一房间）
   · **s2_v2=130（+73，崩成明亮白房间）**。
   ⚠️ 该指标受**机位远近**影响（s1 机位更远、露出背景更多 → 读数偏高），
      所以它只是**可疑度提示器**，不是判定器 —— 最终必须看导出的抽帧拼图。

用法
----
    # 单条
    python tools/check_frames.py 视频.mp4 --ref 形象照.jpg

    # 整期（自动从 episode.json 取形象照与各镜视频）
    python tools/check_frames.py --episode clients/NORCY/episodes/第01期
    python tools/check_frames.py --episode <期目录> --shot s2      # 只看 s2 的全部版本

    # 顺便导出抽帧拼图（人工一眼确认；不指定就不导）
    python tools/check_frames.py --episode <期目录> --sheet-dir <期目录>/qc

退出码：0 没发现可疑 / 1 有可疑 / 2 参数或文件错误
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from concat_by_order import ff, probe                       # noqa: E402

# ---------------- 阈值（都来自实测，别凭感觉改） ----------------
SAMPLES = 14                 # 采样帧数
BAND_Y_FRAC = 0.81           # 字幕带起点 = 画面高度的 81%（实测字幕落在 880~920 / 1088）
BAND_H_FRAC = 0.155          # 字幕带高度 ≈ 17%（够包住 1~2 行字幕 + 动效）
GRID = (96, 8)               # 降采样网格；scale 到 1:1 精度不够（8 位截断），必须留格子再求均值

SUB_SPREAD_WARN = 3.0        # 字幕带边缘密度的时序波动 ≥ 此值 → 可疑（实测：坏 6 / 好 ≤1）
BG_DELTA_WARN = 35.0         # 上部背景灰度 vs 形象照的偏差 ≥ 此值 → 可疑（实测：坏 +73 / 好 ≤+29）
MIN_VALID_SEC = 1.2          # 短于这个长度就不采样了


def _raw(cmd):
    return subprocess.run(cmd, capture_output=True).stdout or b""


def _dim(video):
    """(宽, 高, 时长)；读不到返回 None"""
    info = probe(Path(video))
    if not info:
        return None
    v = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"), None)
    if not v:
        return None
    try:
        dur = float((info.get("format") or {}).get("duration")
                    or v.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if not (w and h):
        return None
    return w, h, dur


def _grid_mean(src, t, vf, cols=None, rows=None):
    """把一帧按 vf 处理后降采样到 cols×rows，返回像素均值（0~255）。

    ⚠️ **绝不能写成 `scale=1:1` 后取那个字节**：边缘/细节很稀疏时，8 位缩放阶段
       就把均值截断成 0 了（踩过：6 个片子读数全 0，白测一轮）。必须留格子再求均值。
    ⚠️ `t=None` = **不 seek**。单帧图（jpg/png）走 image2 解复用器，`-ss 0` 在输入前
       会直接空跑（实测 rc=0 但输出 0 字节）→ 形象照基准就是这么读不出来的。
    """
    cols = cols or GRID[0]
    rows = rows or GRID[1]
    cmd = [ff("ffmpeg"), "-v", "error"]
    if t is not None:
        cmd += ["-ss", str(t)]
    cmd += ["-i", str(src), "-frames:v", "1", "-vf", vf,
            "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    d = _raw(cmd)
    if len(d) < cols * rows:
        return None
    return sum(d) / len(d)


def band_density(video, t, w, h, y_frac=BAND_Y_FRAC, h_frac=BAND_H_FRAC):
    """某一时刻「底部字幕带」的边缘密度（0~255，越大＝笔画越多）。"""
    cy, ch = int(h * y_frac), max(8, int(h * h_frac))
    cols, rows = GRID
    return _grid_mean(video, t,
                      f"crop={w}:{ch}:0:{cy},edgedetect=low=0.05:high=0.2,"
                      f"scale={cols}:{rows}", cols, rows)


def upper_luma(video, t, w, h, y_frac=0.018, h_frac=0.156):
    """某一时刻「上部背景区」的平均灰度（0~255）。

    取画面顶部一条（默认 y≈2%~17%）：人物躯干在中间，这条基本只有墙/书架/灯/招牌。
    """
    cy, ch = int(h * y_frac), max(8, int(h * h_frac))
    cols, rows = GRID
    return _grid_mean(video, t, f"crop={w}:{ch}:0:{cy},scale={cols}:{rows}", cols, rows)


def _stats(vals):
    v = sorted(x for x in vals if x is not None)
    if not v:
        return {}
    n = len(v)
    return {
        "n": n, "mean": round(sum(v) / n, 2), "min": round(v[0], 2),
        "max": round(v[-1], 2), "median": round(v[n // 2], 2),
        "spread": round(v[-1] - v[0], 2),
    }


def check_video(video, ref_luma=None, samples=SAMPLES, quiet=False):
    """抽帧自检单条视频 → 报告 dict（同时是个"可疑度提示器"，不是判定器）"""
    video = Path(video)
    rep = {"video": video.name, "path": str(video), "verdict": "ok", "reasons": []}
    if not video.exists():
        rep.update(verdict="error", reasons=["视频不存在"])
        return rep
    dim = _dim(video)
    if not dim:
        rep.update(verdict="error", reasons=["ffprobe 读不出视频信息"])
        return rep
    w, h, dur = dim
    rep["size"] = f"{w}x{h}"
    rep["durationSec"] = round(dur, 3)
    if dur < MIN_VALID_SEC:
        rep.update(verdict="error", reasons=[f"视频太短（{dur:.2f}s）无法抽帧"])
        return rep

    # 采样点均匀铺在内侧，避开首尾各 5%（首帧黑场 / 尾帧补静音）
    lo, hi = dur * 0.05, dur * 0.95
    step = (hi - lo) / max(1, samples - 1)
    ts = [round(lo + i * step, 3) for i in range(samples)]

    sub_vals = [band_density(video, t, w, h) for t in ts]
    bg_vals = [upper_luma(video, t, w, h) for t in ts]
    rep["sub"] = _stats(sub_vals)
    rep["sub"]["values"] = [None if x is None else round(x, 1) for x in sub_vals]
    rep["bg"] = _stats(bg_vals)

    if rep["sub"]:
        rep["sub"]["suspect"] = rep["sub"]["spread"] >= SUB_SPREAD_WARN
        if rep["sub"]["suspect"]:
            rep["verdict"] = "suspect"
            rep["reasons"].append(
                f"字幕带边缘密度波动 {rep['sub']['spread']:.1f}（阈值 {SUB_SPREAD_WARN:g}）"
                f" → 疑似烧入字幕，请看抽帧拼图确认")

    if ref_luma is not None and rep["bg"]:
        d = rep["bg"]["mean"] - ref_luma
        rep["bg"].update(ref=round(ref_luma, 2), delta=round(d, 2))
        rep["bg"]["suspect"] = abs(d) >= BG_DELTA_WARN
        if rep["bg"]["suspect"]:
            rep["verdict"] = "suspect"
            rep["reasons"].append(
                f"上部背景灰度 {rep['bg']['mean']:.0f} vs 形象照 {ref_luma:.0f}"
                f"（差 {d:+.0f}，阈值 ±{BG_DELTA_WARN:g}）→ 疑似背景漂移")
    if not rep["reasons"]:
        rep["reasons"].append("没发现可疑（字幕带稳定、背景与形象照一致）")

    if not quiet:
        _print_report(rep)
    return rep


def ref_luma_of(image, samples=3):
    """形象照的上部背景灰度基准（用来和成片比）

    ⚠️ 单帧图**不能 seek**（image2 解复用器上 `-ss 0` 会空跑）→ 传 `t=None`。
    """
    p = Path(image)
    if not p.exists():
        return None
    dim = _dim(p)
    if not dim:
        return None
    w, h, _ = dim
    vals = [upper_luma(p, None, w, h) for _ in range(samples)]
    s = _stats(vals)
    return s.get("mean")


def _print_report(rep):
    mark = {"ok": "✅", "suspect": "⚠ ", "error": "❌"}.get(rep["verdict"], "?")
    print(f"{mark} {rep['video']}  {rep.get('size', '')} · {rep.get('durationSec', '')}s")
    if rep.get("sub"):
        s = rep["sub"]
        print(f"     字幕带边缘密度 均值 {s['mean']:.1f} · 波动 {s['spread']:.1f}"
              f"（点值 {' '.join(str(int(v)) for v in s.get('values', []) if v is not None)}）")
    if rep.get("bg"):
        b = rep["bg"]
        extra = (f" · vs 形象照 {b['ref']:.0f}（差 {b['delta']:+.0f}）"
                 if b.get("ref") is not None else "")
        print(f"     上部背景灰度 均值 {b['mean']:.1f}{extra}")
    for r in rep["reasons"]:
        print(f"     → {r}")


def make_sheet(video, out, samples=8):
    """把底部字幕带按时间竖排成一张拼图（人工一眼看有没有字幕）"""
    video, out = Path(video), Path(out)
    dim = _dim(video)
    if not dim:
        return None
    w, h, dur = dim
    cy, ch = int(h * BAND_Y_FRAC), max(16, int(h * BAND_H_FRAC))
    fps = max(0.2, samples / max(dur, 0.1))
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ff("ffmpeg"), "-v", "error", "-y", "-i", str(video),
           "-vf", f"fps={fps:.4f},crop={w}:{ch}:0:{cy},scale=900:-1,tile=1x{samples}",
           str(out)]
    subprocess.run(cmd, capture_output=True)
    return out if out.exists() else None


# ---------------- 整期 ----------------
def check_episode(ep_dir, only_shot=None, sheet_dir=None, quiet=False):
    from h3_common import load_json

    ep_dir = Path(ep_dir)
    ej = ep_dir / "episode.json"
    ep = load_json(ej, {}) if ej.exists() else {}
    ref_img = ""
    host = (ep.get("images") or {}).get("host") or ep.get("hostImage") or ""
    if host:
        for cand in (ep_dir / host, ep_dir.parent / host, ep_dir.parent.parent / host):
            if cand.exists():
                ref_img = str(cand)
                break
    ref = ref_luma_of(ref_img) if ref_img else None
    if not quiet:
        print("=" * 74)
        print(f"抽帧自检 · {ep.get('episode') or ep_dir.name}")
        print(f"  基准形象照：{Path(ref_img).name if ref_img else '（没找到，跳过背景比对）'}"
              + (f" · 上部背景灰度 {ref:.1f}" if ref is not None else ""))
        print("=" * 74)

    vids = sorted((ep_dir / "videos").glob("*.mp4"))
    vids = [v for v in vids if not v.name.startswith("成片")]
    if only_shot:
        vids = [v for v in vids if v.name.startswith(f"{only_shot}_")]
    if not vids:
        if not quiet:
            print("× 没找到要检查的视频（videos/*.mp4）")
        return []

    reps = []
    for v in vids:
        r = check_video(v, ref_luma=ref, quiet=quiet)
        if sheet_dir:
            s = make_sheet(v, Path(sheet_dir) / f"{v.stem}_band.jpg")
            if s:
                r["sheet"] = str(s)
                if not quiet:
                    print(f"     📷 抽帧拼图 → {s}")
        reps.append(r)

    bad = [r for r in reps if r["verdict"] != "ok"]
    if not quiet:
        print()
        print("-" * 74)
        print(f"结论：{len(reps)} 条里 {len(bad)} 条可疑")
        for r in bad:
            print(f"  ⚠ {r['video']}：" + "；".join(r["reasons"]))
        if not bad:
            print("  ✅ 全部干净")
    return reps


def main():
    ap = argparse.ArgumentParser(description="出片后抽帧自检（防字幕 / 防背景漂移）")
    ap.add_argument("video", nargs="?", help="待检视频")
    ap.add_argument("--ref", help="基准形象照（算上部背景灰度基准）")
    ap.add_argument("--episode", help="期目录：自动查该期全部 videos/*.mp4")
    ap.add_argument("--shot", help="只查某镜（如 s2）的全部版本")
    ap.add_argument("--samples", type=int, default=SAMPLES, help=f"采样帧数（默认 {SAMPLES}）")
    ap.add_argument("--sheet-dir", help="导出抽帧拼图到这个目录")
    ap.add_argument("--json", help="把报告写到这个 json")
    a = ap.parse_args()

    if a.episode:
        reps = check_episode(a.episode, only_shot=a.shot,
                             sheet_dir=a.sheet_dir or (Path(a.episode) / "qc"))
        if a.json:
            Path(a.json).write_text(json.dumps(reps, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
            print(f"\n报告已写：{a.json}")
        return 1 if any(r["verdict"] != "ok" for r in reps) else 0

    if not a.video:
        ap.error("要么给 video 位置参数，要么用 --episode")
    ref = ref_luma_of(a.ref) if a.ref else None
    r = check_video(a.video, ref_luma=ref, samples=a.samples)
    if a.sheet_dir:
        r["sheet"] = str(make_sheet(a.video, Path(a.sheet_dir) / "band.jpg"))
    if a.json:
        Path(a.json).write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if r["verdict"] != "ok" else 0


if __name__ == "__main__":
    sys.exit(main())
