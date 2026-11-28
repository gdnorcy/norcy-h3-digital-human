# -*- coding: utf-8 -*-
"""双语音引擎路由回归 —— 2026-10-29 用户新需求：

    「之前的 TTS 它在面对这种方言效果不是太好，比如说像四川话、粤语、湖南话，
      那么这个 VOXCPM2 能很好的支持。」

所以本套件盯的不是"新引擎能跑"，而是三条**边界**（和 test_voice_direct 一个路子）：

  · **老期一个字节都不能变**：`episode.json` 里没有 `ttsEngine` 字段的历史期，
    必须继续按 `indextts2` 解释 —— 否则升级那天重跑老期，音色全换、客户直接炸；
  · **两条流的节点 id 完全不通**（A: 13/14/41/12 · B: 58/64/61/60），
    写错不报错、只是静默不生效（会念出工作流里那条示例文案）→ 必须逐项钉死；
  · **B 没有 emo_alpha 这一路**：拿 A 的 node12 往 B 上写等于往空气里注入，
    所以 `build_spec` 必须不给 emoAlpha、`build_node_info` 必须不注入。

零成本：不提交、不联网、不上传（全程 `dry=True` 或只调纯函数）。
"""
import json
import pathlib
import sys
import tempfile

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TOOLS))

import _env                                                              # noqa: E402
_env.rerun_if_shimmed()

SANDBOX = pathlib.Path(tempfile.mkdtemp(prefix="ttsengine_"))
_env.pin_clients_dir(SANDBOX)

import h3_common as HC                                                   # noqa: E402
import submit_h3 as SUB                                                  # noqa: E402
import tts_clone as TTS                                                   # noqa: E402

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("   ✅ " if cond else "   ❌ ") + name + (("   " + detail) if detail and not cond else ""))


TIMBRE = str(SANDBOX / "timbre.wav")
EMO = str(SANDBOX / "emo.wav")
for p in (TIMBRE, EMO):
    pathlib.Path(p).write_bytes(b"RIFF")          # 只当路径用，不上传、不读内容

TEXT = "老乡，还在用老办法砌砖建房？早就落后咯。"

print("\n▶ 1) 引擎常量与工作流 id")
check("两个引擎都登记了", set(HC.TTS_ENGINES) == {"indextts2", "voxcpm2"}, str(HC.TTS_ENGINES))
check("A 的 workflowId = 2100559046238621698",
      HC.TTS_ENGINE_META["indextts2"]["workflowId"] == "2100559046238621698")
check("B 的 workflowId = 2109593189056339970",
      HC.TTS_ENGINE_META["voxcpm2"]["workflowId"] == "2109593189056339970")
check("默认引擎是 indextts2", HC.TTS_ENGINE_DEFAULT == "indextts2")
check("只有 A 声明支持情绪参考",
      HC.TTS_ENGINE_META["indextts2"]["emo"] is True
      and HC.TTS_ENGINE_META["voxcpm2"]["emo"] is False)
check("只有 B 声明支持方言",
      HC.TTS_ENGINE_META["voxcpm2"]["dialect"] is True
      and HC.TTS_ENGINE_META["indextts2"]["dialect"] is False)

print("\n▶ 2) 期字段 ttsEngine（向后兼容是铁律）")
check("老期没有 ttsEngine → 按 indextts2", HC.tts_engine({"script": "x"}) == "indextts2")
check("ttsEngine 空串 → 按 indextts2", HC.tts_engine({"ttsEngine": ""}) == "indextts2")
check("ttsEngine 乱写 → 按 indextts2", HC.tts_engine({"ttsEngine": "gpt-sovits"}) == "indextts2")
check("ttsEngine=voxcpm2 → voxcpm2", HC.tts_engine({"ttsEngine": "voxcpm2"}) == "voxcpm2")
check("ttsEngine 大小写不敏感", HC.tts_engine({"ttsEngine": "VoxCPM2"}) == "voxcpm2")
check("tts_workflow_of 跟着引擎走",
      HC.tts_workflow_of({"ttsEngine": "voxcpm2"}) == "2109593189056339970")

print("\n▶ 3) build_spec：节点绑定必须逐项对上实锤表")
a = TTS.build_spec(TIMBRE, TEXT, EMO, 1.0, SANDBOX, engine="indextts2")
an = {(n["nodeId"], n["fieldName"]) for n in a["nodes"]}
check("A 打自己的流", a["workflowId"] == "2100559046238621698")
check("A 音色 → 13.audio", ("13", "audio") in an, str(an))
check("A 文案 → 14.value", ("14", "value") in an, str(an))
check("A 情绪参考 → 41.audio（给了才绑）", ("41", "audio") in an, str(an))
check("A 带 emoAlpha", a.get("emoAlpha") == 1.0, str(a.get("emoAlpha")))
check("A 的 spec.engine 落到了字段上", a.get("engine") == "indextts2")

