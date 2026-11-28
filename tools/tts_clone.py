#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tts_clone.py — 语音克隆（**双引擎**：提交 → 轮询 → 下载）

2026-10-29 起这里有**两条云端克隆流**，按需路由，不是谁替换谁：

  引擎 A `indextts2`（默认，老路）· 工作流 `2100559046238621698`
  ------------------------------------------------------------------
      node 13.audio        音色样本（10~20s 干声最佳）
      node 14.value        口播文案（整段，不用自己切 —— 切音频是下一步的事）
      node 41.audio        情感参考音频（**可选**）
      node 12.emo_alpha    情绪参考权重：0 = 不参考 / 1 = 参考
      · 强项：普通话口播 + **情绪参考**（只有这条路能挂情绪参考音）
      · 音色样本 / 情绪参考都会被工作流里的 AudioCrop 裁到**前 12 秒**
        （node 37 / node 38，写死的，不是 bug）
      · node 12 的 `max_mel_tokens = 1500` ≈ 60 秒量级中文 → 单次 ≤ 400 字

  引擎 B `voxcpm2`（新路，方言）· 工作流 `2109593189056339970`
  ------------------------------------------------------------------
      node 58.audio                 音色样本（LoadAudio）
      node 64.prompt                口播文案（CR Prompt Text）
      node 61.lora_name             方言/音色 LoRA（**可选**覆盖，缺省留工作流自带值）
      node 60.control_instruction   控制指令（**可选**，风格/语气提示）
      · 强项：**方言与多语种**（四川话 / 粤语 / 湖南话等）—— 这是加它的原因
      · 音色靠 `ultimate_clone=true` + 参考音克隆；参考音会先被 Qwen3-ASR（node 62/63）转写一遍
      · **没有 emo_alpha 这一路** → 传了情绪参考也没处放，本工具会明确告诉你被忽略
      · api.json 里**没有 AudioCrop** → 不做 12s 裁剪，但仍建议 10~20s 干声（越长越慢，且 ASR 要跑）
      · 这条流里还挂着一支不相干的图像分支（node 68~93，最后打一个 zip）
        → 下载时按后缀过滤，只取音频（否则每次克隆都白拖一个 zip）

🔴 怎么选（完整判据见 SKILL.md「语音引擎路由」一节）
    · 普通话 / 有情绪参考音 / 要稳 → indextts2
    · 方言（四川、粤语、湖南、闽南…）、夹方言词的本地化口播、非中文 → voxcpm2
    · 拿不准就先 indextts2 跑一句试听；方言听感不对再切 voxcpm2 重跑克隆

用法
----
    python tools/tts_clone.py --timbre 音色.wav --text-file 口播.txt --out-dir out/tts
    python tools/tts_clone.py --timbre 音色.wav --text-file 口播.txt --engine voxcpm2
    python tools/tts_clone.py --timbre 音色.wav --text "你好" --emo 情绪.wav --emo-alpha 1
    python tools/tts_clone.py --timbre 音色.wav --text-file 口播.txt --dry-run
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import submit_h3 as SUB                                            # noqa: E402
from h3_common import (TTS_NODES, TTS_WORKFLOW_ID, DEFAULT_INSTANCE,  # noqa: E402
                       INSTANCE_TYPES, audio_duration, norm_emo_alpha, save_json,
                       syllables, is_silent, audio_rms_db, SILENT_DB,
                       TTS_ENGINE_INDEXTTS2, TTS_ENGINE_VOXCPM2, TTS_ENGINES,
                       TTS_ENGINE_DEFAULT, TTS_ENGINE_META, tts_engine_meta,
                       voxcpm2_coverage)

TRIM_LIMIT = 12.0          # 引擎 A 里 AudioCrop 的硬裁上限（秒）
TIMBRE_WARN = 14.0         # 超过这个长度就提示"只用到前 12s"
TEXT_LIMIT = 400           # 单次克隆的建议字数上限（引擎 A：max_mel_tokens=1500 的实测口径）

# 只取音频：VoxCPM2 那条流会顺带产出图像 zip/png，不该拖下来
AUDIO_EXTS = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".ogg")


