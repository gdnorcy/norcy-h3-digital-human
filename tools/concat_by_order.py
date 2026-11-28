#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
concat_by_order.py — 按客户选定顺序合并片段（H3 通用版）

流程
----
⓪ 尾部静音裁剪（可选，`limits=` 或 `--trim-to-audio`）—— 见下方长注释
① 一致性预检（ffprobe 读 分辨率 / 帧率 / 像素格式 / 音频采样率·声道）
② 完全一致 → `concat` demuxer **无损快拼**（秒级，不重编码、不掉画质）
③ 有差异   → 统一转码后拼接（自动上采样/补边，耗时较长但一定成功）
④ 输出永不覆盖：`成片_v1.mp4` → `成片_v2.mp4` …

用法
----
    # 按顺序合并（命令行直接给文件）
    python tools/concat_by_order.py -o 成片.mp4 a.mp4 b.mp4 c.mp4

    # 从 episode 里按「勾选顺序 + 指定版本」合并
    python tools/concat_by_order.py --episode clients/启元科技/episodes/第01期 \\
        --order s1:v1 s2:v1 s3:v2

    # 同上，但逐段裁掉尾部静音（推荐）
    python tools/concat_by_order.py --episode ... --order s1:v1 s2:v1 --trim-to-audio

退出码：0 成功 / 1 失败
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

# 统一转码参数（只在预检发现差异时使用）
V_FALLBACK = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
A_FALLBACK = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]

# ---------------------------------------------------------------- 尾部静音裁剪
#
# 为什么每段尾巴都挂着一截静音？
#   node85 是 `TrimAudioDuration`，只按秒裁音频；成片帧数由
#   `node71 = max(5, round(a*24)) + (5 - (max(5,round(a*24)) % 17)) % 17 + 24` 推算。
#   音轨经 LTX 音频 VAE 往返会被补长（实测 11.26s 音频 → 12.928s 音轨），
#   而 `node65 VHS_VideoCombine` 的 `trim_to_audio=False` 又把视频补到对齐音轨。
#   净效果：**每段尾部固定多出 ~1.85s 纯静音**（实测 12.958s 的片子里，
#   `silencedetect` 证明 11.075s 之后就没声音了，字一个不少全在 11.075s 前）。
#   5 段拼起来 ≈ 9s 死气。
#
# 为什么裁点是「音频真实时长 + 0.15」而不是去猜静音起点？
#   切割计划里的 durationSec 就是喂给 node85 的那个值 = 该段音频的真实时长，
#   是**权威且可复现**的（不像 silencedetect 要挑阈值、还会被呼吸声骗）。
#   +0.15s 是留白余量：实测真话总在 durationSec 之前结束（s1 是 11.075 < 11.26），
#   所以裁完既不丢字，又留下自然的收尾停顿。
#
# 为什么用 `-c copy` 而不是重编码？
#   本流成片的关键帧间隔实测 10.4s（311 帧里只有 2 个 I 帧），但 `-c copy -t`
#   的落点是**帧边界**而非关键帧 —— 6 个目标点实测偏差稳定在 +0.09~0.12s。
#   裁完仍是原编码，可以直接接后面的无损快拼（3 段拼接实测 34.563s 正常、
#   抽帧无花屏、音视频同步 20ms 内）。而重编码一段要 30-40s、五段 2-3 分钟 ——
#   看板的 `/api/merge` 是**同步 HTTP 请求**，那个时长浏览器直接超时。
TAIL_PAD = 0.15          # 裁点 = 该段音频真实时长 + 这个余量（秒）
TRIM_MIN_GAIN = 0.20     # 裁完省不到这么多秒就不裁（白折腾还多一次转存）
TRIM_DIR = ".trim_tmp"   # 临时片段目录（拼完即删）


def die(msg):
    print(f"❌ {msg}")
    sys.exit(1)