b = TTS.build_spec(TIMBRE, TEXT, EMO, 1.0, SANDBOX, engine="voxcpm2")
bn = {(n["nodeId"], n["fieldName"]) for n in b["nodes"]}
check("B 打方言流", b["workflowId"] == "2109593189056339970")
check("B 音色 → 58.audio", ("58", "audio") in bn, str(bn))
check("B 文案 → 64.prompt（**不是** 14.value）", ("64", "prompt") in bn, str(bn))
check("B 绝不绑 A 的任何节点",
      not any(n.startswith(("13", "14", "41")) for n in
              {x[0] for x in bn} - {"58", "64"}), str(bn))
check("B 忽略 emo（没有这一路）", not any(x[1] == "audio" and x[0] == "41" for x in bn))
check("B 不给 emoAlpha", b.get("emoAlpha") is None, str(b.get("emoAlpha")))
check("B 默认不碰 lora_name（别瞎猜平台文件名）",
      not any(x[1] == "lora_name" for x in bn))

b2 = TTS.build_spec(TIMBRE, TEXT, None, 0, SANDBOX, engine="voxcpm2",
                    lora="voxcpm-sichuan.safetensors", instruction="四川话，语气热络")
b2n = {(n["nodeId"], n["fieldName"]): n["fieldValue"] for n in b2["nodes"]}
check("B 显式给了才写 61.lora_name",
      b2n.get(("61", "lora_name")) == "voxcpm-sichuan.safetensors", str(b2n))
check("B 显式给了才写 60.control_instruction",
      b2n.get(("60", "control_instruction")) == "四川话，语气热络", str(b2n))

print("\n▶ 4) build_node_info（dry）：绑出来的 nodeInfoList 必须与工作流对得上")
na = SUB.build_node_info(dict(a), {}, "dry", dry=True)
nb = SUB.build_node_info(dict(b), {}, "dry", dry=True)
check("A dry 出 5 项（音色+文案+情绪音频+两路 emo_alpha）", len(na) == 5,
      str([(x["nodeId"], x["fieldName"]) for x in na]))
check("A 的两路 emo_alpha 都注入了（只改一路会前半句带情绪、后半句回默认）",
      {"emo_alpha", "emo_alpha_s2"} <= {x["fieldName"] for x in na
                                        if str(x["nodeId"]) == "12"},
      str([x["fieldName"] for x in na if str(x["nodeId"]) == "12"]))
check("B dry 出 2 项（音色+文案）", len(nb) == 2, str([(x["nodeId"], x["fieldName"]) for x in nb]))
check("B dry 没有往 node12 注入 emo_alpha",
      not any(str(x["nodeId"]) == "12" for x in nb), str([x["nodeId"] for x in nb]))
check("B dry 文案落在 node 64.prompt",
      any(str(x["nodeId"]) == "64" and x["fieldName"] == "prompt" for x in nb))
check("B dry 音色被标成待上传",
      any(str(x["nodeId"]) == "58" and "待上传" in str(x.getValue if False else x.get("fieldValue"))
          for x in nb))

print("\n▶ 5) 顶层 prompt 注入要按引擎找对节点")
sa = {k: v for k, v in a.items()}
sa["prompt"] = "顶层文案"
ia = SUB.build_node_info(dict(sa), {}, "dry", dry=True)
check("A 顶层 prompt → node14.value",
      any(str(x["nodeId"]) == "14" and x["fieldName"] == "value" for x in ia))
sb = {k: v for k, v in b.items()}
sb["nodes"] = [n for n in b["nodes"] if not (n["nodeId"] == "64")]      # 故意留空，让注入生效
sb["prompt"] = "顶层文案"
ib = SUB.build_node_info(dict(sb), {}, "dry", dry=True)
check("B 顶层 prompt → node64.prompt",
      any(str(x["nodeId"]) == "64" and x["fieldName"] == "prompt" for x in ib),
      str([(x["nodeId"], x["fieldName"]) for x in ib]))

print("\n▶ 6) 下载过滤：B 那条流的图像 zip 不许被拖下来")
import inspect
sig = inspect.signature(SUB.poll_and_fetch)
check("poll_and_fetch 支持 exts 过滤", "exts" in sig.parameters, str(sig))
check("tts_clone 声明了音频后缀白名单",
      set(TTS.AUDIO_EXTS) >= {".flac", ".wav", ".mp3"}, str(TTS.AUDIO_EXTS))
check("zip 不在白名单里", ".zip" not in TTS.AUDIO_EXTS)

print("\n▶ 7) 新期必须把引擎写进 episode.json")
ep = {"script": TEXT, "voiceMode": "clone", "ttsEngine": "voxcpm2",
      "ttsLora": "", "ttsInstruction": ""}