def build_spec(timbre, text, emo=None, emo_alpha=0, out_dir=".",
               instance_type=DEFAULT_INSTANCE, engine=TTS_ENGINE_DEFAULT,
               lora=None, instruction=None, isolate_accent=False):
    """组 taskspec（phase=tts）。engine 决定打哪条工作流、绑哪些节点。"""
    eng = engine if engine in TTS_ENGINES else TTS_ENGINE_DEFAULT
    meta = tts_engine_meta(eng)
    nd = meta["nodes"]

    n_t, f_t = nd["timbre"]
    n_x, f_x = nd["text"]
    nodes = [
        {"nodeId": n_t, "fieldName": f_t,
         "fieldValue": str(Path(timbre).resolve()).replace("\\", "/")},
        {"nodeId": n_x, "fieldName": f_x, "fieldValue": text},
    ]

    if eng == TTS_ENGINE_INDEXTTS2:
        if emo:
            n_e, f_e = nd["emo"]
            nodes.append({"nodeId": n_e, "fieldName": f_e,
                          "fieldValue": str(Path(emo).resolve()).replace("\\", "/")})
    else:
        # 引擎 B 的可选项：方言/音色 LoRA、控制指令。都只在**显式给了**才写，
        # 不写就用工作流自带的默认值（不去猜、不去覆盖平台上的设定）。
        if lora:
            n_l, f_l = nd["lora"]
            nodes.append({"nodeId": n_l, "fieldName": f_l, "fieldValue": lora})
        if instruction:
            n_i, f_i = nd["instr"]
            nodes.append({"nodeId": n_i, "fieldName": f_i, "fieldValue": instruction})
        if isolate_accent:
            # 🔴 2026-11-13 实跑确认：这个开关**真的生效**（不是静默忽略）。
            #    唯一变量对照：同音色、同文案、同一条流 → 粤语 2.88s→2.08s、
            #    F0 中位 112.7Hz→106.0Hz（普通话基准 120.3Hz，说明音色没丢）。
            #    语义 = VoxCPM2 官方「可控声音克隆」：**音色与口音解耦**，
            #    口音由文本决定，不再从参考音"续写"过来。
            #    ⚠️ 副作用两条（都实测过）：语速变快（总长明显缩短）、**偶发吐静音**。
            n_i = nd["instr"][0]                    # node 60
            nodes.append({"nodeId": n_i, "fieldName": "ultimate_clone", "fieldValue": "false"})

    return {
        "project": "tts-clone",
        "phase": "tts",
        "engine": eng,
        "workflowId": meta["workflowId"],
        "instanceType": instance_type if instance_type in INSTANCE_TYPES else DEFAULT_INSTANCE,
        # 只有真传了情绪参考才注入权重 —— 否则工作流里本来就是 0，
        # 显式传 0 等于"改了但没改"，日志里只会制造噪音。
        # ★ 权重走 norm_emo_alpha（float），**禁止 int()**：int(0.7)=0 会静默吃掉
        "emoAlpha": (norm_emo_alpha(emo_alpha)
                     if (emo and eng == TTS_ENGINE_INDEXTTS2) else None),
        "nodes": nodes,
        "outDir": str(Path(out_dir).resolve()),
    }


def pick_best(outputs):
    """从 outputs 里挑最好的音频：FLAC > WAV > MP3/其他。

    引擎 A 有两个 SaveAudio 节点会同时出结果（node 17 FLAC + node 39 MP3），
    优先无损；都只有有损时才用有损。
    """
    rank = {".flac": 0, ".wav": 1, ".m4a": 2, ".aac": 2, ".mp3": 3, ".ogg": 3}
    cand = []
    for o in outputs or []:
        url = o.get("fileUrl")
        if not url:
            continue
        ext = Path(str(url).split("?")[0]).suffix.lower()
        cand.append((rank.get(ext, 9), ext, o))
    if not cand:
        return None, []
    cand.sort(key=lambda x: x[0])
    return cand[0][2], [c[1] for c in cand]