def _safe_unlink(p):
    """删临时文件 —— **清理失败绝不允许挡住出片**。

    🔴 2026-09-18 实测事故：宿主对 Python 子进程注入了**批量删除守卫**（per-turn 删除
       计数超阈值后拦截），被拦时 `Path.unlink()` 抛的是 **`SystemExit(1)`** 而不是
       OSError。`concat()` 里 `tmp.unlink()` 就写在 ffmpeg 拼完之后的**下一行** ——
       于是「成片已经生成了（100 MB 躺在 videos/ 里）」，进程却在清 `成片_v2.list.txt`
       这一步被 SystemExit 打死：`SystemExit` 穿透一切 `except Exception`，最后被
       `do_merge()` 的 `except SystemExit` 接住 → `str(SystemExit(1))` == `"1"`
       → 路由 500、`merge.status = failed`、错误串只有一个莫名其妙的 **"1"**。

    教训：临时清单/临时片段目录**本来就可有可无**，删不掉最多留个垃圾文件，
    绝不能让它升级成「合并失败」。`missing_ok=True` 只兜 FileNotFoundError，
    兜不住 SystemExit —— 所以这里显式吞 (Exception, SystemExit)。
    （不吞 KeyboardInterrupt：那是用户在按 Ctrl-C，得让他停下来。）
    """
    try:
        Path(p).unlink(missing_ok=True)
        return True
    except (Exception, SystemExit):                            # noqa: BLE001
        return False


def _safe_rmtree(d):
    """删临时目录。同 `_safe_unlink`：删不掉就留着，别把出片搞挂。

    ⚠️ 不能只靠 `shutil.rmtree(ignore_errors=True)` —— 它内部只吞 OSError，
       守卫抛的 SystemExit 照样会穿出去。
    """
    try:
        shutil.rmtree(d, ignore_errors=True)
        return not Path(d).exists()
    except (Exception, SystemExit):                            # noqa: BLE001
        return False


def ff(name):
    p = shutil.which(name)
    if not p:
        # 常见安装位置兜底
        for c in (rf"C:\Program Files\ffmpeg\bin\{name}.exe",
                  rf"C:\ffmpeg\bin\{name}.exe",
                  rf"C:\Users\{Path.home().name}\.workbuddy\binaries\ffmpeg\bin\{name}.exe"):
            if Path(c).exists():
                return c
    if not p:
        die(f"找不到 {name} —— 合并必须装 ffmpeg。\n"
            f"   装法见 references/beginner-mode.md『环境准备』，或用 启动看板.bat 里的自动安装。")
    return p