check("tts_engine 读得回来", HC.tts_engine(ep) == "voxcpm2")
check("空 ttsLora 不该被写进 spec 的可选位",
      all(n["fieldName"] != "lora_name" for n in
          TTS.build_spec(TIMBRE, TEXT, None, 0, SANDBOX, engine="voxcpm2",
                         lora=(ep.get("ttsLora") or None))["nodes"]))

print("\n▶ 8) 方言/语种覆盖面（官方清单 9 方言 / 30 语种）")
check("官方 9 种方言齐了", len(HC.VOXCPM2_DIALECTS) == 9, str(HC.VOXCPM2_DIALECTS))
check("官方 30 种语言齐了", len(HC.VOXCPM2_LANGUAGES) == 30, str(len(HC.VOXCPM2_LANGUAGES)))
for kw in ("四川话", "粤语", "吴语", "东北话", "河南话", "陕西话", "山东话", "天津话", "闽南话"):
    check(f"{kw} 判为支持的方言", HC.voxcpm2_coverage(kw)["kind"] == "dialect")
check("别名 重庆话 → 归一到四川话", HC.voxcpm2_coverage("重庆话")["name"] == "四川话")
check("别名 白话 → 归一到粤语", HC.voxcpm2_coverage("白话")["name"] == "粤语")
check("别名 上海话 → 归一到吴语", HC.voxcpm2_coverage("上海话")["name"] == "吴语")
# 🔴 这条是本版最该守住的：客户点名要、但官方真的没有 —— 不许当成"支持"糊过去
check("湖南话 判为**不支持**（官方 9 种里没有湘语）",
      HC.voxcpm2_coverage("湖南话")["kind"] == "unsupported",
      str(HC.voxcpm2_coverage("湖南话")))
check("湘语/长沙话 同样判不支持",
      HC.voxcpm2_coverage("湘语")["kind"] == "unsupported"
      and HC.voxcpm2_coverage("长沙话")["kind"] == "unsupported")
check("不支持时 ok=False（不能返回 True 误导 agent）",
      HC.voxcpm2_coverage("湖南话")["ok"] is False)
check("认不出来 → ok=None（不当「不支持」处理）",
      HC.voxcpm2_coverage("火星话")["ok"] is None)
check("English → 归一英语", HC.voxcpm2_coverage("English")["name"] == "英语")
check("Chinese → 中文", HC.voxcpm2_coverage("Chinese")["name"] == "中文")
check("方言清单里不含湖南话", "湖南话" not in HC.VOXCPM2_DIALECTS)

print("\n▶ 9) 方言嗅探：只提示、不改引擎、普通话不误报")
_hit = HC.detect_dialect_hint("老细，呢个真系抵玩，我哋今日睇下先。")
check("粤语稿能认出来", _hit["hit"] and _hit["guess"] == "粤语", str(_hit))
check("四川话稿能认出来",
      HC.detect_dialect_hint("这个巴适得很，安逸，我晓得咋个整。")["guess"] == "四川话")
check("东北话稿能认出来",
      HC.detect_dialect_hint("老铁，你咋整的，这玩意儿贼拉得劲。")["guess"] == "东北话")
# 误报是这套机制的生死线：报了不该报的，人就开始无视提示
check("普通话稿不报", not HC.detect_dialect_hint(
    "一年营业收入七千五百万，账上其他应收款七个多亿。")["hit"])
check("普通话里夹一个「嘛」（引用口吻）不报", not HC.detect_dialect_hint(
    "他说嘛，这事儿得慢慢来。")["hit"])
check("太短的文本不判", not HC.detect_dialect_hint("好的")["hit"])
check("空文案不炸", HC.detect_dialect_hint("")["hit"] is False)
check("提示里给出了可执行的下一步",
      "--tts-engine voxcpm2" in _hit["message"] and "--tts-dialect" in _hit["message"],
      _hit["message"])
# 结构守卫：提示块里**不许**出现改写 ttsEngine 的语句（只能是 print）
_src = (TOOLS / "new_episode.py").read_text(encoding="utf-8")
_hint_block = _src.split("方言提示")[-1][:600]
check("提示块不写 episode 字段（纯 print）",
      '"ttsEngine"] =' not in _hint_block and "ttsEngine'] =" not in _hint_block,
      _hint_block[:200])
check("new_episode 提供 --no-dialect-hint 开关", "--no-dialect-hint" in _src)

print("\n" + "=" * 70)
if FAIL:
    print(f"❌ 失败 {len(FAIL)} / 通过 {len(OK)}")
    for f in FAIL:
        print("   ·", f)
    sys.exit(1)
print(f"✅ 全部通过（{len(OK)} 项）—— 双引擎路由没有回退老行为")
sys.exit(0)