def clone(timbre, text, out_dir=".", emo=None, emo_alpha=0,
          api_key=None, instance_type=DEFAULT_INSTANCE,
          dry_run=False, no_poll=False, poll_minutes=60, log_path=None,
          engine=TTS_ENGINE_DEFAULT, lora=None, instruction=None, dialect=None,
          isolate_accent=False, _attempt=1):
    """跑一次克隆。返回 dict（含 taskId / file / duration / expected / outputs）

    isolate_accent（仅 voxcpm2）：隔离模式，node60 `ultimate_clone=false`。
    音色锁住、口音交给文本 —— 一个人说多种语言/多种方言时用这个，
    不必为每种方言单独录一条音色样本。代价见下方静音兜底与 SKILL.md。
    """
    eng = engine if engine in TTS_ENGINES else TTS_ENGINE_DEFAULT
    meta = tts_engine_meta(eng)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    spec = build_spec(timbre, text, emo, emo_alpha, out, instance_type,
                      eng, lora, instruction, isolate_accent)

    syl = syllables(text)
    # 预估值必须按**本引擎实测语速**算（引擎 A 4.8 音节/s · 引擎 B 3.4 音节/s）。
    # 拿普通话的速度去量方言，ratio 会恒定飘高，把"真截断"的信号淹掉。
    expect = round(syl / float(meta.get("speed") or 4.8), 1)
    if log_path:
        SUB._LOG_PATH = log_path

    SUB.log("=" * 72)
    SUB.log(f"语音克隆 · {meta['label']} · workflow {meta['workflowId']}")
    SUB.log(f"  引擎       = {eng}")
    SUB.log(f"  音色样本 = {Path(timbre).name}（{audio_duration(timbre):.2f}s）")
    SUB.log(f"  口播文案 = {len(text)} 字 / {syl} 音节 → 预估 {expect}s")
    if eng == TTS_ENGINE_INDEXTTS2:
        SUB.log(f"  情绪参考 = {Path(emo).name if emo else '（未传，沿用工作流内置 + emo_alpha=0 不参考）'}"
                f"   emo_alpha = {norm_emo_alpha(emo_alpha):g}")
    else:
        SUB.log(f"  方言 LoRA = {lora or '（未覆盖，用工作流自带值）'}")
        if lora:
            # 🔴 2026-10-29 实测：平台**不校验** lora_name —— 传一个不存在的名字照样 SUCCESS 出音频
            #    （taskId 2115773911403814913）。写错不会报错，只会「悄悄没用上」。
            SUB.log("  ⚠ 平台不校验 LoRA 名：写错**不会报错**，只会静默回退到工作流自带那个。"
                    "这个名字必须从平台下拉里复制，别手打。")
        SUB.log(f"  控制指令  = {instruction or '（未传）'}")
        SUB.log(f"  口音来源  = " + ("**隔离模式**（node60 ultimate_clone=false）：音色锁住、"
                                     "口音交给文本（多语种/多方言一人声时用这个）"
                                     if isolate_accent else
                                     "续写模式（默认）：口音会跟着音色样本走，"
                                     "所以方言想地道就得给该方言的音色样本"))
        if dialect:
            cov = voxcpm2_coverage(dialect)
            mark = {"dialect": "✅", "language": "✅", "unsupported": "⚠️", "unknown": "❓"}[cov["kind"]]
            SUB.log(f"  方言核对  = {mark} {cov['message']}")
    SUB.log("=" * 72)

    if syl > TEXT_LIMIT:
        SUB.log(f"  ⚠ 文案 {syl} 音节 > 建议上限 {TEXT_LIMIT} —— "
                f"可能**尾部被截断**。产出后会做时长校验，若明显偏短请改分批克隆。")

    if eng == TTS_ENGINE_INDEXTTS2:
        if emo and audio_duration(emo) > TRIM_LIMIT + 0.5:
            SUB.log(f"  ⚠ 情绪参考 {audio_duration(emo):.1f}s > {TRIM_LIMIT:g}s —— "
                    f"工作流只会取**前 {TRIM_LIMIT:g}s**（node 38 AudioCrop 写死）")
        tl = audio_duration(timbre)
        if tl > TIMBRE_WARN:
            SUB.log(f"  ⚠ 音色样本 {tl:.1f}s > {TRIM_LIMIT:g}s —— 工作流只会取**前 {TRIM_LIMIT:g}s**"
                    f"（node 37 AudioCrop 写死，正常设计，不必处理）")
        if emo and norm_emo_alpha(emo_alpha) == 0:
            SUB.log("  ℹ 传了情绪参考但 emo_alpha=0 → **不会生效**。要生效请加 --emo-alpha 1"
                    "（也可给小数，如 0.7 表示中等强度）")
    else:
        if emo:
            SUB.log("  ℹ 本引擎**没有 emo_alpha 这一路** → 情绪参考被忽略（方言场景请靠文案标点"
                    "与 control_instruction 控情绪；要情绪参考请切回 indextts2）")
        tl = audio_duration(timbre)
        if tl > 30:
            SUB.log(f"  ⚠ 音色样本 {tl:.1f}s 偏长 —— 本引擎不裁 12s，参考音会被整段送进 ASR 转写，"
                    f"越长越慢。建议 10~20s 干声。")

    if dry_run:
        node_info = SUB.build_node_info(spec, {}, api_key or "dry", dry=True)
        SUB.dry_run(spec, node_info)
        return {"dryRun": True, "spec": spec, "expected": expect, "engine": eng}

    if not api_key:
        raise SystemExit("❌ 缺少 apiKey")

    node_info = SUB.build_node_info(spec, {}, api_key)
    res = SUB.create_task_raw(api_key, spec["workflowId"], node_info, spec["instanceType"])
    code = str(res.get("code"))
    if code != "0":
        msg = str(res.get("msg") or res)
        raise SystemExit(f"❌ create 失败 code={code}：{msg[:300]}\n"
                         f"   （806 Key 无效 / 816 额度耗尽 / 810 workflowId 无效 / 414 欠费）")
    data = res.get("data") or {}
    tid = str(data.get("taskId") if isinstance(data, dict) else data)
    SUB.log(f"  ✓ 已提交 taskId = {tid}")
    save_json(out / f"tts_taskspec_{tid}.json",
              {k: v for k, v in spec.items()} | {"taskId": tid})

    if no_poll:
        return {"taskId": tid, "file": None, "expected": expect,
                "pending": True, "engine": eng}

    # 引擎 B 只取音频（那条流会顺带产图像 zip）
    files = SUB.poll_and_fetch(api_key, tid, out, poll_minutes,
                               exts=AUDIO_EXTS if eng == TTS_ENGINE_VOXCPM2 else None)
    if not files:
        return {"taskId": tid, "file": None, "expected": expect,
                "failed": True, "engine": eng}

    # 多个 SaveAudio 节点都会出结果（FLAC + MP3）→ 按无损优先挑一条
    rank = {".flac": 0, ".wav": 1, ".m4a": 2, ".aac": 2, ".mp3": 3, ".ogg": 3}
    ordered = sorted(files, key=lambda f: rank.get(Path(str(f["path"])).suffix.lower(), 9))
    chosen = ordered[0]
    exts = [Path(str(f["path"])).suffix.lower().lstrip(".") for f in files]

    real = audio_duration(chosen["path"])
    ratio = (real / expect) if expect > 0 else 0
    SUB.log("")
    SUB.log(f"  ↓ 产出 {len(files)} 个文件（{', '.join(exts)}）→ 选用 {Path(chosen['path']).name}")
    SUB.log(f"  🎵 实测时长 {real:.2f}s（预估 {expect}s，比值 {ratio:.2f}）")
    if ratio and ratio < 0.8:
        SUB.log(f"  ❌ 实测明显短于预估 —— **大概率尾部被截断**。"
                f"请把文案拆成 2 批分别克隆再拼接。")
    elif ratio and ratio > 1.5:
        SUB.log(f"  ⚠ 实测明显长于预估 —— 可能含大段空白/重复，建议亲听确认。")

    # 🔴 静音兜底（2026-11-13 实锤）：隔离模式偶发吐**全静音**，平台照样 SUCCESS、
    #    时长也正常（实测 rms -85.1dB / peak -40.9dB，重跑即好）。
    #    只看 SUCCESS 会把静音条当成品拼进成片 —— 必须在这儿拦一次。
    if is_silent(chosen["path"]):
        lvl = audio_rms_db(chosen["path"])
        SUB.log(f"  ❌ 产出是静音（rms {lvl:.1f}dBFS < {SILENT_DB:g}dBFS）"
                f"—— 隔离模式已知偶发，{'自动重跑一次…' if _attempt < 2 else '重跑也没好，请手工再跑'}")
        if _attempt < 2:
            return clone(timbre, text, out_dir, emo=emo, emo_alpha=emo_alpha,
                         api_key=api_key, instance_type=instance_type,
                         dry_run=dry_run, no_poll=no_poll, poll_minutes=poll_minutes,
                         log_path=log_path, engine=engine, lora=lora,
                         instruction=instruction, dialect=dialect,
                         isolate_accent=isolate_accent, _attempt=_attempt + 1)
        return {"taskId": tid, "file": chosen["path"], "duration": round(real, 3),
                "expected": expect, "ratio": round(ratio, 3), "engine": eng,
                "rmsDb": round(lvl, 1), "silent": True,
                "outputs": [f["path"] for f in files]}

    return {"taskId": tid, "file": chosen["path"], "duration": round(real, 3),
            "expected": expect, "ratio": round(ratio, 3), "engine": eng,
            "rmsDb": round(audio_rms_db(chosen["path"]) or 0.0, 1), "silent": False,
            "outputs": [f["path"] for f in files], "truncated": bool(ratio and ratio < 0.8)}


