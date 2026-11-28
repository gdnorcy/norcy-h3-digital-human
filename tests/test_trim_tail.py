#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_trim_tail.py — 尾部静音裁剪回归（H3 通用版）

盯什么
------
H3 出片时视频轨会被补到与「被音频 VAE 拉长过的音轨」等长，于是**每段尾部固定
多出 ~1.85s 纯静音**（实测 s1：成片 12.958s，真话 11.075s 就讲完了）。
5 段拼起来 ≈ 9s 死气，观感很拖。

这个套件保护 concat_by_order 的 `limits=` / `trim_segments()` / `--trim-to-audio`：

  ① 真能裁   —— 造「3s 有声 + 1.5s 静音」的片，裁点 3.15 → 落点应在帧边界附近
  ② 不丢话   —— 裁完 2.2~2.9s（真话尾巴）RMS 必须还在，3.6s 之后才是静音
  ③ 不乱裁   —— 成片本来就短 / 没给基准 / limits 长度不符 → 一律沿用原片
  ④ 裁不动能降级 —— 坏文件不能被裁切环节带崩，宁可多留静音也要出片
  ⑤ 端到端   —— concat(limits=) 无损快拼 + stats 回填 + 临时目录清理
  ⑥ 向后兼容 —— 不给 limits 时行为与以前完全一致（不建临时目录、照样快拼）
  ⑦ 期里取基准 —— limits_from_episode 按 order 顺序对上 segments[].durationSec

