#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
split_audio.py — 把「整条音频」按段落切成每段一个文件（v3.0「按语音朗读」模式配套）

为什么需要它
------------
「按语音朗读」模式下 `<Audio 1>` 就是**最终音轨**（官方 1:1 复用），
嘴型与停顿完全跟音频走 —— 所以：

    每段分镜时长 必须 == 该段音频片段时长

而 H3 一次任务只吃**一条音频**。多段项目（每段一次独立提交）就必须先把整条音频切好，
每段传对应的那一片。手工在剪辑软件里对齐极易出错，本工具自动做：

① 按各段**音节权重**估算切点（= 内容该在哪儿断，只用于消歧）
② 在**音频**里找真实停顿：估算点 ±1.5s 内取最长停顿（逗号停顿 vs 句末停顿，长的更像段界）
③ ±1.5s 内没有 → 扩到 ±4s 取最长停顿并告警；仍没有 → 按估算硬切并告警
④ 切完把每段**实际时长**回写 storyboard（audio.segClips + 各段分镜时长对齐）

> ⚠️ 估算切点**只用于消歧**，落点以音频里的真实停顿为准 ——
> 看板里的段时长可能是人工拉长过的（例如 17 音节写成 8s），拿它当权重会把切点算错。
> 偏移 >1.5s 的切点会明确告警，交付前请**亲听**确认。

用法
----
    # 只预览切点（默认 · 不写任何文件）
    python tools/split_audio.py storyboard.json --audio 口播.wav

    # 真切 + 回写 storyboard（生成 audio/seg1.wav、audio/seg2.wav ...）
    python tools/split_audio.py storyboard.json --audio 口播.wav --write

    # 指定输出目录
    python tools/split_audio.py storyboard.json --audio 口播.wav --out-dir audio --write