def main():
    ap = argparse.ArgumentParser(
        description="语音克隆（双引擎：IndexTTS2 普通话/情绪参考 · VoxCPM2 方言/多语种）")
    ap.add_argument("--timbre", required=True, help="音色样本音频（10~20s 干声最佳）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="口播文案（直接给）")
    g.add_argument("--text-file", help="口播文案文件（UTF-8）")
    ap.add_argument("--engine", default=TTS_ENGINE_DEFAULT, choices=list(TTS_ENGINES),
                    help="语音引擎：indextts2（默认，普通话+情绪参考）/ voxcpm2（方言/多语种）")
    ap.add_argument("--emo", help="情感参考音频（仅 indextts2 有效；给了要配 --emo-alpha）")
    ap.add_argument("--emo-alpha", type=float, default=0,
                    help="情绪参考权重（仅 indextts2；0=不参考 / 1=参考，默认 0）")
    ap.add_argument("--lora", help="[仅 voxcpm2] 方言/音色 LoRA 文件名，覆盖 node61.lora_name")
    ap.add_argument("--instruction", help="[仅 voxcpm2] 控制指令（风格/语气提示），写入 node60.control_instruction")
    ap.add_argument("--dialect", help="[仅 voxcpm2] 客户要的方言/语种，仅用于**核对官方覆盖清单**并打印结论"
                                     "（四川话/粤语/湖南话/日语…），不注入任何参数")
    ap.add_argument("--isolate-accent", action="store_true",
                    help="[仅 voxcpm2] 隔离模式：node60 ultimate_clone=false —— "
                         "音色锁住、口音交给文本（一个人说多种语言/方言时用），"
                         "代价是语速变快、偶发吐静音（脚本已内置静音自动重跑一次）")
    ap.add_argument("--out-dir", default="out/tts", help="产出目录")
    ap.add_argument("--api-key", required=False, help="API Key（不给则读 config.json / 技能 .apikey）")
    ap.add_argument("--instance", default=DEFAULT_INSTANCE, choices=list(INSTANCE_TYPES))
    ap.add_argument("--dry-run", action="store_true", help="只打印绑定，不真提交")
    ap.add_argument("--no-poll", action="store_true", help="提交后不轮询")
    ap.add_argument("--poll-minutes", type=int, default=60)
    a = ap.parse_args()

    if a.text:
        text = a.text
    else:
        tf = Path(a.text_file)
        if not tf.is_file():
            raise SystemExit(f"❌ 文案文件不存在：{tf}")
        text = tf.read_text(encoding="utf-8").strip()
        if not text:
            raise SystemExit(f"❌ 文案文件是空的：{tf}")
    key = a.api_key
    if not key:
        # 先看 config.json（本机统一口径），再回落技能根 .apikey
        cfg = Path(__file__).resolve().parent.parent / "config.json"
        if cfg.exists():
            try:
                key = str((json.loads(cfg.read_text(encoding="utf-8")) or {}).get("apiKey") or "").strip() or None
            except Exception:                                      # noqa: BLE001
                key = None
        if not key:
            kf = Path(__file__).resolve().parent.parent / ".apikey"
            key = kf.read_text(encoding="utf-8").strip() if kf.exists() else None
    r = clone(a.timbre, text, a.out_dir, a.emo, a.emo_alpha, key, a.instance,
              a.dry_run, a.no_poll, a.poll_minutes,
              engine=a.engine, lora=a.lora, instruction=a.instruction,
              dialect=a.dialect, isolate_accent=a.isolate_accent)
    print(json.dumps({k: v for k, v in r.items() if k != "spec"},
                     ensure_ascii=False, indent=2))
    return 0 if (a.dry_run or r.get("file")) else 2


if __name__ == "__main__":
    sys.exit(main())