⚠️ 全程零成本：本地 ffmpeg 造片 + 拼接，不联网、不提交任何生成任务。
"""

import array
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
sys.path.insert(0, str(SKILL / "tools"))

import concat_by_order as CC                                        # noqa: E402

PASS = FAIL = 0


def ck(ok, msg):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {msg}")
    else:
        FAIL += 1
        print(f"  ❌ {msg}")


def head(t):
    print()
    print(t)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- 环境探测
try:
    FF = CC.ff("ffmpeg")
    FP = CC.ff("ffprobe")
except SystemExit:
    print("⚠ 找不到 ffmpeg/ffprobe → 跳过（合并功能依赖它）")
    print("RESULT: ALL OK — 0 项（环境缺 ffmpeg，本套件跳过）")
    sys.exit(0)

T = Path(tempfile.mkdtemp(prefix="h3trim_"))
TALK, TAIL = 3.0, 1.5
SRC = T / "fake_s1_v1.mp4"


def dur(p):
    return CC._dur(Path(p))


def rms_at(p, t0, t1):
    """抽 [t0,t1] 区间的单声道 wav 算 RMS（用来证明「话还在」）"""
    w = T / "_probe.wav"
    if w.exists():
        w.unlink()
    run([FF, "-y", "-v", "error", "-ss", str(t0), "-t", str(t1 - t0),
         "-i", str(p), "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(w)])
    if not w.exists():
        return -1.0
    try:
        with wave.open(str(w), "rb") as f:
            raw = f.readframes(f.getnframes())
        a = array.array("h")
        a.frombytes(raw)
        if not len(a):
            return 0.0
        return (sum(v * v for v in a) / len(a)) ** 0.5
    except Exception:                                                # noqa: BLE001
        return -1.0


print("=" * 72)
print("  尾部静音裁剪 · 回归")
print(f"  ffmpeg = {FF}")
print(f"  临时区 = {T}")
print("=" * 72)

try:
    # ------------------------------------------------------------ 素材
    head("--- ⓪ 造素材：视频 4.5s = 音频(3.0s 正弦 + 1.5s 静音)，模拟 H3 补长 ---")
    r = run([FF, "-y", "-v", "error",
             "-f", "lavfi", "-i", f"color=c=0x203040:s=320x240:r=24:d={TALK + TAIL}",
             "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={TALK}",
             "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={TAIL}",
             "-filter_complex", "[1:a][2:a]concat=n=2:v=0:a=1[a]",
             "-map", "0:v", "-map", "[a]",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "24",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-movflags", "+faststart", str(SRC)])
    ck(r.returncode == 0 and SRC.exists(), "合成片造出来了")
    ck(abs(dur(SRC) - (TALK + TAIL)) < 0.15,
       f"素材时长 {dur(SRC):.3f}s（预期 {TALK + TAIL:.3f}s）")
    voiced = rms_at(SRC, 0.5, 1.5)
    silent = rms_at(SRC, 3.6, 4.4)
    ck(voiced > 500, f"前半段有声（RMS {voiced:.0f}）")
    ck(silent < 60, f"后 1.5s 是纯静音（RMS {silent:.0f}）← 素材符合预期")

    # ------------------------------------------------------------ ① 真能裁
    head("--- ① trim_segments：limits=[3.0] → 裁点 3.15s ---")
    work = T / ".trim_tmp"
    files, recs = CC.trim_segments([SRC], [TALK], work, quiet=True)
    ck(len(recs) == 1 and recs[0].get("after"), "产出了裁切记录且真裁了")
    target = recs[0].get("target")
    after = recs[0].get("after") or 0
    ck(abs(target - (TALK + CC.TAIL_PAD)) < 1e-6,
       f"裁点 = 音频真实时长 + {CC.TAIL_PAD:g} = {target}s")
    # copy 裁切的落点是帧边界，实测偏差稳定 +0.09~0.12s
    ck(target <= after <= target + 0.35,
       f"落点 {after}s 在 [裁点, 裁点+0.35] 内（copy 帧边界取整）")
    ck(dur(files[0]) == after, f"临时文件时长与记录一致（{dur(files[0]):.3f}s）")
    ck(files[0] != SRC, "返回的是裁好的临时文件，不是原片")

    # ------------------------------------------------------------ ② 不丢话
    head("--- ② 不丢话：真话尾巴必须完整（这是本功能的安全红线）---")
    keep = rms_at(files[0], 2.2, 2.9)
    ck(keep > 500, f"裁后 2.2~2.9s 仍是有声（RMS {keep:.0f}）← 话没被切")
    ck(keep > voiced * 0.5,
       f"与裁前的同一段能量相当（{keep:.0f} vs {voiced:.0f}）→ 不是被削弱的残音")
    ck(after > TALK, f"裁后总长 {after:.3f}s > 真话结束 {TALK}s")
    tail_rms = rms_at(files[0], TALK + 0.1, after - 0.05)
    ck(tail_rms < 200, f"裁后尾巴仍是静音（RMS {tail_rms:.0f}）→ 只切了静音")

    # ------------------------------------------------------------ ③ 不乱裁
    head("--- ③ 跳过策略：三种「不该裁」都不许白裁 ---")
    f2, r2 = CC.trim_segments([SRC], [10.0], work, quiet=True)
    ck(f2[0] == SRC and r2[0].get("after") is None,
       "成片本来就比裁点短 → 沿用原片")
    ck("裁不出东西" in (r2[0].get("skipped") or ""), f"并说明了原因：{r2[0].get('skipped')}")

    f3, r3 = CC.trim_segments([SRC], [None], work, quiet=True)
    ck(f3[0] == SRC and "没有音频时长基准" in (r3[0].get("skipped") or ""),
       "没给基准（None）→ 沿用原片")

    f4, r4 = CC.trim_segments([SRC], [0], work, quiet=True)
    ck(f4[0] == SRC, "基准是 0 → 沿用原片（0 不当成「裁到 0 秒」）")

    # 收益太小（< TRIM_MIN_GAIN）也不裁
    # 成片固定 4.5s：要让收益 < 0.2，裁点得落在 4.3s 之后
    tiny_lim = (TALK + TAIL) - CC.TAIL_PAD - CC.TRIM_MIN_GAIN / 2
    tiny_gain = (TALK + TAIL) - (tiny_lim + CC.TAIL_PAD)
    f5, r5 = CC.trim_segments([SRC], [tiny_lim], work, quiet=True)
    ck(f5[0] == SRC,
       f"收益不足 {CC.TRIM_MIN_GAIN}s（基准 {tiny_lim:.3f} → 裁点 "
       f"{tiny_lim + CC.TAIL_PAD:.3f}s，只省 {tiny_gain:.2f}s）"
       f" → 不裁（省一次转存）")

    # ------------------------------------------------------------ ④ 降级
    head("--- ④ 坏文件：裁不动就沿用原片，绝不能带崩整条合并链 ---")
    bad = T / "broken_v1.mp4"
    bad.write_bytes(b"\x00\x01\x02\x03")
    f6, r6 = CC.trim_segments([bad], [TALK], work, quiet=True)
    ck(f6[0] == bad, "坏文件被原样返回（没抛异常、没丢段）")
    ck(r6[0].get("after") is None, "记录里标了未裁")

    # ------------------------------------------------------------ ⑤ 端到端
    head("--- ⑤ 端到端：concat(limits=) 无损快拼 + stats + 临时目录清理 ---")
    out = T / "merged_trim.mp4"
    stats = {}
    res, reenc = CC.concat([SRC, SRC], out, quiet=True,
                           limits=[TALK, TALK], stats=stats)
    ck(res.exists(), "成片生成了")
    ck(reenc is False, "走的是无损快拼（copy 裁尾不改变编码参数）")
    ck(len(stats.get("trim") or []) == 2, "stats.trim 有两条记录（每段一条）")
    ck(all((x.get("after") or 0) > 0 for x in (stats.get("trim") or [])),
       "两条都真裁了")
    ck(abs(dur(res) - after * 2) < 0.3,
       f"成片时长 ≈ 2 × {after:.2f} = {after * 2:.2f}s，实得 {dur(res):.3f}s")
    ck(dur(res) < dur(SRC) * 2 - 2.0,
       f"确实变短了：不裁 {dur(SRC) * 2:.2f}s → 裁后 {dur(res):.3f}s")
    ck(not work.exists(), "临时裁剪目录已清理干净")

    # ------------------------------------------------------------ ⑥ 向后兼容
    head("--- ⑥ 向后兼容：不给 limits 时行为与以前一模一样 ---")
    out2 = T / "merged_raw.mp4"
    stats2 = {}
    res2, reenc2 = CC.concat([SRC, SRC], out2, quiet=True, stats=stats2)
    ck(reenc2 is False, "照样无损快拼")
    ck(dur(res2) > dur(res), f"不裁的成片更长（{dur(res2):.3f}s > {dur(res):.3f}s）")
    ck(not stats2.get("trim"), "stats.trim 为空（没做任何裁切）")
    ck(not (T / ".trim_tmp").exists(), "没建临时目录")
    ck(abs(dur(res2) - dur(SRC) * 2) < 0.3,
       f"不裁的成片 = 原片之和（{dur(SRC) * 2:.2f}s）")

    # limits 长度对不上 → 必须整体不裁（防错位裁错段）
    out3 = T / "merged_badlen.mp4"
    res3, _ = CC.concat([SRC, SRC], out3, quiet=True, limits=[TALK], stats={})
    ck(abs(dur(res3) - dur(res2)) < 0.3,
       "limits 长度与片段数不符 → 宁可不裁，也不按错位的基准裁")

    # ------------------------------------------------------------ ⑦ 从期里取基准
    head("--- ⑦ limits_from_episode：按 order 对上 segments[].durationSec ---")
    epdir = T / "ep_case"
    (epdir / "videos").mkdir(parents=True, exist_ok=True)
    (epdir / "episode.json").write_text(json.dumps({
        "client": "t", "episode": "e",
        "cuts": {"confirmed": True, "plan": {
            "total": 34.0, "hardCut": False,
            "segments": [
                {"id": "s1", "durationSec": 11.26, "line": "a"},
                {"id": "s2", "durationSec": 11.09, "line": "b"},
                {"id": "s3", "durationSec": 11.59, "line": "c"},
            ]}},
    }, ensure_ascii=False), encoding="utf-8")

    lim = CC.limits_from_episode(epdir, ["s3:v1", "s1:v2", "s2"])
    ck(lim == [11.59, 11.26, 11.09], f"按 order 顺序取到基准：{lim}")
    ck(CC.limits_from_episode(epdir, [{"shotId": "s2", "vid": "v1"}]) == [11.09],
       "order 是 dict 形式（看板就是这么传的）也能取到")
    ck(CC.limits_from_episode(epdir, ["s9:v1"]) == [None],
       "order 里有不存在的段 → 该项为 None（交给 trim 跳过，不猜）")
    ck(CC.limits_from_episode(T / "nope", ["s1"]) == [],
       "目录不存在 → 返回空（调用方会提示「本次不裁尾」）")
    empty = T / "ep_nocuts"
    empty.mkdir(parents=True, exist_ok=True)
    (empty / "episode.json").write_text("{}", encoding="utf-8")
    ck(CC.limits_from_episode(empty, ["s1"]) == [],
       "期里没有切割计划 → 返回空（不报错）")

    # 真片回归：拿真实 H3 成片验证「关键帧稀疏」时也不过界
    head("--- ⑧ 真片回归：真实 H3 成片（关键帧间隔 10.4s）裁尾 ---")
    real = (SKILL / "clients" / "NORCY" / "episodes" / "第01期-我和AI谁是牛马"
            / "videos" / "s1_v1.mp4")
    if real.is_file():
        d0 = dur(real)
        fr, rr_ = CC.trim_segments([real], [11.26], work, quiet=True)
        ck(d0 > 12.0, f"真片时长 {d0:.3f}s（含 ~1.85s 尾静音）")
        ck(rr_[0].get("after") and 11.4 <= rr_[0]["after"] <= 11.9,
           f"真片裁到 {rr_[0].get('after')}s（裁点 11.41，帧边界取整）")
        ck(rr_[0]["after"] < d0 - 1.0,
           f"确实切掉了死气（{d0:.2f}s → {rr_[0]['after']:.2f}s）")
        # 真片裁后仍是同一套编码参数 → 能进无损快拼
        s0, s1 = CC.sig(CC.probe(real)), CC.sig(CC.probe(fr[0]))
        kk = ("v", "fps", "pix", "ar", "ac")
        ck(all(s0[k] == s1[k] for k in kk),
           "裁后编码参数与原片一致 → 可以无损快拼（不触发重编码）")
    else:
        print("  ⏭ 没找到真实成片（新环境正常），跳过这一节")

    head("--- 汇总 ---")
    print(f"  PASS={PASS}  FAIL={FAIL}")
    print()
    print(f"RESULT: {'ALL OK' if FAIL == 0 else 'FAILED'} — {PASS} 项通过 / {FAIL} 项失败")
finally:
    shutil.rmtree(T, ignore_errors=True)

sys.exit(1 if FAIL else 0)