退出码
------
0 = 正常；1 = 出错（找不到音频 / 只有 1 段不需要切 / 时长超单任务上限 / 没装 ffmpeg 且格式不支持）
"""

import argparse
import array
import json
import math
import shutil
import subprocess
import sys
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h3_common import find_media_tool                            # noqa: E402


def _safe_unlink(p):
    """删临时分析文件 —— **清理失败绝不允许把切段判成失败**。返回是否删掉。

    与 `h3_common.safe_unlink` / `concat_by_order._safe_unlink` 同源（SKILL 铁律 27）：
    宿主的**批量删除守卫**被触发时，`Path.unlink()` 抛的是 `SystemExit(1)` 而**不是** OSError，
    `missing_ok=True` 只兜 FileNotFoundError、兜不住 SystemExit，而 SystemExit 会**穿透
    一切 `except Exception`**。实测症状：切片都真切完了，却在删临时 wav 这一步整体报错
    （客户把数据放在非工作区盘时更容易撞上）。

    本文件刻意保持**零内部依赖**（它既是算法库、也能独立跑 CLI），所以内联一份同语义实现。
    """
    try:
        Path(p).unlink(missing_ok=True)
        return True
    except (Exception, SystemExit):                            # noqa: BLE001
        return False

WIN = 0.02          # RMS 分析窗口（秒）
SIL_MIN = 0.15      # 静音段最短时长（秒）才算候选切点
SEEK = 1.5          # 第一层搜索半径：估算切点 ±1.5s 内找静音
SEEK2 = 4.0         # 第二层：±4s 内找个最长的静音（偏移大 → 告警，人工确认）
SEG_MAX = 20.0      # 单任务上限（2026-11-25 实测 plus 可跑 522 帧/20.5s）
SIL_DB = -38.0      # 静音判定阈值（dBFS，相对满量程）；自适应会让结论不可复现，故写死


def die(msg):
    print(f"❌ {msg}")
    sys.exit(1)


def zh_chars(line):
    """音节数 = 汉字数 + 阿拉伯数字展开音节（'24' = 二十四 = 3），与 build_board 的 zhChars 对齐"""
    import re
    s = str(line or "")
    n = len(re.findall(r"[\u4e00-\u9fa5]", s))
    for m in re.finditer(r"\d+", s):
        n += max(1, len(m.group(0)))      # 简化：几位数≈几音节（与看板一致）
    return n


# ---------------------------------------------------------------- 读取音频
def to_analysis_wav(path):
    """把任意音频转成「16bit 单声道 wav」用于分析；返回 (临时路径, 是否临时)"""
    p = Path(path)
    if not p.exists():
        die(f"音频文件不存在：{p}")
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as w:
                if w.getsampwidth() == 2:
                    return p, False
        except Exception:
            pass
    ff = find_media_tool("ffmpeg")
    if not ff:
        die(f"{p.name} 不是 16bit wav，且本机没装 ffmpeg —— 无法解码。\n"
            f"   装 ffmpeg 后重试，或先用剪辑软件导出一份 16bit wav。\n"
            f"   （ffmpeg 国内镜像安装见 references/beginner-mode.md）")
    tmp = p.with_name(p.stem + ".__analysis.wav")
    cmd = [ff, "-y", "-v", "error", "-i", str(p), "-ac", "1", "-ar", "16000",
           "-sample_fmt", "s16", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"ffmpeg 解码失败：\n{r.stderr.strip()[:600]}")
    return tmp, True


def to_cut_wav(path):
    """把任意音频转成「16bit 单声道 wav」用于**真切**，但**保留源采样率**。

    🔴 为什么必须与 `to_analysis_wav()` 分开（2026-09-29 实锤）
    ---------------------------------------------------------
    `to_analysis_wav()` 为了分析快，写死 `-ar 16000`。而真切（`plan_cuts.write_segments`）
    曾经复用它 —— 后果：**只要源不是 16bit wav，切出来的段就被静默降采样到 16kHz**。
    实锤（客户「马来太阳能」第01期・clone 模式）：TTS 产出的 `clone.flac` 是 **22050 Hz**，
    切完的 `s1.wav / s2.wav` 却是 **16000 Hz** —— 8–11 kHz 整段丢掉，
    而这正是**所有 clone 模式期的默认路径**（clone 的产出天生是 FLAC）。
    旧「无损回接 sha256 逐字节一致」只在 wav 源上成立；flac 源一律假失败（因为真降质了）。

    做法：**不传 `-ar`** —— ffmpeg 默认输出与输入同采样率（22.05k 进 → 22.05k 出）。
    wav 源（16bit）依旧原样返回，逐字节不变 → 既有 wav 期零影响。
    """
    p = Path(path)
    if not p.exists():
        die(f"音频文件不存在：{p}")
    if p.suffix.lower() == ".wav":
        try:
            with wave.open(str(p), "rb") as w:
                if w.getsampwidth() == 2:
                    return p, False
        except Exception:
            pass
    ff = find_media_tool("ffmpeg")
    if not ff:
        die(f"{p.name} 不是 16bit wav，且本机没装 ffmpeg —— 无法解码。\n"
            f"   装 ffmpeg 后重试，或先用剪辑软件导出一份 16bit wav。\n"
            f"   （ffmpeg 国内镜像安装见 references/beginner-mode.md）")
    tmp = p.with_name(p.stem + ".__cut.wav")
    # ⚠ 不传 -ar：保留源采样率（传了就等于静默降质）
    cmd = [ff, "-y", "-v", "error", "-i", str(p), "-ac", "1",
           "-sample_fmt", "s16", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"ffmpeg 解码失败：\n{r.stderr.strip()[:600]}")
    return tmp, True


def load_pcm(path):
    """返回 (samples array('h'), framerate, 总时长)"""
    with wave.open(str(path), "rb") as w:
        fr = w.getframerate()
        nch = w.getnchannels()
        n = w.getnframes()
        raw = w.readframes(n)
    a = array.array("h")
    a.frombytes(raw)
    if nch > 1:
        a = array.array("h", a[0::nch])        # 取左声道足够做静音检测
    return a, fr, (len(a) / fr if fr else 0.0)


def rms_curve(a, fr):
    """逐 20ms 窗的 RMS（float 0..1）"""
    win = max(1, int(WIN * fr))
    out = []
    for i in range(0, len(a) - win + 1, win):
        seg = a[i:i + win]
        s = 0
        for v in seg:
            s += v * v
        out.append(math.sqrt(s / len(seg)) / 32768.0)
    return out


def silence_runs(rms, fr):
    """静音段（秒区间）列表；阈值固定 -38 dBFS"""
    thr = 10 ** (SIL_DB / 20.0)
    win = max(1, int(WIN * fr))
    runs, st = [], None
    for i, v in enumerate(rms):
        if v < thr:
            if st is None:
                st = i
        else:
            if st is not None:
                runs.append((st, i))
                st = None
    if st is not None:
        runs.append((st, len(rms)))
    need = max(1, int(SIL_MIN / WIN))
    return [(s * WIN, e * WIN) for s, e in runs if (e - s) >= need]


# ---------------------------------------------------------------- 切点计算
def estimate_cuts(weights, total):
    """按权重估算切点时刻（不含 0 与 total）"""
    cuts, acc = [], 0.0
    for w in weights[:-1]:
        acc += w
        cuts.append(acc * total)
    return cuts


def snap_cuts(est, runs, total):
    """把估算切点吸附到音频里的真实停顿。

    分两层，因为「估算点」只用于消歧、**音频里的停顿才是事实**：
      ① ±1.5s 内找 → 取**最长**的那个停顿（逗号停顿 vs 句末停顿，长的更像段界）
      ② ±4s 内找 → 取最长的停顿，但标记 ⚠（偏移大，请人工确认）
      ③ 都没有 → 按估算硬切，标记 ⚠
    返回 (切点列表, 逐条说明)
    """
    cuts, notes = [], []
    used = []
    for t in est:
        def pick(radius):
            best, bestlen = None, -1.0
            for s, e in runs:
                mid = (s + e) / 2
                if abs(mid - t) > radius:
                    continue
                if any(abs(mid - u) < 0.20 for u in used):
                    continue
                if (e - s) > bestlen:
                    best, bestlen = mid, (e - s)
            return best

        hit = pick(SEEK)
        if hit is not None:
            cuts.append(hit)
            used.append(hit)
            notes.append(f"估算 {t:6.2f}s → ✅ 吸附停顿 {hit:6.2f}s（偏移 {hit - t:+.2f}s）")
            continue
        hit = pick(SEEK2)
        if hit is not None:
            cuts.append(hit)
            used.append(hit)
            notes.append(f"估算 {t:6.2f}s → ⚠ 附近 {SEEK}s 内无停顿，扩到 {SEEK2:g}s 取最长停顿 "
                         f"{hit:6.2f}s（偏移 {hit - t:+.2f}s）—— 请**亲听**确认切点位置对不对")
            continue
        cuts.append(t)
        notes.append(f"估算 {t:6.2f}s → ⚠ {SEEK2:g}s 内没有任何停顿，按估算硬切"
                     f"（可能切在话中间，务必亲听确认）")
    return cuts, notes


def write_slice(pcm, fr, t0, t1, dst):
    i0, i1 = max(0, int(t0 * fr)), max(0, int(t1 * fr))
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fr)
        w.writeframes(pcm[i0:i1].tobytes())


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="把整条音频按段落切好（按语音朗读模式配套）")
    ap.add_argument("storyboard", help="storyboard.json 路径")
    ap.add_argument("--audio", required=True, help="整条音频文件（wav / mp3）")
    ap.add_argument("--out-dir", default="audio", help="切片输出目录（默认 audio/）")
    ap.add_argument("--write", action="store_true",
                    help="真的切 + 把 audio.segClips 与各段时长回写 storyboard（默认只预览）")
    ap.add_argument("--force", action="store_true",
                    help="即使只有 1 段也照样走（默认 1 段直接提示「不需要切」）")
    args = ap.parse_args()

    sb_path = Path(args.storyboard)
    if not sb_path.exists():
        die(f"storyboard 不存在：{sb_path}")
    sb = json.loads(sb_path.read_text(encoding="utf-8"))
    segs = sb.get("segments") or []
    _ao = sb.get("audio") if isinstance(sb.get("audio"), dict) else {}
    cur_mode = sb.get("audioMode") or _ao.get("mode") or "full_track"
    if not segs:
        die("storyboard 里没有 segments")

    # 各段音节权重（= 内容该在哪儿断）
    syls = [sum(zh_chars(sh.get("line")) for sh in sg.get("shots", [])) or 1 for sg in segs]
    total_syl = sum(syls)
    weights = [s / total_syl for s in syls]

    if len(segs) == 1 and not args.force:
        print("ℹ 本片只有 1 段 —— 不需要切，直接把整条音频传到 ref_audio_0 即可。")
        print("  （「按语音朗读」模式下 <Audio 1> 就是最终音轨，1:1 复用）")
        return 0

    ana, is_tmp = to_analysis_wav(args.audio)
    pcm, fr, total = load_pcm(ana)
    if total <= 0:
        die("音频时长读出来是 0，文件可能损坏")
    print(f"🎵 音频：{Path(args.audio).name} · {total:.2f}s · {fr}Hz"
          + ("（已用 ffmpeg 解码分析）" if is_tmp else ""))
    if cur_mode == "voice_clone":
        print("⚠ 当前 audioMode = voice_clone（参考音色）—— 该模式下音频是**整条共用的音色样本**，"
              "本身不需要切段。")
        print("  继续切 = 你要走「按语音朗读」（原声 1:1 复用）；--write 会自动把模式改成 full_track。")
    print(f"📐 本片 {len(segs)} 段 · 音节权重 "
          + " / ".join(f"段{sg.get('id')}={w*100:.1f}%" for sg, w in zip(segs, weights)))
    print()

    rms = rms_curve(pcm, fr)
    runs = silence_runs(rms, fr)
    print(f"🔍 检出静音段 {len(runs)} 处（阈值 {SIL_DB:g} dBFS，最短 {SIL_MIN:g}s）")

    est = estimate_cuts(weights, total)
    cuts, notes = snap_cuts(est, runs, total)
    print("✂ 切点：")
    for n in notes:
        print("   " + n)
    print()

    bounds = [0.0] + sorted(cuts) + [total]
    clips = []
    print("📋 切片结果：")
    bad = False
    for i, sg in enumerate(segs):
        t0, t1 = bounds[i], bounds[i + 1]
        d = t1 - t0
        flag = f"❌ 超 {SEG_MAX:g}s 单任务上限" if d > SEG_MAX + 0.05 else ("⚠ <3s 偏短" if d < 3 else "✅")
        if d > SEG_MAX + 0.05:
            bad = True
        print(f"   段{sg.get('id')}  {t0:6.2f}s → {t1:6.2f}s   时长 {d:5.2f}s  {flag}"
              f"   （分镜现为 {sum(float(sh.get('duration') or 0) for sh in sg.get('shots', [])):.1f}s）")
        clips.append({"segment": sg.get("id"), "start": round(t0, 3), "end": round(t1, 3),
                      "duration": round(d, 3)})

    if bad:
        die(f"有段落超过 {SEG_MAX:g}s 上限 —— 本片必须增加段数（拆段）后重切")

    if not args.write:
        print()
        print("ℹ 以上仅为预览，**未写任何文件**。确认无误后加 --write 真切：")
        print(f"   python tools/split_audio.py {args.storyboard} --audio {args.audio} --write")
        if is_tmp:
            _safe_unlink(ana)
        return 0

    # ---- 真切 ----
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, sg in enumerate(segs):
        c = clips[i]
        dst = out_dir / f"seg{sg.get('id')}.wav"
        write_slice(pcm, fr, c["start"], c["end"], dst)
        c["file"] = str(dst.as_posix())
        print(f"   ✍ {dst}  ({dst.stat().st_size / 1024:.0f} KB)")

    # ---- 回写 storyboard：segClips + 各段分镜时长对齐音频 ----
    a = sb.get("audio") if isinstance(sb.get("audio"), dict) else {}
    # 切段只对「按语音朗读」有意义（原声 1:1 复用、每段一条音频）→ 强制切模式
    a["mode"] = "full_track"
    a["file"] = str(Path(args.audio).as_posix())
    a["duration"] = round(total, 3)
    a["segClips"] = clips
    sb["audio"] = a
    sb["audioMode"] = "full_track"
    if isinstance(sb.get("enBlock"), dict):
        sb["enBlock"]["audioMode"] = "full_track"

    for i, sg in enumerate(segs):
        target = clips[i]["duration"]
        shots = sg.get("shots") or []
        ws = [max(zh_chars(sh.get("line")), 1) for sh in shots]
        s = sum(ws)
        for sh, w in zip(shots, ws):
            sh["duration"] = round(max(0.5, target * w / s), 2)
        # 抹平四舍五入误差 → 段总时长精确等于音频片段
        got = sum(float(sh["duration"]) for sh in shots)
        if shots and abs(target - got) >= 0.01:
            mi = max(range(len(shots)), key=lambda k: float(shots[k]["duration"]))
            shots[mi]["duration"] = round(float(shots[mi]["duration"]) + (target - got), 2)

    sb_path.write_text(json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")
    print()
    print(f"✅ 已切 {len(clips)} 段并回写 {sb_path.name}")
    print(f"   audioMode 已设为 full_track（按语音朗读 · 原声 1:1 复用）")
    print(f"   audio.duration = {total:.2f}s · audio.segClips 已登记（含 file / start / end / duration）")
    print(f"   各段分镜时长已按音频片段对齐 → 下一步：")
    print(f"     python tools/build_board.py {args.storyboard} -o board.html")
    if is_tmp:
        _safe_unlink(ana)
    return 0


if __name__ == "__main__":
    sys.exit(main())
