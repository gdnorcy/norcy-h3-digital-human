#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_plan_cuts.py — 切割器自测（自包含：自己造音频，不联网、不花钱）

覆盖：
  ① 6 句 30s → 应切成 2~3 段，每段 ≤DUR_MAX，段长接近
  ② 逐字无损：切出来的文本拼回去 == 原文（**绝不切断语句 / 不丢字**）
  ③ 短音频（≤DUR_MAX）→ 不分段
  ④ 单句超长（>DUR_MAX 且无逗号）→ 必须报 hardCut / oversize（并告警，不是静默切）
  ⑤ 静音吸附：切点落在真实停顿上（而不是按比例的估算点）
  ⑥ 真切：生成的文件实际时长 == 回写的 durationSec（≤0.02s 误差）
  ⑦ 回写 episode.json：shots / audio.segClips 结构正确
  ⑧ 英文拼接必须补空格（2026-09-29 修）；中文逐字节不变
  ⑨ 末段 end 钉到真实总长 → 回接逐字节一致（2026-09-29 修）
  ⑩ 非 wav 源（clone.flac）切片必须**保留源采样率**（2026-09-29 修）

用法：python tests/test_plan_cuts.py   （退出码 0 = 全绿）
"""
import array
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import plan_cuts as PC                                            # noqa: E402
from h3_common import audio_duration, syllables                   # noqa: E402

FR = 16000
OK, BAD = 0, 0


def chk(cond, msg):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ✅ {msg}")
    else:
        BAD += 1
        print(f"  ❌ {msg}")


def make_audio(path, speech, gap=0.35):
    """speech = 每句秒数列表；句间插 gap 秒静音。返回总时长"""
    s = array.array("h")
    for i, t in enumerate(speech):
        n = int(t * FR)
        for k in range(n):
            env = min(1.0, k / 800, (n - k) / 800)
            s.append(int(9000 * env * math.sin(k * 0.37)))
        if i < len(speech) - 1:
            s.extend([0] * int(gap * FR))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(FR)
        w.writeframes(s.tobytes())
    return len(s) / FR


def make_frames(path, n_frames, gap=None, fr=FR, amp=9000):
    """直接按**帧数**造音频 —— 便于精确控制总长的小数位（⑨ 要的总长带 6 位小数）。

    gap = (起帧, 止帧) 时该区间写静音，用来造一个"切点该落在这里"的口袋。
    """
    g0, g1 = gap or (-1, -1)
    s = array.array("h")
    for k in range(n_frames):
        s.append(0 if g0 <= k < g1 else int(amp * math.sin(k * 0.31)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fr)
        w.writeframes(s.tobytes())
    return n_frames / fr


def all_frames(path):
    with wave.open(str(path), "rb") as w:
        return w.readframes(w.getnframes())


def main():
    d = Path(tempfile.mkdtemp(prefix="test_cuts_"))
    print(f"临时目录：{d}\n")

    # ---------------- ① + ② 正常 6 句 30s ----------------
    print("① 正常切割（6 句 · ~30s）")
    sents = ["大家好，欢迎来到本期节目。", "今天我们来聊聊一个很有意思的话题。",
             "这个话题跟我们每个人都有关。", "先说第一个要点，也是最容易被忽略的那个。",
             "第二个要点其实更关键，它决定成败。", "好，本期就到这里，我们下期再见。"]
    speech = [4.6, 4.4, 4.2, 5.2, 4.8, 4.2]
    wav = d / "clone.wav"
    total = make_audio(wav, speech)
    text = "".join(sents)
    r = PC.plan(str(wav), text)
    print(PC.render(r))
    print()
    chk(len(r["segments"]) >= 2, f"切成 {len(r['segments'])} 段（≥2 ✅）")
    chk(all(s["durationSec"] <= PC.DUR_MAX + 0.05 for s in r["segments"]),
        f"每段 ≤{PC.DUR_MAX:g}s（实际 {[round(s['durationSec'], 2) for s in r['segments']]}）")
    dur = [s["durationSec"] for s in r["segments"]]
    chk(max(dur) - min(dur) < 6.0, f"段长接近（极差 {max(dur) - min(dur):.2f}s < 6s）")
    chk(abs(sum(dur) - total) < 0.05, f"段长之和 {sum(dur):.2f}s ≈ 音频 {total:.2f}s")

    print("\n② 逐字无损（绝不切断语句 / 不丢字）")
    joined = "".join(s["line"] for s in r["segments"])
    chk(joined == text, f"拼接回原文完全一致（{len(joined)} 字）")
    chk(all(s["line"].rstrip().endswith(tuple(PC.SENT_END)) for s in r["segments"]),
        "每段都以句末标点收尾（= 都在句子边界切）")
    chk(r["hardCut"] is False, "无硬切")

    # ---------------- ⑤ 静音吸附 ----------------
    print("\n⑤ 切点吸附到真实停顿")
    # 真实停顿中点：句 k 结束后紧跟 gap 秒静音（⚠️ 累加时**别忘了把 gap 也加上**，
    # 漏加会让期望值越往后偏越大，误判成产品 bug —— 第一版就踩了这个）
    real_gaps = []
    acc = 0.0
    for t in speech[:-1]:
        acc += t
        real_gaps.append(acc + 0.35 / 2)
        acc += 0.35
    cut_times = [s["end"] for s in r["segments"][:-1]]
    for ct in cut_times:
        near = min(real_gaps, key=lambda g: abs(g - ct))
        chk(abs(near - ct) < 0.12,
            f"切点 {ct:.2f}s 精准落在真实停顿 {near:.2f}s（偏移 {ct - near:+.3f}s）")

    # ---------------- ③ 短音频不分段 ----------------
    print(f"\n③ 短音频（≤{PC.DUR_MAX:g}s）不分段")
    w2 = d / "short.wav"
    t2 = make_audio(w2, [4.0, 4.0, 3.5])
    r2 = PC.plan(str(w2), "".join(["第一句话在这里。", "第二句话也在这里。", "第三句话收尾。"]))
    chk(len(r2["segments"]) == 1, f"{t2:.1f}s → 切 {len(r2['segments'])} 段（应 1 段）")

    # ---------------- ④ 单句超长必须告警 ----------------
    print("\n④ 单句超长（无标点可切）→ 必须告警，不许静默切")
    w3 = d / "long.wav"
    make_audio(w3, [PC.DUR_MAX + 5.0])                  # 造到超过上限，否则新口径下不成"超长"
    r3 = PC.plan(str(w3), "这是一句特别长的话" * 6)     # 无任何标点
    chk(r3["hardCut"] or r3["oversize"],
        f"已标记 hardCut={r3['hardCut']} / oversize={r3['oversize']}（会以退出码 3 提示人工确认）")
    chk(any("硬切" in n for n in r3["notes"]) or any("硬切" in n for n in [r3.get("notes") and " ".join(r3["notes"])][0]),
        "notes 里有「硬切」告警")

    # ---------------- ⑥ + ⑦ 真切 + 回写 ----------------
    print("\n⑥⑦ 真切文件 + 回写 episode.json")
    r4 = PC.write_segments(str(wav), PC.plan(str(wav), text), str(d / "audio"))
    allok = True
    for s in r4["segments"]:
        real = audio_duration(s["file"])
        if abs(real - s["durationSec"]) > 0.02:
            allok = False
            print(f"     ⚠ {s['id']}: 文件 {real:.3f}s vs 记录 {s['durationSec']:.3f}s")
    chk(allok, "每个切片文件实际时长 == 回写的 durationSec（≤0.02s）")
    chk(all(Path(s["file"]).exists() for s in r4["segments"]), "所有切片文件都真的存在")

    ep = PC.to_episode(r4, {"client": "测试", "episode": "e1"}, str(wav))
    chk(len(ep["shots"]) == len(r4["segments"]), "shots 数量正确")
    chk(len(ep["audio"]["segClips"]) == len(r4["segments"]), "audio.segClips 数量正确")
    chk(ep["audioMode"] == "full_track", "audioMode = full_track（1:1 复用）")
    chk(all(sh["line"] and sh["durationSec"] > 0 for sh in ep["shots"]), "每镜都有 line + durationSec")
    epf = d / "episode.json"
    epf.write_text(json.dumps(ep, ensure_ascii=False, indent=2), encoding="utf-8")
    chk(json.loads(epf.read_text(encoding="utf-8"))["shots"][0]["id"] == "s1", "episode.json 可读且 id 正确")

    # ---------------- ⑧ 英文拼接补空格（2026-09-29 修） ----------------
    print("\n⑧ 英文拼接必须补空格；中文逐字节不许变（2026-09-29 修）")
    en = PC.join_units(["Are your electricity bills getting higher every month?",
                        "What if you could use the power of the sun?"])
    chk(en == ("Are your electricity bills getting higher every month? "
               "What if you could use the power of the sun?"),
        f"英文两句 → 问号后补空格（旧版拼出 higher?What）：{en[:44]}…")
    chk(PC.join_units(["今天讲三件事。", "第一件是省钱。"]) == "今天讲三件事。第一件是省钱。",
        "中文两句 → 依旧零分隔")
    chk(PC.join_units(["真的吗？", "好。"]) == "真的吗？好。", "中文全角问号 → 不插空格")
    chk(PC.join_units(["真的?", "好。"]) == "真的?好。",
        "中文用半角问号 → 也不插空格（按汉字占比判语种，不看标点）")
    chk(PC.is_cjk_text("今天讲三件事。") and not PC.is_cjk_text("Are your bills higher?"),
        "is_cjk_text() 与 refine_lines_by_asr 的跳过口径同源（汉字占比 0.2）")
    # 端到端：plan() 出来的 line 里不该再出现「?字母」这种粘连
    en_txt = ("Are your electricity bills getting higher every month? "
              "What if you could use the power of the sun to reduce your costs?")
    r_en = PC.plan(str(wav), en_txt)
    import re as _re
    chk(not _re.search(r"[?!][A-Za-z]", " ".join(s["line"] for s in r_en["segments"])),
        "plan() 出的 line 里没有 问号/叹号 紧贴字母 的粘连")

    # ---------------- ⑨ 末段 end 钉到真实总长 ----------------
    print("\n⑨ 末段 end 钉到真实总长 → 回接逐字节一致（2026-09-29 修）")
    # 336806 帧 @16k = 21.050375s —— 旧的 round(end,3) 会舍成 21.050（少 6 个采样）
    odd = d / "odd_len.wav"
    n_odd = 336806
    make_frames(odd, n_odd, gap=(160000, 168200))
    r_odd = PC.plan(str(odd), "今天先讲第一件事，关于省电这件事。然后讲第二件事，关于成本这件事。")
    chk(len(r_odd["segments"]) >= 2, f"造出的长音频被切成 {len(r_odd['segments'])} 段（≥2）")
    chk(abs(r_odd["segments"][-1]["end"] - n_odd / FR) < 1e-9,
        f"末段 end = {r_odd['segments'][-1]['end']!r} 精确等于真实总长 {n_odd / FR!r}")
    r_odd = PC.write_segments(str(odd), r_odd, str(d / "odd_audio"))
    cat_odd = b"".join(all_frames(s["file"]) for s in r_odd["segments"])
    src_odd = all_frames(odd)
    chk(len(cat_odd) == len(src_odd) and hashlib.sha256(cat_odd).hexdigest()
        == hashlib.sha256(src_odd).hexdigest(),
        f"分段回接与源 PCM 逐字节一致（{len(cat_odd)} vs {len(src_odd)} 字节）")

    # ---------------- ⑩ 非 wav 源保留源采样率 ----------------
    print("\n⑩ 非 wav 源（flac，clone 模式的默认产出）切片必须保留源采样率（2026-09-29 修）")
    src_pc = (ROOT / "tools" / "plan_cuts.py").read_text(encoding="utf-8")
    src_sa = (ROOT / "tools" / "split_audio.py").read_text(encoding="utf-8")
    # ⚠ 守卫只看 write_segments 的**函数体**：plan() 的分析路径仍该走 to_analysis_wav
    #   （16k 分析又快又稳），那条不许动 —— 所以不能全文搜。
    ws_body = src_pc.split("def write_segments")[1].split("\ndef ")[0]
    ws_code = [ln for ln in ws_body.splitlines() if not ln.lstrip().startswith("#")]
    chk(any("SA.to_cut_wav(" in ln for ln in ws_code),
        "源码守卫：write_segments 真切走 SA.to_cut_wav()")
    chk(not any("SA.to_analysis_wav(" in ln for ln in ws_code),
        "源码守卫：write_segments 里不再出现 SA.to_analysis_wav()（它写死 -ar 16000）")
    chk(any("SA.to_analysis_wav(" in ln for ln in
            [x for x in src_pc.split("def plan(")[1].split("\ndef ")[0].splitlines()
             if not x.lstrip().startswith("#")]),
        "源码守卫：plan() 的分析路径仍走 to_analysis_wav（16k 分析，别顺手改掉）")
    cut_body = src_sa.split("def to_cut_wav")[1].split("def load_pcm")[0]
    ana_body = src_sa.split("def to_analysis_wav")[1].split("def to_cut_wav")[0]
    chk('"-ar"' not in cut_body, "源码守卫：to_cut_wav 不传 -ar（保留源采样率）")
    chk('"-ar"' in ana_body and "16000" in ana_body,
        "源码守卫：to_analysis_wav 仍固定 16k（分析用，别顺手改掉）")
    chk("round(t1, 6) if b == len(units)" in src_pc,
        "源码守卫：末段 end 保留 6 位小数（别退回 round(t1, 3)）")

    ff = shutil.which("ffmpeg")
    if not ff:
        print("  ⏭ 本机没装 ffmpeg → 跳过 flac 行为测试（源码守卫已跑）")
    else:
        w22 = d / "src22k.wav"
        make_frames(w22, int(20.0 * 22050), gap=(int(9.0 * 22050), int(9.6 * 22050)), fr=22050)
        flac = d / "clone.flac"
        subprocess.run([ff, "-y", "-v", "error", "-i", str(w22), str(flac)],
                       check=True, capture_output=True)
        r22 = PC.write_segments(str(flac), PC.plan(str(flac),
                                  "今天先讲第一件事，关于省电这件事。然后讲第二件事，关于成本这件事。"),
                                str(d / "a22"))
        frs = []
        for s in r22["segments"]:
            with wave.open(str(s["file"]), "rb") as w:
                frs.append(w.getframerate())
        chk(all(f == 22050 for f in frs),
            f"flac(22050) 切出来的段仍是 22050（实际 {frs}）—— 旧版会静默降成 16000")

    print()
    print("=" * 60)
    print(f"{'✅ 全绿' if not BAD else '❌ 有失败'}  通过 {OK} / 失败 {BAD}")
    print("=" * 60)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
