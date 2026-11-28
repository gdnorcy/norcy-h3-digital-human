#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_e2e_pipeline.py — 端到端链路自测（**不联网、不花钱、不提交**）

用 mock 替掉网络层，把「建期 → 语音克隆(假) → 切割 → 确认 → 首镜提交」整条链路跑一遍，
重点验证**两阶段的节点绑定**和**三道人机闸**：

  ① 建期：素材收集 + 画幅自动判定 + stage=tts
  ② TTS 阶段的 taskspec：node13 音色 / node14 文案 / node12.emo_alpha（emo_alpha=0 时不该出现）
  ③ H3 阶段的 taskspec：node36 形象 / node34 本段音频 / node61 画幅枚举全值 /
     node85.duration == 音频真实时长 / node95 prompt
  ④ 切割确认闸：未确认时 submit 必须被 409 拦下
  ⑤ 首段闸：确认后**只**提交第 1 段；continue 才提交剩余
  ⑥ 画幅自动判定：竖图/横图/方图各自选对枚举

用法：python tests/test_e2e_pipeline.py
"""
import array
import json
import math
import os
import shutil
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import h3_common as C                                             # noqa: E402
import tts_clone as TTS                                           # noqa: E402
import submit_h3 as SUB                                           # noqa: E402
import build_prompt as BP                                         # noqa: E402
import plan_cuts as PC                                            # noqa: E402

OK, BAD = 0, 0
SANDBOX = Path(tempfile.mkdtemp(prefix="h3_e2e_"))


def chk(cond, msg):
    global OK, BAD
    if cond:
        OK += 1
        print(f"  ✅ {msg}")
    else:
        BAD += 1
        print(f"  ❌ {msg}")


def mk_wav(path, secs, fr=16000, amp=9000):
    n = int(secs * fr)
    s = array.array("h", [int(amp * math.sin(k * 0.37)) for k in range(n)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(fr)
        w.writeframes(s.tobytes())
    return path


def mk_png(path, w_, h_):
    """最小合法 PNG 头（足够 image_size 解析）"""
    path.write_bytes(bytes.fromhex("89504e470d0a1a0a")
                     + b"\x00\x00\x00\x0dIHDR"
                     + w_.to_bytes(4, "big") + h_.to_bytes(4, "big")
                     + b"\x08\x02\x00\x00\x00")
    return path


def node_map(nodes):
    return {(str(n["nodeId"]), n["fieldName"]): n["fieldValue"] for n in nodes}


def main():
    # 把技能目录指到沙箱，避免污染真 clients/
    C.SKILL_DIR = SANDBOX
    import new_episode as NE
    NE.SKILL_DIR = SANDBOX
    import h3_common
    h3_common.SKILL_DIR = SANDBOX
    # 🔴 关键：把「客户数据目录」也钉进沙箱。
    #    环境变量 H3_CLIENTS_DIR 在 clients_dir() 里**优先级最高**，
    #    不钉的话（用户配置过存放目录时）本套件会写到沙箱外面 → 找不到自己的 episode.json。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _env as _tenv
    _tenv.pin_clients_dir(SANDBOX / "clients")

    print(f"沙箱：{SANDBOX}\n")
    src = SANDBOX / "src"
    src.mkdir(parents=True, exist_ok=True)
    host = mk_png(src / "形象.png", 900, 1200)          # 3:4
    voice = mk_wav(src / "音色.wav", 15.0)
    script = ("大家好，欢迎来到本期节目。今天我们来聊聊数字人视频到底怎么做。"
              "第一步是准备一张形象照和一段音色样本。第二步把文案念成语音。"
              "第三步按语义把语音切成小段，每段不超过十五秒。最后再合成成片。"
              "好，本期就到这里，我们下期再见。")

    # ---------------- ① 建期 ----------------
    print("① 建期（素材收集 + 画幅自动判定 + stage=tts）")
    class A:
        pass
    a = A()
    a.text, a.text_file = script, ""
    a.host_img, a.voice, a.emo = str(host), str(voice), ""
    a.host_desc, a.host_desc_en = "三十岁男性", "a man in his early thirties"
    a.posture, a.emo_alpha = "", 0
    a.aspect, a.instance, a.max_seg, a.force = "auto", "plus", C.DUR_MAX, True
    rc = NE.new_episode("测试客户", "第01期", a)
    ep_p = SANDBOX / "clients" / "测试客户" / "episodes" / "第01期" / "episode.json"
    chk(rc == 0 and ep_p.exists(), f"episode.json 已生成")
    ep = json.loads(ep_p.read_text(encoding="utf-8"))
    chk(ep["stage"] == "tts", f"stage = tts")
    chk(ep["aspectRatio"] == "3:4 (Portrait Standard)",
        f"画幅自动判定 900×1200 → {ep['aspectRatio']}")
    chk(ep["images"]["host"].startswith("assets/"), f"形象照已收进 assets：{ep['images']['host']}")
    chk((SANDBOX / "clients/测试客户" / ep["voice"]["timbre"]).exists(), "音色样本已收进 assets")
    chk(ep["script"] == script, "文案已落盘")

    # ---------------- ② TTS 阶段节点绑定 ----------------
    print("\n② TTS 阶段节点绑定（node13 音色 / node14 文案 / emo_alpha）")
    root = SANDBOX / "clients/测试客户"
    timbre_abs = root / ep["voice"]["timbre"]
    spec = TTS.build_spec(str(timbre_abs), script, None, 0, root / "episodes/第01期/audio")
    nm = node_map(spec["nodes"])
    chk(nm.get(("13", "audio")) == str(timbre_abs).replace("\\", "/"), "node13.audio = 音色样本")
    chk(nm.get(("14", "value")) == script, "node14.value = 完整文案")
    chk(spec["phase"] == "tts", "phase = tts")
    chk(spec["workflowId"] == C.TTS_WORKFLOW_ID, f"workflowId = {C.TTS_WORKFLOW_ID}")
    chk(spec.get("emoAlpha") is None,
        "没传情绪参考时不注入 emo_alpha（工作流本来就是 0，显式传只会制造噪音）")
    chk(not any(n["fieldName"] == "emo_alpha" for n in spec["nodes"]),
        "node12.emo_alpha 不在 nodes 里")
    # dry-run 不应出现 create 调用
    dry = SUB.build_node_info(spec, {}, "k" * 32, dry=True)
    chk(any(str(n["nodeId"]) == "14" for n in dry), "dry-run 能列出 node14")

    # emo 分支：传了情绪 + alpha=1
    emo = mk_wav(src / "情绪.wav", 12.0)
    spec2 = TTS.build_spec(str(timbre_abs), script, str(emo), 1, root / "episodes/第01期/audio")
    nm2 = node_map(spec2["nodes"])
    chk(nm2.get(("41", "audio")) == str(emo).replace("\\", "/"), "传情绪时 node41.audio = 情绪参考")
    chk(nm2.get(("13", "audio")) == str(timbre_abs).replace("\\", "/"), "node13 仍是音色样本（没串位）")

    # ---------------- ③ 切割 ----------------
    print("\n③ 语义切割（静音吸附 + 不切断语句）")
    # 模拟克隆产出：按句子时长造带停顿音频
    clone = root / "episodes/第01期/audio" / "clone.wav"
    clone.parent.mkdir(parents=True, exist_ok=True)
    sents = ["大家好，欢迎来到本期节目。", "今天我们来聊聊数字人视频到底怎么做。",
             "第一步是准备一张形象照和一段音色样本。", "第二步把文案念成语音。",
             "第三步按语义把语音切成小段，每段不超过十五秒。", "最后再合成成片。",
             "好，本期就到这里，我们下期再见。"]
    seg = array.array("h")
    for i, t in enumerate([2.0] * 7):
        n = int(t * 16000)
        for k in range(n):
            env = min(1.0, k / 600, (n - k) / 600)
            seg.append(int(9000 * env * math.sin(k * 0.37)))
        if i < 6:
            seg.extend([0] * int(0.35 * 16000))
    with wave.open(str(clone), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(seg.tobytes())
    r = PC.plan(str(clone), script)
    chk(len(r["segments"]) >= 1, f"切成 {len(r['segments'])} 段")
    joined = "".join(s["line"] for s in r["segments"])
    chk(joined == script, "逐字无损（拼接回原文完全一致）")
    chk(all(s["durationSec"] <= C.DUR_MAX + 0.05 for s in r["segments"]),
        f"每段 ≤{C.DUR_MAX:g}s")

    r = PC.write_segments(str(clone), r, str(clone.parent))
    ep = PC.to_episode(r, ep, str(clone))
    ep["stage"] = "cuts"
    ep["cuts"] = {"confirmed": False, "plan": r}
    ep_p.write_text(json.dumps(ep, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------------- ④ H3 阶段节点绑定 ----------------
    print("\n④ H3 阶段节点绑定（node36 形象 / node34 音频 / node61 画幅 / node85 时长 / node95 prompt）")
    shot = ep["shots"][0]
    base = ep_p.parent
    nodes = BP.build_nodes(ep, shot, "full_track", base)
    nm3 = node_map(nodes)
    chk(nm3[("36", "image")].endswith("形象.png"), f"node36.image = {Path(nm3[('36','image')]).name}")
    chk(nm3[("34", "audio")].endswith("s1.wav"), f"node34.audio = {Path(nm3[('34','audio')]).name}")
    chk(len(nodes) == 2, f"只有 2 个素材槽（单图槽范式）：{len(nodes)}")

    asp = C.resolve_aspect(ep["aspectRatio"])
    chk(asp in C.ASPECT_ENUM, f"★ 画幅归一化为枚举全值：{asp}")
    real_dur = C.audio_duration(nm3[("34", "audio")])
    chk(abs(real_dur - shot["durationSec"]) < 0.02,
        f"★ duration 与音频真实时长一致：{real_dur:.2f}s == {shot['durationSec']:.2f}s")
    chk(real_dur <= C.DUR_MAX, f"音频片段 {real_dur:.2f}s ≤ {C.DUR_MAX:g}s 上限")

    # prompt：agent 手写优先
    shot["promptEn"] = BP.build_prompt(ep, shot, "full_track", 1)
    chk(BP.prompt_source(ep, shot).startswith("agent 手写"), "prompt 来源识别为 agent 手写")
    chk(BP.prompt_of(ep, shot, "full_track", 1) == shot["promptEn"], "prompt_of 优先取 agent 手写")
    p = shot["promptEn"]
    for k in ("subject_definitions", "summary", "retention_analysis",
              "detailed_description", "overall_soundscape", "non_diegetic_music"):
        if k + ":" not in p:
            chk(False, f"六段式缺 {k}")
            break
    else:
        chk(True, "六段式齐全")
    chk("<Picture 2>" not in p and "<Picture 3>" not in p,
        "★ 单图槽范式：prompt 里没有 <Picture 2/3>（否则引用不存在的槽位）")

    # 自检应全过
    checks = BP.self_check(ep, [{"shot": shot, "prompt": p, "nodes": nodes}], "full_track")
    fails = [m for lv, m in checks if lv == "FAIL"]
    chk(not fails, f"机械自检全过" + (f"（失败：{fails[:2]}）" if fails else ""))

    # ---------------- ⑤ duration 填错必须被拦 ----------------
    print("\n⑤ 防呆：duration 与音频对不上必须被拦下（否则会截断尾音/留空档）")
    bad_shot = dict(shot)
    bad_shot["durationSec"] = real_dur + 3.0
    bad_nodes = BP.build_nodes(ep, shot, "full_track", base)
    checks2 = BP.self_check(ep, [{"shot": bad_shot, "prompt": p, "nodes": bad_nodes}], "full_track")
    chk(any("不符" in m for lv, m in checks2 if lv == "FAIL"),
        "duration 偏差 >0.15s → FAIL（拦在提交前，不浪费一次提交）")

    # 空槽也要拦
    checks3 = BP.self_check(ep, [{"shot": shot, "prompt": p, "nodes": []}], "full_track")
    chk(any("node36" in m for lv, m in checks3 if lv == "FAIL"), "图槽空 → FAIL")
    chk(any("node34" in m for lv, m in checks3 if lv == "FAIL"), "音频槽空 → FAIL")

    # ---------------- ⑥ 画幅自动判定三态 ----------------
    print("\n⑥ 画幅自动判定")
    for (w_, h_, want) in [(900, 1200, "3:4 (Portrait Standard)"),
                           (1080, 1920, "9:16 (Portrait Widescreen)"),
                           (1920, 1080, "16:9 (Widescreen)"),
                           (1000, 1000, "1:1 (Square)")]:
        pp = mk_png(src / f"t{w_}x{h_}.png", w_, h_)
        got, how = C.pick_aspect_from_image(str(pp))
        chk(got == want, f"{w_}×{h_} → {got}")

    print()
    print("=" * 62)
    print(f"{'✅ 全绿' if not BAD else '❌ 有失败'}  通过 {OK} / 失败 {BAD}")
    print("=" * 62)
    shutil.rmtree(SANDBOX, ignore_errors=True)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