def probe(path: Path) -> dict:
    """读流信息；失败返回 {}"""
    cmd = [ff("ffprobe"), "-v", "error", "-print_format", "json",
           "-show_streams", "-show_format", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return {}
    try:
        return json.loads(r.stdout or "{}")
    except Exception:                                        # noqa: BLE001
        return {}


def sig(info: dict) -> dict:
    """提取用于一致性比对的指纹"""
    out = {"v": None, "fps": None, "pix": None, "ar": None, "ac": None, "dur": 0.0}
    for s in info.get("streams") or []:
        if s.get("codec_type") == "video" and out["v"] is None:
            out["v"] = f"{s.get('width')}x{s.get('height')}"
            out["fps"] = s.get("r_frame_rate") or s.get("avg_frame_rate")
            out["pix"] = s.get("pix_fmt")
        if s.get("codec_type") == "audio" and out["ar"] is None:
            out["ar"] = str(s.get("sample_rate") or "")
            out["ac"] = str(s.get("channels") or "")
    try:
        out["dur"] = float((info.get("format") or {}).get("duration") or 0)
    except Exception:                                        # noqa: BLE001
        pass
    return out


def pick_output(out_dir: Path, stem="成片") -> Path:
    """永不覆盖：成片_v1.mp4 / _v2 …"""
    i = 1
    while True:
        p = out_dir / f"{stem}_v{i}.mp4"
        if not p.exists():
            return p
        i += 1


def _dur(p: Path) -> float:
    """容器时长；读不到返回 0"""
    try:
        return float((probe(p).get("format") or {}).get("duration") or 0)
    except Exception:                                        # noqa: BLE001
        return 0.0


def trim_segments(files, limits, workdir: Path, quiet=False):
    """逐段把尾部静音裁掉（`-c copy`，不重编码）。

    limits[i] = 第 i 段的音频真实时长（秒）。None / ≤0 → 该段不裁。
    返回 (文件列表, 裁切记录列表)。记录形如
        {"file": "s1_v1.mp4", "before": 12.958, "target": 11.41,
         "after": 11.5, "skipped": None}

    任何一段裁失败都**沿用原片**继续合并 —— 宁可多留静音，也不能因为裁不动就不出片。
    """
    workdir.mkdir(parents=True, exist_ok=True)
    out_files, recs = [], []
    for i, (f, lim) in enumerate(zip([Path(x) for x in files], list(limits or []))):
        rec = {"file": f.name, "before": round(_dur(f), 3), "target": None,
               "after": None, "skipped": None}
        if not lim or lim <= 0:
            rec["skipped"] = "没有音频时长基准"
            out_files.append(f)
            recs.append(rec)
            continue

        target = round(float(lim) + TAIL_PAD, 3)
        rec["target"] = target
        gain = rec["before"] - target
        if rec["before"] <= 0:
            rec["skipped"] = "读不到成片时长"
            out_files.append(f)
            recs.append(rec)
            continue
        if gain < TRIM_MIN_GAIN:
            rec["skipped"] = f"成片只有 {rec['before']:.2f}s，裁不出东西"
            out_files.append(f)
            recs.append(rec)
            continue

        dst = workdir / f"{i:02d}_{f.stem}_trim{f.suffix}"
        _safe_unlink(dst)                                    # 清残留失败不许挡住裁剪
        cmd = [ff("ffmpeg"), "-y", "-v", "error", "-i", str(f), "-t", f"{target:.3f}",
               "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
               "-movflags", "+faststart", str(dst)]
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        after = _dur(dst) if r.returncode == 0 and dst.exists() else 0.0
        if after > 0.05:
            rec["after"] = round(after, 3)
            out_files.append(dst)
            if not quiet:
                print(f"   ✂ {f.name:<24} {rec['before']:.2f}s → {after:.2f}s"
                      f"　（省 {rec['before'] - after:.2f}s）")
        else:
            rec["skipped"] = "裁切失败，沿用原片：" + (r.stderr or "").strip()[:90]
            out_files.append(f)
            _safe_unlink(dst)                                # 半成品删不掉就留着
            if not quiet:
                print(f"   ⚠ {f.name} 裁切失败 → 沿用原片")
        recs.append(rec)
    return out_files, recs


def limits_from_episode(base: Path, order):
    """按 order 顺序，从 episode.json 的切割计划里取每段的音频真实时长。

    base  = episode 目录；order = ["s1:v1", "s2", ...] 或 [{"shotId":..,"vid":..}, ..]
    返回与 order 等长的列表（取不到的位置是 None → 那段不裁）。
    """
    segs = []
    try:
        ep = json.loads((base / "episode.json").read_text(encoding="utf-8"))
        plan = (ep.get("cuts") or {}).get("plan") or {}
        segs = plan.get("segments") or []
    except Exception:                                        # noqa: BLE001
        return []
    if not isinstance(segs, list) or not segs:
        return []
    m = {}
    for s in segs:
        if isinstance(s, dict) and s.get("id"):
            try:
                m[str(s["id"])] = float(s.get("durationSec") or 0) or None
            except (TypeError, ValueError):
                m[str(s["id"])] = None
    out = []
    for it in order:
        sid = it.get("shotId") if isinstance(it, dict) else str(it).partition(":")[0]
        out.append(m.get(str(sid)))
    return out


def concat(files, out: Path, quiet=False, progress=None, limits=None, stats=None):
    """把 files 按顺序拼成 out。

    limits : 与 files 等长的「音频真实时长」列表；给了就逐段裁掉尾部静音
    stats  : 可选的 dict，函数往里写 {"trim": [...], "reencoded": bool}
    返回 (输出路径, 是否重编码)
    """
    files = [Path(f) for f in files]
    for f in files:
        if not f.exists():
            die(f"片段不存在：{f}")
    out.parent.mkdir(parents=True, exist_ok=True)

    trim_recs, tmpdir = [], None
    if limits and len(limits) == len(files) and any(limits):
        if not quiet:
            print(f"✂ 尾部静音裁剪（裁点 = 该段音频真实时长 + {TAIL_PAD:g}s）")
        tmpdir = out.parent / TRIM_DIR
        try:
            files, trim_recs = trim_segments(files, limits, tmpdir, quiet=quiet)
        except Exception as ex:                              # noqa: BLE001
            # 裁切环节整体炸了也不能挡住出片 —— 退回原片
            if not quiet:
                print(f"   ⚠ 裁剪环节异常（{type(ex).__name__}: {ex}）→ 全部沿用原片")
            files = [Path(f) for f in files if Path(f).exists()] or files
            trim_recs = []
        saved = sum(r["before"] - r["after"] for r in trim_recs if r.get("after"))
        if not quiet and saved > 0:
            print(f"   → 共省下 {saved:.2f}s 死气")
        if not quiet:
            print()

    infos = [probe(f) for f in files]
    sigs = [sig(i) for i in infos]
    keys = ("v", "fps", "pix", "ar", "ac")
    same = all(all(s[k] == sigs[0][k] for k in keys) for s in sigs)
    if not quiet:
        print(f"🔎 一致性预检（{len(files)} 条）：")
        for f, s in zip(files, sigs):
            print(f"   {f.name:<26} {s['v'] or '?':<12} {str(s['fps'] or '?'):<9} "
                  f"{s['pix'] or '?':<11} 音 {s['ar'] or '?'}Hz/{s['ac'] or '?'}ch  "
                  f"{s['dur']:.2f}s")
        print(f"   → {'✅ 完全一致，走无损快拼' if same else '⚠ 存在差异，将自动统一转码'}")

    if progress:
        progress("precheck done, reencode" if not same else "precheck done, fast copy")

    def _finish(path, reenc):
        if stats is not None:
            stats["trim"] = trim_recs
            stats["reencoded"] = bool(reenc)
        if tmpdir is not None:
            _safe_rmtree(tmpdir)                             # 🔴 不许让清理失败把成功判成失败
        return path, reenc

    tmp = out.with_suffix(".list.txt")
    if same:
        # 无损快拼
        lines = []
        for f in files:
            p = str(f.resolve()).replace("\\", "/").replace("'", r"'\''")
            lines.append(f"file '{p}'")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cmd = [ff("ffmpeg"), "-y", "-v", "error", "-f", "concat", "-safe", "0",
               "-i", str(tmp), "-c", "copy", "-movflags", "+faststart", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        # 🔴 2026-09-18 事故原点就是这一行：成片已生成（100MB 已在 videos/ 里），
        #    却在清这个临时清单时被 SystemExit 打死 → 整次合并被判 failed、错误串是 "1"。
        _safe_unlink(tmp)
        if r.returncode != 0:
            if not quiet:
                print(f"   ⚠ 快拼失败（{r.stderr.strip()[:200]}）→ 改用转码拼接")
            same = False
        else:
            return _finish(out, False)

    # 转码拼接：concat filter **要求所有输入的 分辨率/帧率/声道 一致**，
    # 所以必须先把每条各自归一化（scale+pad+setsar+fps / aresample+aformat）再拼。
    # 不归一化会直接报 `Could not open encoder before EOF / return code -22`。
    args = [ff("ffmpeg"), "-y", "-v", "error"]
    for f in files:
        args += ["-i", str(f)]
    n = len(files)
    tgt = sigs[0]["v"] or "720x1280"
    if "x" not in tgt:
        tgt = "720x1280"
    w, h = tgt.split("x")
    fps = sigs[0]["fps"] or "24"
    ar = sigs[0]["ar"] or "48000"
    pre = []
    for i in range(n):
        pre.append(
            f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}[v{i}]")
        pre.append(
            f"[{i}:a]aresample={ar},aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
    chain = ";".join(pre) + ";" + "".join(f"[v{i}][a{i}]" for i in range(n)) + \
            f"concat=n={n}:v=1:a=1[v][a]"
    args += ["-filter_complex", chain, "-map", "[v]", "-map", "[a]"]
    args += V_FALLBACK + A_FALLBACK + ["-movflags", "+faststart", str(out)]
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    _safe_unlink(tmp)
    if r.returncode != 0:
        if tmpdir is not None:
            _safe_rmtree(tmpdir)
        die(f"合并失败：\n{(r.stderr or '').strip()[:900]}")
    return _finish(out, True)


def main():
    ap = argparse.ArgumentParser(description="按顺序合并视频片段（无损优先）")
    ap.add_argument("files", nargs="*", help="按顺序给出的片段文件")
    ap.add_argument("-o", "--out", help="输出文件（缺省自动 成片_vN.mp4）")
    ap.add_argument("--episode", help="从 episode.json 的目录按 --order 合并")
    ap.add_argument("--order", nargs="*", default=[], metavar="SHOT:VID",
                    help="与 --episode 配合，如 s1:v2 s2:v1（顺序即合并顺序）")
    ap.add_argument("--trim-to-audio", action="store_true",
                    help=f"合并前逐段裁掉尾部静音（裁点 = 该段音频真实时长 + {TAIL_PAD:g}s，"
                         f"`-c copy` 不重编码）。H3 每段尾部固定多 ~1.85s 静音，"
                         f"不裁的话多段拼起来会有明显死气")
    ap.add_argument("--no-trim", action="store_true",
                    help="即使有切割计划也不裁（想保留原样时用）")
    args = ap.parse_args()

    files = list(args.files)
    out = Path(args.out) if args.out else None
    limits = None

    if args.episode:
        base = Path(args.episode)
        if base.name.endswith(".json"):
            base = base.parent
        if not args.order:
            die("用 --episode 时必须给 --order（如 --order s1:v1 s2:v1）")
        for item in args.order:
            shot, _, vid = item.partition(":")
            cands = sorted((base / "videos").glob(f"{shot}_{vid}.*")) if vid else \
                    sorted((base / "videos").glob(f"{shot}_*.*"))
            cands = [c for c in cands if c.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")]
            if not cands:
                die(f"找不到 {item} 对应的视频（{base / 'videos'}）")
            files.append(str(cands[-1]))
        if out is None:
            # 🔴 成片必须落在 `videos/` —— 看板只扫 `videos/`（`h3_studio.do_merge()`
            #    用的就是 `pick_output(base / "videos")`）。2026-09-18 实测：
            #    这里原先是 `pick_output(base)`（= episode **根目录**）→ CLI 合并出来的
            #    成片**看板根本看不见**，而且会在根目录再堆一份和 `videos/` 里那个
            #    **字节完全相同**的冗余（实测 md5 一致 `9fb4adf1…`，白占 96MB×2）。
            vdir = base / "videos"
            vdir.mkdir(parents=True, exist_ok=True)
            out = pick_output(vdir)
        # 裁尾：按切割计划里的音频真实时长算裁点
        if args.trim_to_audio and not args.no_trim:
            limits = limits_from_episode(base, args.order)
            if not limits or not any(limits):
                print("⚠ 这个期里读不到切割计划（cuts.plan.segments）→ 本次不裁尾")
                limits = None
        # 记录到 episode（供看板显示）
        try:
            ep = json.loads((base / "episode.json").read_text(encoding="utf-8"))
            ep.setdefault("merge", {})
            ep["merge"]["lastOrder"] = args.order
            ep["merge"]["output"] = out.name
            (base / "episode.json").write_text(
                json.dumps(ep, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
    else:
        if len(files) < 2 and not args.out:
            die("至少给 2 个片段（或用 --episode --order）")
        if out is None:
            out = pick_output(Path.cwd())
        if args.trim_to_audio and not args.no_trim:
            die("--trim-to-audio 需要 --episode 才知道每段的音频真实时长\n"
                "   （只给文件名的话，请自己用 -t 裁好再合）")

    print("=" * 74)
    print(f"合并 · {len(files)} 条 → {out}")
    print("=" * 74)
    stats = {}
    res, reencoded = concat(files, out, limits=limits, stats=stats)
    sz = res.stat().st_size / 1024 / 1024
    total = _dur(res)
    print()
    trims = stats.get("trim") or []
    done = [r for r in trims if r.get("after")]
    if done:
        saved = sum(r["before"] - r["after"] for r in done)
        print(f"✂ 已裁尾 {len(done)} 段，共省下 {saved:.2f}s 死气（真话一个字没动）")
    print(f"✅ 完成：{res}")
    print(f"   {'（已统一转码）' if reencoded else '（无损快拼，画质零损失）'} · "
          f"{sz:.1f} MB · {total:.2f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
