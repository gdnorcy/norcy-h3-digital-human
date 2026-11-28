#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
h3_common.py — NORCY H3 数字人口播版 公共层（音节 / 时长 / 画幅 / 路径 / 落盘）

被以下工具共用，保证同一套口径：
  plan_cuts.py      语音 → 语义切割（每段 ≤DUR_MAX，默认 20s、不切断语句）
  build_prompt.py   节点绑定 + 机械自检（prompt 由 agent 手写，脚本只做校验）
  tts_clone.py      IndexTTS2 语音克隆（提交 / 轮询 / 下载）
  h3_studio.py      常驻进程（阶段机 / 队列 / 轮询 / 下载）
  concat_by_order.py 按序合并
  new_episode.py    建期

铁律口径（用户 2026-09-17 定，与 H3 定制版共用）
--------------------------------------------------
· 语速目标 4.8 音节/s；下限 3.5（念完剩空档 → H3 自加戏）；上限 5.5（必吞字）
· 单次生成硬上限 **20.0s**（2026-11-25 实测，plus 实例）—— 471/522 帧稳过，675 帧（26.6s）
  必报 `torch.OutOfMemoryError @ SelfLiftAvatarH3Sampler`；要更长只能换 ultra 或降分辨率
· 音节数 = 汉字数 + 阿拉伯数字展开后的中文读音音节（"24" = 二十四 = 3）
· 🔴 **本版时长 = 音频片段实际时长**（不是按文案反算）——
  H3 那边 node85.duration 与 node71 的帧数都由音频真实长度驱动，
  填估算值会截断尾音或留空档。反算公式仅用于「这句塞不塞得进上限」的预警。

与 H3 定制版的根本差异
----------------------
| 维度 | 定制版 | 本版（通用版） |
|---|---|---|
| 工作流 | 2099761270269505537 | **2102004118796718081** |
| 图槽 | 4 个（14/13/68/73） | **1 个（node 36）** |
| 音频 | node 115（音色样本 或 本段音轨） | **node 34（恒为 1:1 复用的本段音轨）** |
| prompt | node 65 | **node 95** |
| duration | node 17 | **node 85** |
| 画幅 | node 11 | **node 61** |
| 音频来源 | 客户提供 | **IndexTTS2 语音克隆生成 → 语义切割** |
| prompt 来源 | 脚本模板机械生成 | **agent 手写（h3-prompt-writing）** |

出片流换代（2026-09-21）
------------------------
2026-09-21 起出片流换成 **Minimax H3 Selflift 数字人NORCY调优版
（`2102004118796718081`）**。与上一版的差异**只有两处**：
**workflowId** 与 **提示词槽 `89` → `95`**；其余槽位号（34/36/61/85/71）一字未动。
新流多了 `SelfLiftAvatarH3Sampler`（**node 78**）做分阶段上采样 →
⚠️ **显存压力更大**，`805 / torch.OutOfMemoryError` 风险上升。
🔴 换流时**必须同步迁移「未完成期」`episode.json` 里的 `workflowId`** ——
提交路径是 `e.get("workflowId") or H3_WORKFLOW_ID`，**期内的值优先**；
只改常量不改期数据 → 新节点(95) 配旧流 → 必 `803`。
"""

import json
import math
import os
import re
import shutil
import sys
from pathlib import Path


def patch_stdio():
    """让 `print()` 永远不因编码崩掉（Windows 中文环境的经典地雷）。

    🔴 实锤事故（2026-09-18 首跑验证）：客户双击 `启动看板.bat`，窗口几秒后自己关了，
       8787 连不上。`studio.log` 里的崩栈是：

           UnicodeEncodeError: 'gbk' codec can't encode character '\\u25b6'
             h3_studio.py:945 in loop → log("▶ 后台启动 …") → print(line)
             h3_studio.py:1503 in main → print("🎬 数字人成片台已启动")

       根因：`--background` 用 `DETACHED_PROCESS` 起子进程（**没有控制台**），stdout 落到
       日志文件句柄上。此时 Python 按 **locale 编码**（简体中文 = GBK/cp936）建 sys.stdout，
       `▶`（U+25B6）、`✅`、`🎬`（U+1F3AC）全都编不出来 → 抛异常。
       后台线程死在第一行日志上，主线程紧接着死在「已启动」那行 → **进程直接退出**，
       端口根本没来得及 serve_forever。表现就是「黑窗口一闪、浏览器打不开」，且**没有任何提示**。

       注：`.bat` 里的 `chcp 65001` **救不了**它 —— chcp 只改控制台代码页，而 DETACHED 子进程
       压根没有控制台。只有 `PYTHONIOENCODING` / `PYTHONUTF8` 才真正决定子进程的 stdio 编码。

    这里只把 `errors` 改成 `replace`，**不动 `encoding`**：
      · 控制台场景 → 保持本机代码页（中文照旧正常显示，个别符号降级成 `?`）；
      · 重定向场景 → 不崩，日志里那几行符号变 `?`。
    真正需要**完整 UTF-8** 的场合（后台子进程写 studio.log）由 `spawn_env()` 兜：
    显式给子进程 `PYTHONUTF8=1` + `PYTHONIOENCODING=utf-8:replace`，日志里中文与符号就全对。

    幂等，可重复调用。
    """
    for st in (sys.stdout, sys.stderr):
        try:
            if hasattr(st, "reconfigure"):
                st.reconfigure(errors="replace")
        except Exception:                                       # noqa: BLE001
            pass


def spawn_env():
    """后台子进程用的环境变量：强制 UTF-8，且永不因编码抛异常。

    与 `patch_stdio()` 的区别：`patch_stdio()` 只是"不崩"，本函数是"内容还完全正确"。
    子进程的 stdout 直接写 `studio.log`（UTF-8 打开），所以子进程也必须说 UTF-8，
    否则中文会变成乱码字节混进日志。

    🔴 2026-11-07 改（**安全审计整改**）：**不再摘宿主的任何环境变量**。
    以前这里会 `pop` 掉 `CODEBUDDY_TOOL_CALL_ID` / `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`
    —— 那是在**绕过宿主的批量删除守卫**（守卫的明确前提就是这俩，缺一个就不拦）。
    作者当初是为了躲一个真事故：守卫计数超阈值（50）后 `Path.unlink()` 抛 `SystemExit(1)`
    → `concat_by_order.concat()` 里紧跟 ffmpeg 的 `tmp.unlink()` 被拦
    → `/api/merge` 返 500 而 100MB 成片其实已经生成好。

    ✅ 现在的修法是**把删除这条腿做结实**，而不是把守门人赶走：
      · 所有临时文件删除一律走 `safe_unlink()` / `safe_rmtree()`（吞 `(Exception, SystemExit)`）；
      · 「删不掉」最多留个垃圾文件，绝不允许升级成「主流程失败」。
    这样守卫该拦还是拦（用户文件依旧不会被子进程批量真删），产线也不再因它崩。

    ⚠️ 本函数只改**子进程的副本**，从不触碰宿主进程自己的 `os.environ`。
    """
    import os
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8:replace"
    return env

# ---------------- 常量 ----------------
SPEED_TARGET = 4.8          # 目标语速（音节/秒）
SPEED_MIN = 3.5             # 低于此值 → 念完剩空档，H3 会在空档里自加戏
SPEED_WARN = 5.2            # 高于此值 → 偏快
SPEED_MAX = 5.5             # 硬极限 → 必吞字
DUR_MIN = 3.0               # 单次生成最短（再短动作展不开）
# ★ 单段上限（2026-11-25 用户定：按 20s 切割）
#    默认 20.0s —— 不是拍脑袋的数字，是当天实测出来的 plus 实例可用上限：
#      471 帧(18.31s) ✅ / 522 帧(20.46s) ✅ / 675 帧(26.63s) ❌OOM
#    仍可用环境变量覆盖：H3_DUR_MAX=15 回到旧口径、=30 做长镜头试验。
#    只影响「切割上限 + 自检阈值 + 音节估算」，不改工作流、不改节点。
DUR_MAX = float(os.environ.get("H3_DUR_MAX") or 20.0)
DUR_STEP = 0.5
MAX_SYLLABLES = int(DUR_MAX * SPEED_TARGET)      # 72 —— 一条能装下的最大音节数

# ==================== 工作流 ====================
H3_WORKFLOW_ID = "2120426576910307330"           # 现役 H3 出片流（单图槽 · 33 节点）；当前 key 只授权本流
TTS_WORKFLOW_ID = "2100559046238621698"          # NORCY自用IndexTTS2带情绪参考
WORKFLOW_ID = H3_WORKFLOW_ID                     # 兼容旧调用点
INSTANCE_TYPES = ("plus", "ultra")               # create 顶层 instanceType
DEFAULT_INSTANCE = "plus"

# ==================== 语音来源模式（2026-09-23 新增）====================
# 🔴 用户原话：「我想新增按用户上传语音进行朗读，就是不用走 TTS，
#    直接开始切割用户上传的语音。所以用户提交素材的时候，你要询问一下，语音的作用。」
#
#   clone  —— 用户给的是**音色样本**（10~20s 参考音）→ 云端语音克隆出整条语音（原来唯一的路）
#   direct —— 用户给的是**成品语音**（他自己念好的整条）→ 不走克隆，直接反听/切割
#
# ⚠️ 老数据没有 `voiceMode` 字段 → 一律按 clone 解释（升级绝不能改变既有期的行为）。
VOICE_CLONE = "clone"
VOICE_DIRECT = "direct"
VOICE_MODES = (VOICE_CLONE, VOICE_DIRECT)


def voice_mode(ep) -> str:
    """这一期走哪条语音路。缺字段/值不认 → clone（向后兼容）。"""
    v = str(((ep or {}).get("voiceMode")) or "").strip().lower()
    return v if v in VOICE_MODES else VOICE_CLONE


def is_direct_voice(ep) -> bool:
    return voice_mode(ep) == VOICE_DIRECT

# ==================== 节点映射（2026-09-17 线上只读探针 + api.json 双实锤）====================
# H3 通用版流
H3_NODES = {
    "audio":   ("34", "audio"),        # LoadAudio            本段口播音轨（1:1 复用）
    "image":   ("36", "image"),        # LoadImage            形象照（全流唯一图槽）
    "aspect":  ("61", "aspect_ratio"),  # ResolutionSelector   画幅
    "prompt":  ("95", "value"),        # PrimitiveStringMultiline
    "duration": ("85", "duration"),     # TrimAudioDuration
    "length":  ("71", "expression"),    # ComfyMathExpression   由 node73 音频长度自动算帧
    "seed":    ("102", "seed"),        # SelfLiftAvatarH3Sampler 生成种子（钉死 → 段间色温一致）
}

# ★ 钉死生成种子（2026-11-13 实锤）：node 102 的 `seed` 是**生成期唯一噪声源**，
#   不注入 → 上游每次提交随机化 seed → 同输入重跑色差、段间背景色温漂移。
DEFAULT_H3_SEED = 1075276830125258     # 取线上默认值（探针实锤），避免乱挑值触发未知构图偏移
# TTS 语音克隆流（引擎 A：IndexTTS2）
TTS_NODES = {
    "timbre":  ("13", "audio"),        # LoadAudio            音色样本
    "text":    ("14", "value"),        # PrimitiveStringMultiline  口播文案
    "emo":     ("41", "audio"),        # LoadAudio            情感参考音频（可选）
    "alpha":   ("12", "emo_alpha"),    # IndexTTS2Run         情绪参考权重（0=不参考 / 1=参考）
    "alpha2":  ("12", "emo_alpha_s2"),
}

# ==================== 语音克隆引擎（2026-10-29 新增第二引擎）====================
# 🔴 用户原话：「之前的 TTS 它在面对这种方言效果不是太好，比如说像四川话、粤语、湖南话，
#    那么这个 VOXCPM2 能很好的支持」→ 于是**不做"换掉上一代"，而是"两个引擎并存、按需路由"**。
#
#   indextts2 —— 引擎 A（老路，默认）。普通话口播 + **情绪参考**（node 41 + emo_alpha）是它的强项。
#                音色样本/情绪参考都会被 AudioCrop 裁到前 12s；文案受 max_mel_tokens=1500 约束（≈60s）。
#   voxcpm2   —— 引擎 B（新路）。**方言 / 多语种**是它的强项（四川话、粤语、湖南话等），
#                靠 `ultimate_clone=true` + 参考音做音色克隆，参考音会被 Qwen3-ASR 先转写一遍。
#                没有 emo_alpha 这一路 → 情绪只能靠文案标点和 control_instruction 带。
#
# ⚠️ 向后兼容铁律：老期没有 `ttsEngine` 字段 → 一律按 indextts2 解释。
#    升级绝不能改变既有期的行为（否则重跑老期会静默换模型，音色全变）。
TTS_ENGINE_INDEXTTS2 = "indextts2"
TTS_ENGINE_VOXCPM2 = "voxcpm2"
TTS_ENGINES = (TTS_ENGINE_INDEXTTS2, TTS_ENGINE_VOXCPM2)
TTS_ENGINE_DEFAULT = TTS_ENGINE_INDEXTTS2

TTS_ENGINE_META = {
    TTS_ENGINE_INDEXTTS2: {
        "label": "IndexTTS2 · 普通话 + 情绪参考",
        "workflowId": TTS_WORKFLOW_ID,
        "nodes": TTS_NODES,
        "emo": True,          # 支持情绪参考
        "dialect": False,     # 方言能力弱
        "textLimit": 400,     # 建议字数上限（max_mel_tokens=1500 的实测口径）
        "speed": 4.8,         # 预估语速（音节/秒）—— 实测口径，用于"是否被截断"的对照组
        "note": "普通话语口播首选；有情绪参考音频时只有它能用。",
    },
    TTS_ENGINE_VOXCPM2: {
        "label": "VoxCPM2 · 方言 / 多语种",
        "workflowId": "2109593189056339970",   # 2026-10-29 线上只读探针 + api.json 双实锤
        "nodes": {
            "timbre": ("58", "audio"),                  # LoadAudio       音色样本
            "text":   ("64", "prompt"),                 # CR Prompt Text  口播文案
            "lora":   ("61", "lora_name"),              # LoadModel       方言/音色 LoRA（可选覆盖）
            "instr":  ("60", "control_instruction"),     # VoxCPM Generate 控制指令（可选）
        },
        "emo": False,
        "dialect": True,
        "textLimit": 400,
        # 🔴 2026-10-29 实测：同一段 60 音节文案，A 出来 12.5s（4.8 音节/s），
        #    B 出来 18.08s（3.32 音节/s）—— 方言/带语气词就是念得慢。
        #    不校准的话 ratio 恒定 1.45，会被误判成"异常偏慢"，
        #    而真正该抓的"尾部被截断（ratio<0.8）"反而被这层噪音盖住。
        "speed": 3.4,
        "note": "方言（四川话/粤语/湖南话等）、多语种首选；没有 emo_alpha 这一路。",
    },
}


def tts_engine(ep) -> str:
    """这一期用哪个语音引擎。缺字段/值不认 → indextts2（向后兼容）。"""
    v = str(((ep or {}).get("ttsEngine")) or "").strip().lower()
    return v if v in TTS_ENGINES else TTS_ENGINE_DEFAULT


# ==================== VoxCPM2 覆盖面（官方清单，2026-10-29 查证）====================
# 来源：ModelScope 模型卡 `OpenBMB/VoxCPM2` + 官方项目站 + GitHub SKILL 三处口径一致。
# 🔴 这张表存在的唯一理由：**agent 接活时要能当场回答"这个方言支不支持"**，
#    而不是拍脑袋说"能"。尤其是客户常点名的 **湖南话/湘语 —— 官方 9 种里没有**。
# 详细说明与话术见 `references/voxcpm2-capabilities.md`。
VOXCPM2_DIALECTS = ("四川话", "粤语", "吴语", "东北话", "河南话", "陕西话", "山东话", "天津话", "闽南话")

# 常见叫法 → 官方名（顺序无所谓，查表用；key 统一小写去空格）
VOXCPM2_DIALECT_ALIASES = {
    "川话": "四川话", "川渝话": "四川话", "重庆话": "四川话", "四川": "四川话", "成都话": "四川话",
    "白话": "粤语", "广东话": "粤语", "广府话": "粤语", "粤": "粤语", "广东": "粤语",
    "上海话": "吴语", "苏州话": "吴语", "江浙话": "吴语", "吴": "吴语",
    "东北官话": "东北话", "东北": "东北话",
    "豫语": "河南话", "中原官话": "河南话", "河南": "河南话",
    "关中话": "陕西话", "陕西": "陕西话",
    "鲁语": "山东话", "山东": "山东话",
    "天津": "天津话",
    "福建话": "闽南话", "台语": "闽南话", "厦门话": "闽南话", "闽南": "闽南话",
}

# 客户会问、但官方 9 种里**真的没有**的（要如实说，别硬接）
VOXCPM2_DIALECT_UNSUPPORTED = {
    "湖南话": "九种里没有湘语，只能近似",
    "湘语": "九种里没有湘语，只能近似",
    "长沙话": "九种里没有湘语，只能近似",
    "客家话": "九种里没有客家话",
    "潮州话": "九种里没有潮汕话，可试闽南话但不保证像",
    "潮汕话": "九种里没有潮汕话，可试闽南话但不保证像",
    "温州话": "属吴语区但口音差异极大，可试吴语",
    "甘肃话": "不在清单，按普通话或就近方言试",
    "宁夏话": "不在清单，按普通话或就近方言试",
    "新疆话": "不在清单，按普通话或就近方言试",
    "云南话": "不在清单，可试四川话近似",
    "贵州话": "不在清单，可试四川话近似",
    "广西话": "不在清单，白话≈粤语，可试粤语",
}

VOXCPM2_LANGUAGES = (
    "中文", "英语", "日语", "韩语", "法语", "德语", "西班牙语", "意大利语", "俄语", "葡萄牙语",
    "阿拉伯语", "印地语", "泰语", "越南语", "土耳其语", "荷兰语", "波兰语", "希腊语", "希伯来语",
    "印尼语", "马来语", "芬兰语", "挪威语", "瑞典语", "丹麦语", "缅甸语", "高棉语", "老挝语",
    "斯瓦希里语", "他加禄语",
)
VOXCPM2_LANGUAGE_ALIASES = {
    "chinese": "中文", "mandarin": "中文", "汉语": "中文", "普通话": "中文", "国语": "中文",
    "english": "英语", "英文": "英语", "en": "英语",
    "japanese": "日语", "日文": "日语", "ja": "日语",
    "korean": "韩语", "韩文": "韩语", "ko": "韩语",
    "spanish": "西班牙语", "es": "西班牙语", "french": "法语", "fr": "法语",
    "german": "德语", "de": "德语", "italian": "意大利语", "it": "意大利语",
    "russian": "俄语", "ru": "俄语", "portuguese": "葡萄牙语", "pt": "葡萄牙语",
    "arabic": "阿拉伯语", "ar": "阿拉伯语", "hindi": "印地语", "hi": "印地语",
    "thai": "泰语", "th": "泰语", "vietnamese": "越南语", "vi": "越南语",
    "turkish": "土耳其语", "tr": "土耳其语", "dutch": "荷兰语", "nl": "荷兰语",
    "polish": "波兰语", "greek": "希腊语", "hebrew": "希伯来语", "indonesian": "印尼语",
    "malay": "马来语", "finnish": "芬兰语", "norwegian": "挪威语", "swedish": "瑞典语",
    "danish": "丹麦语", "burmese": "缅甸语", "khmer": "高棉语", "lao": "老挝语",
    "swahili": "斯瓦希里语", "tagalog": "他加禄语",
}


def voxcpm2_coverage(term):
    """问「这个方言/语言 VoxCPM2 支不支持」。

    返回 dict：
      kind    —— "dialect"（官方 9 种方言之一）/ "language"（30 语种之一）
                 / "unsupported"（明确不在官方清单）/ "unknown"（认不出来）
      ok      —— True / False / None（认不出来时 None，别当"不支持"处理）
      name    —— 归一化后的官方名（能认出来时）
      message —— 直接可念给客户听的一句话
    """
    raw = str(term or "").strip()
    if not raw:
        return {"kind": "unknown", "ok": None, "name": "", "message": "没给方言/语种"}
    key = raw.replace(" ", "").replace("语", "语")          # 保形，仅去空格
    k = key.lower()

    for d in VOXCPM2_DIALECTS:
        if d == key or d.lower() == k:
            return {"kind": "dialect", "ok": True, "name": d,
                    "message": f"{d} 是官方支持的 9 种中文方言之一，直接用（无需语言标签）"}

    canon = VOXCPM2_DIALECT_ALIASES.get(key) or VOXCPM2_DIALECT_ALIASES.get(k)
    if canon:
        return {"kind": "dialect", "ok": True, "name": canon,
                "message": f"{raw} → 按官方「{canon}」处理，属支持的 9 种之一"}

    for d, why in VOXCPM2_DIALECT_UNSUPPORTED.items():
        if d == key:
            return {"kind": "unsupported", "ok": False, "name": key,
                    "message": f"{raw} **不在官方 9 种方言里**（{why}）。"
                               f"先如实告知客户，不要打包票；再用「方言文字 + 音色样本」试一条给他试听"}

    for lg in VOXCPM2_LANGUAGES:
        if lg == key:
            return {"kind": "language", "ok": True, "name": lg,
                    "message": f"{lg} 是官方支持的 30 种语言之一，直接用（无需语言标签）"}
    canon = VOXCPM2_LANGUAGE_ALIASES.get(key) or VOXCPM2_LANGUAGE_ALIASES.get(k)
    if canon:
        return {"kind": "language", "ok": True, "name": canon,
                "message": f"{raw} → 按官方「{canon}」处理，属支持的 30 种之一"}

    return {"kind": "unknown", "ok": None, "name": "",
            "message": f"「{raw}」不在官方登记的 9 方言 / 30 语种里，无法确认 —— "
                       f"按普通话或就近方言试一条，务必让客户试听"}


def tts_engine_meta(engine) -> dict:
    return TTS_ENGINE_META.get(engine) or TTS_ENGINE_META[TTS_ENGINE_DEFAULT]


# ==================== 文案的方言特征嗅探（2026-10-29，**只提示、不下结论**）====================
# 🔴 为什么要有它：`--tts-engine` 不传时默认 indextts2，代码里**没有任何一处会看文案是不是方言**。
#    于是「agent 忘了问 + 客户没说 + 文案满是方言词」→ 静默走普通话，
#    客户听到「带口音的普通话」，返工重跑一轮克隆。这种事前 5 秒、事后一轮。
#
# ⚠️ 设计上的三条自律（很重要，别改成"自动切换"）：
#   1. **只打印提示，绝不自动改引擎** —— 宁可多问一句，不可自作聪明换模型（换错=白跑还毁音色）。
#   2. **只收高辨识度的标记**，宁缺勿滥。`嘛 / 咧 / 俺 / 咋 / 中` 这类普通话里也常见的词**一律不要**，
#      否则每稿都报，提示就变成噪音，人就开始无视它。
#   3. **认不出就不猜**（guess 为空）—— 方言很多种，胡乱归类比不归类更糟。
DIALECT_MARKERS = {
    # 粤语：这批字普通话几乎不用，命中即高置信
    "粤语": {
        "strong": ("咗", "啲", "唔", "睇", "咁", "嘅", "嗰", "冇", "喺", "佢", "嚟", "哋", "乜", "啱"),
        "medium": ("老细", "搞掂", "得闲", "靓仔", "靓女"),
    },
    # 四川/重庆：词汇辨认，语气词只做辅助（咯/噻/撒 在别处方言也常见）
    "四川话": {
        "strong": ("巴适", "安逸", "晓得", "啷个", "咋个", "要得", "瓜娃子", "幺儿", "雄起", "摆龙门阵"),
        "medium": ("噻", "撒", "老表"),
    },
    # 东北
    "东北话": {
        "strong": ("咋整", "老铁", "得劲", "嘎哈", "贼拉", "忽悠", "整明白", "埋汰"),
        "medium": ("俺们",),
    },
    # 吴语（上海/苏州）
    "吴语": {
        "strong": ("侬", "阿拉", "覅", "囡", "屋里厢", "白相"),
        "medium": ("老灵", "灵光"),
    },
    # 闽南（福建/台语）
    "闽南话": {
        "strong": ("阮兜", "厝内", "毋通", "恁", "食饱未"),
        "medium": ("拢是",),
    },
}


def detect_dialect_hint(text):
    """扫文案里的方言特征。返回 dict，**只用于提示**：

        hit     —— 是否命中（True 才值得提醒）
        guess   —— 猜到的方言名（认不出为空串，不要瞎猜）
        markers —— 命中的具体标记（给 agent 解释用）
        message —— 可直接打印的一句提示（未命中为空串）
    """
    s = str(text or "")
    if len(s) < 6:
        return {"hit": False, "guess": "", "markers": [], "message": ""}

    best = ("", 0, [])
    for name, mk in DIALECT_MARKERS.items():
        hits = [w for w in mk["strong"] if w in s]
        med = [w for w in mk["medium"] if w in s]
        # 判据：强标记 ≥1，或 中标记 ≥2（单个中标记太容易是普通话用法）
        if not hits and len(med) < 2:
            continue
        score = len(hits) * 2 + len(med)
        if score > best[1]:
            best = (name, score, hits + med)

    if not best[0]:
        return {"hit": False, "guess": "", "markers": [], "message": ""}

    name, _, marks = best
    shown = "、".join(marks[:4])
    return {
        "hit": True, "guess": name, "markers": marks,
        "message": (f"这稿看起来像「{name}」（命中：{shown}）。"
                    f"→ 如果确实是方言：建期加 --tts-engine voxcpm2，"
                    f"并用 --tts-dialect {name} 核对官方覆盖清单；"
                    f"若其实是普通话（比如引用别人的话），忽略本条即可。"),
    }


def tts_workflow_of(ep) -> str:
    """这一期实际要打的工作流 id（按引擎取）。"""
    return tts_engine_meta(tts_engine(ep))["workflowId"]

# ★ 画幅枚举（RH ResolutionSelector 的 aspect_ratio）
#   节点只认**带英文后缀**的全值；写 "16:9" 会在参数校验阶段直接 FAILED。
#   实锤：2026-09-17 NORCY自述片两条任务 traceback 原文回传了这份清单。
ASPECT_ENUM = (
    "1:1 (Square)",
    "2:3 (Portrait Photo)",
    "3:2 (Photo)",
    "3:4 (Portrait Standard)",
    "4:3 (Standard)",
    "9:16 (Portrait Widescreen)",
    "16:9 (Widescreen)",
    "21:9 (Ultrawide)",
)
# 简写由枚举自动生成（"16:9" → "16:9 (Widescreen)"），再补中文别名
ASPECT_MAP = {e.split(" ", 1)[0]: e for e in ASPECT_ENUM}
ASPECT_MAP.update({
    "竖": "9:16 (Portrait Widescreen)", "竖屏": "9:16 (Portrait Widescreen)",
    "竖版": "9:16 (Portrait Widescreen)", "横": "16:9 (Widescreen)",
    "横屏": "16:9 (Widescreen)", "横版": "16:9 (Widescreen)",
    "方": "1:1 (Square)", "方形": "1:1 (Square)", "方屏": "1:1 (Square)",
})
DEFAULT_ASPECT = "9:16 (Portrait Widescreen)"


def resolve_aspect(a, default=DEFAULT_ASPECT, die_on_bad=True):
    """把 '16:9' / '横屏' / '16:9 (Widescreen)' 归一成 RH 枚举全值。

    必须在提交前过一遍：写简写会让任务在**参数校验阶段**就 FAILED
    （exception_type=prompt_outputs_failed_validation，节点根本没开跑）。
    """
    s = str(a or "").strip()
    if not s:
        return default
    if s in ASPECT_ENUM:
        return s
    if s in ASPECT_MAP:
        return ASPECT_MAP[s]
    low = s.lower()
    for k, v in ASPECT_MAP.items():
        if str(k).lower() == low:
            return v
    if die_on_bad:
        die(f"画幅 '{a}' 不是合法值。"
            f"可用写法：{' / '.join(sorted(ASPECT_MAP))}\n"
            f"RH 实际接受的：{' / '.join(ASPECT_ENUM)}")
    return default


def aspect_ratio_key(a):
    """取回纯比例形式 '16:9'（给 prompt 文案用，不用于提交）。"""
    return resolve_aspect(a).split(" ", 1)[0]


# ---------------- 画幅自动判定（从形象照） ----------------
# 纯标准库读图片头，不依赖 Pillow —— 客户机可能只有裸 Python。
def image_size(path):
    """读 PNG / JPEG / BMP / GIF / WebP 的 (width, height)；读不出返回 (0, 0)。"""
    import struct
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
                return int(w), int(h)
            if head[:2] == b"\xff\xd8":                       # JPEG：扫 SOFn 段
                f.seek(2)
                while True:
                    b = f.read(1)
                    while b and b != b"\xff":
                        b = f.read(1)
                    if not b:
                        return 0, 0
                    marker = f.read(1)
                    while marker == b"\xff":
                        marker = f.read(1)
                    if not marker:
                        return 0, 0
                    m = marker[0]
                    if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                        continue
                    ln = struct.unpack(">H", f.read(2))[0]
                    if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                        f.read(1)                             # precision
                        h, w = struct.unpack(">HH", f.read(4))
                        return int(w), int(h)
                    f.seek(ln - 2, 1)
            if head[:2] == b"BM":
                w, h = struct.unpack("<ii", head[18:26])
                return abs(int(w)), abs(int(h))
            if head[:6] in (b"GIF87a", b"GIF89a"):
                w, h = struct.unpack("<HH", head[6:10])
                return int(w), int(h)
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                fourcc = head[12:16]
                if fourcc == b"VP8X":
                    w = int.from_bytes(head[24:27], "little") + 1
                    h = int.from_bytes(head[27:30], "little") + 1
                    return w, h
                if fourcc == b"VP8 ":
                    w = struct.unpack("<H", head[26:28])[0] & 0x3FFF
                    h = struct.unpack("<H", head[28:30])[0] & 0x3FFF
                    return w, h
    except Exception:                                          # noqa: BLE001
        pass
    return 0, 0


# 各枚举的比例中点（用于「取最接近」）。1:1 / 3:4 这类跨越 1.0 的边界靠几何平均量度。
def _ratio_value(e):
    a, b = e.split(" ", 1)[0].split(":")
    return float(a) / float(b)


def pick_aspect_from_image(path, default=DEFAULT_ASPECT):
    """按形象照的宽高比选**最接近**的 RH 画幅枚举。

    用户 2026-09-17 定：「画面比例根据用户上传图片来选择，如果没有符合的就选接近的」。
    用对数距离而不是线性差 —— 0.5 与 2.0 是同一个"偏离一档"的量级。

    返回 (枚举值, 说明文本)。读不出尺寸 → 回落默认（竖版）。
    """
    w, h = image_size(path)
    if w <= 0 or h <= 0:
        return default, f"读不出图片尺寸（{Path(path).name}）→ 回落默认 {default}"
    r = w / h
    best = min(ASPECT_ENUM, key=lambda e: abs(math.log(r / _ratio_value(e))))
    exact = abs(r - _ratio_value(best)) / _ratio_value(best) < 0.02
    gap = abs(math.log(r / _ratio_value(best)))
    how = "完全匹配" if exact else f"最接近（偏离 {gap * 100:.1f}%）"
    return best, f"{w}×{h}（比例 {r:.3f}）→ {best} · {how}"

SENT_END = "。！？；…!?;"        # 句末标点 → 首选断点（绝不切断文案）
CLAUSE_END = "，,、：:"          # 从句标点 → 仅在单句超上限时才用

SKILL_DIR = Path(__file__).resolve().parent.parent


# ---------------- 音节 ----------------
def _int_syllables(v: int) -> int:
    """整数 → 中文读法音节数（24→3 / 200→2 / 85→3 / 1234→8）"""
    if v == 0:
        return 1
    if v >= 100000000:
        return _int_syllables(v // 100000000) + 1 + (_int_syllables(v % 100000000) if v % 100000000 else 0)
    if v >= 10000:
        return _int_syllables(v // 10000) + 1 + (_int_syllables(v % 10000) if v % 10000 else 0)
    s = str(v)
    n = len(s)
    units = {0: 0, 1: 1, 2: 1, 3: 2}             # 个/十/百/千 → 后缀音节数
    total = 0
    for i, ch in enumerate(s):
        d = int(ch)
        pos = n - i - 1
        if d == 0:
            continue
        if pos == 1 and d == 1:
            total += 1                            # "十几" 的「十」
        else:
            total += 1 + units.get(pos, 0)
    return max(1, total)


def _num_syllables(numstr: str) -> int:
    """阿拉伯数字串 → 音节数（支持 1.5 / 3.14 / 2026）"""
    try:
        if "." in numstr:
            a, b = numstr.split(".", 1)
            return _int_syllables(int(a or 0)) + 1 + sum(1 for c in b if c.isdigit())
        return _int_syllables(int(numstr))
    except Exception:                             # noqa: BLE001
        return max(1, len(numstr))


def _en_word_syllables(w: str) -> int:
    """英文词 → 近似音节数。

    🔴 为什么必须有它（2026-09-24 客户机升级报告 + 本机复现）：
    旧版 `syllables()` **只数汉字和阿拉伯数字**，纯英文字母串一律算 **0** ——
    而 `plan_cuts.make_units()` 里有 `if not syl_s: continue`，于是
    **纯英文行被整行丢掉**、中英混排的行被硬切歪，最要命的是**机械自检看不出来**
    （`<d>` 是照着错的 line 写的，逐字一致照样 PASS）→ 静默错配。

    实测（本机）：`syllables("English, AI, and going global.")` 旧版 = **0**。

    真实音节数要查词典（`En-glish`=2 / `glo-bal`=2），这里按**词长**粗估：
    ≤2 字母 → 1（AI / OK / so）｜3~5 → 2（and / going / video）｜≥6 → 3（English / global）。
    够用：音节数在本产线里只用于**估算时长与段边界**，真正的边界由音频静音吸附 + ASR 精修定。
    """
    n = len(re.sub(r"[^A-Za-z]", "", w))
    if n <= 2:
        return 1
    if n <= 5:
        return 2
    return 3


def syllables(text) -> int:
    """音节数 = 汉字数 + 阿拉伯数字展开音节 + **英文词近似音节**。

    ⚠️ **中文口径与旧版逐字节一致**（汉字计数、数字展开一个字都没动）——
    新增的只有英文那一项（旧版对字母串算 0，见 `_en_word_syllables` 的实锤说明）。
    所以对既有中文期的影响为零；对含英文的文案，预估时长反而更准了。
    """
    s = str(text or "")
    n = len(re.findall(r"[\u4e00-\u9fa5]", s))
    for m in re.finditer(r"\d+", s):
        n += _num_syllables(m.group(0))
    for m in re.finditer(r"[A-Za-z][A-Za-z']*", s):
        n += _en_word_syllables(m.group(0))
    return n


# ---------------- 时长 ----------------
def raw_dur(syl: int) -> float:
    """按语速反算的原始时长（不 clamp）—— 判断是否超上限时必须用这个"""
    if syl <= 0:
        return 0.0
    return math.ceil(syl / SPEED_TARGET / DUR_STEP) * DUR_STEP


def dur_of(syl: int) -> float:
    """落地时长（clamp 到 [3.0, DUR_MAX]）"""
    return min(DUR_MAX, max(DUR_MIN, raw_dur(syl)))


def speed_of(syl: int, dur: float) -> float:
    return (syl / dur) if dur > 0 else 0.0


def speed_flag(syl: int, dur: float) -> str:
    """✅ / ⚠偏慢 / ⚠偏快 / ❌超速"""
    v = speed_of(syl, dur)
    if v > SPEED_MAX:
        return "❌ 超速（必吞字）"
    if v > SPEED_WARN:
        return "⚠ 偏快"
    if v < SPEED_MIN:
        return "⚠ 偏慢（念完剩空档，H3 可能在空档里自加戏）"
    return "✅"


# ---------------- 音频 ----------------
def find_media_tool(name: str) -> str:
    """找 ffmpeg / ffprobe：PATH → 技能自带 bin/ffmpeg → 常见安装位置。

    🔴 2026-10-29 实锤（同一天踩了两次，都是它）：
       以前执行路径上只写 `shutil.which(name)`，而本机 ffmpeg 装在
       `C:\\Program Files\\ffmpeg\\bin`（**不在 PATH**）→ 两个后果：
       ① `audio_duration(flac)` 静默返回 0.0 → 日志打「实测时长 0.00s / 可能被截断」，
          明明 18.72s 的正常音频被报成"截断"，客户看到只会一脸问号；
       ② 看板点「确认切割」时 `split_audio.die()` 走 SystemExit 只杀掉处理线程、
          不回 HTTP 响应 → 前端拿到 `RemoteDisconnected`，表现成"点了没反应"。
       `bootstrap.find_ffmpeg()` 一直在找这几个位置，但**执行路径上的函数没用它** ——
       现在统一从这里取，别再各写一份。
    """
    import shutil as _sh
    p = _sh.which(name)
    if p:
        return p
    exe = name + (".exe" if os.name == "nt" else "")
    cands = [
        SKILL_DIR / "bin" / "ffmpeg" / "bin" / exe,
        SKILL_DIR / "bin" / "ffmpeg" / exe,
        SKILL_DIR / "bin" / exe,
        Path(r"C:\Program Files\ffmpeg\bin") / exe,
        Path(r"C:\ffmpeg\bin") / exe,
        Path(r"C:\Program Files (x86)\ffmpeg\bin") / exe,
    ]
    for c in cands:
        try:
            if c.exists():
                return str(c)
        except Exception:                                        # noqa: BLE001
            continue
    return ""


def audio_duration(path):
    """音频**真实**时长（秒）；读不出返回 0.0。

    🔴 这是本版最关键的数值 —— H3 的 node85.duration 必须等于它。
    填估算值会截断尾音，填长了会留空档给 H3 自加戏。
    wav 走内置 wave 模块；其它格式走 ffprobe（见 find_media_tool 的多路径兜底）。
    """
    import subprocess
    import wave as _wave
    p = Path(path)
    if not p.exists():
        return 0.0
    if p.suffix.lower() == ".wav":
        try:
            with _wave.open(str(p), "rb") as w:
                fr = w.getframerate()
                return (w.getnframes() / fr) if fr else 0.0
        except Exception:                                       # noqa: BLE001
            pass
    ff = find_media_tool("ffprobe")
    if not ff:
        return 0.0
    try:
        r = subprocess.run(
            [ff, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(p)],
            capture_output=True, text=True, timeout=30)
        return float((r.stdout or "").strip() or 0)
    except Exception:                                           # noqa: BLE001
        return 0.0


def audio_rms_db(path, seconds=60):
    """整条音频的 RMS 电平（dBFS）；读不出返回 None。

    🔴 为什么要这个东西（2026-11-13 实锤，别删）：
       VoxCPM2 的**隔离模式**（node60 `ultimate_clone=false`）会**偶发吐静音** ——
       平台照样回 SUCCESS、时长也正常，只有电平能看出来。
       实测：普通话段一次产出 2.88s、rms **-85.1dB** / peak -40.9dB（等于全静音），
       重跑一次即好。→ 入库/提交前用它兜底，**不能只看 SUCCESS + 时长**。

    为什么自己解 PCM 而不解析 ffmpeg 的 volumedetect：
       日志文本会跟着系统的 localization 变，而且进度行里也带 "I:"/"-15.7 LUFS"
       这类片段，正则很容易匹到别的数字（踩过）。直接解 s16le 算均方根最稳。
    `seconds` 只取前 N 秒，避免超长音频吃内存（口播一条几十秒，60s 足够判断）。
    """
    import array as _array
    import math as _math
    import subprocess
    p = Path(path)
    if not p.exists():
        return None
    ff = find_media_tool("ffmpeg")
    if not ff:
        return None
    try:
        r = subprocess.run(
            [ff, "-v", "error", "-i", str(p), "-t", str(seconds),
             "-f", "s16le", "-ac", "1", "-ar", "48000", "-"],
            capture_output=True, timeout=120)
    except Exception:                                           # noqa: BLE001
        return None
    buf = r.stdout or b""
    buf = buf[: len(buf) // 2 * 2]
    if not buf:
        return None
    a = _array.array("h")
    a.frombytes(buf)
    ms = sum(x * x for x in a) / max(len(a), 1)
    return 20 * _math.log10(max(_math.sqrt(ms), 1e-9) / 32768.0)


# 低于这个电平就当"静音"（正常口播 rms 在 -20 ~ -14 dBFS，静音产出实测 -85dB）
SILENT_DB = -45.0


def is_silent(path, thresh_db=SILENT_DB):
    """产出是不是静音。读不出电平（None）→ 返回 False，**不冤枉**正常音频。"""
    v = audio_rms_db(path)
    if v is None:
        return False
    return v < thresh_db


# ---------------- 情绪权重 ----------------
EMO_ALPHA_MAX = 1.5


def norm_emo_alpha(v):
    """情绪参考权重归一化 → float（0 = 不参考）。

    🔴 **绝对不要用 int() 收这个值**。本版支持连续权重（实跑需求：0.7），
       int(0.7) == 0 会把用户设的权重**静默吃掉**，表现为"传了情绪参考但完全没生效"，
       而且日志里显示 0 看着还挺合理，极难排查。
       历史事故：2026-09-17 首跑，用户 --emo-alpha 0.7 被截断为 0。

    合法区间 [0, EMO_ALPHA_MAX]（官方 0~1，留一点余量给 1.3 这类偏强设置）。
    """
    if v is None or v == "":
        return 0.0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if f != f:                                                  # NaN
        return 0.0
    return round(max(0.0, min(EMO_ALPHA_MAX, f)), 3)


# ---------------- 客户数据存放位置（可配置 · 2026-09-22 新增）----------------
# 🔴 为什么需要：`clients/` 会随出片无限变大 —— 实测 6 期 = **1.08 GB**
#    （技能包总量 1.085 GB，其中 clients 占 99%）。而技能包默认装在 C 盘，
#    用户机器 C 盘常见只剩十几 GB → 跑到某一天直接把系统盘撑爆。
#    所以「数据放哪」必须由用户决定，且**首次使用时就问**。
#
# 优先级（从高到低）：
#   ① 环境变量 `H3_CLIENTS_DIR`        —— 给高级用户/CI 用，临时覆盖
#   ② 技能目录 `.storage.json`          —— 便携部署：配置随技能包一起走
#   ③ 用户主目录 ~/.workbuddy/norcy-h3-storage.json
#      —— **默认写这里**，因为它不在技能目录内，**升级技能/覆盖安装不会把它冲掉**
#   ④ 内置默认 `SKILL_DIR/clients`      —— 完全没配置时的向后兼容
STORAGE_ENV = "H3_CLIENTS_DIR"
STORAGE_CFG_LOCAL = SKILL_DIR / ".storage.json"
STORAGE_CFG_HOME = Path.home() / ".workbuddy" / "norcy-h3-storage.json"


def load_storage_cfg() -> dict:
    """读存放目录配置。返回 {} 表示「用户还没设置过」。"""
    for p in (STORAGE_CFG_LOCAL, STORAGE_CFG_HOME):
        try:
            if p.exists():
                d = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(d, dict) and str(d.get("clientsDir") or "").strip():
                    d["_from"] = str(p)
                    return d
        except Exception:                                        # noqa: BLE001
            continue
    return {}


def save_storage_cfg(clients_dir_path, note: str = "", local: bool = False) -> Path:
    """写入存放目录配置。默认写用户主目录那份（抗技能更新覆盖）。"""
    target = STORAGE_CFG_LOCAL if local else STORAGE_CFG_HOME
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({
        "clientsDir": str(Path(clients_dir_path).resolve()),
        "note": note,
        "updatedAt": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def client_data_dir_configured() -> bool:
    return bool(os.environ.get(STORAGE_ENV) or load_storage_cfg().get("clientsDir"))


def clients_dir() -> Path:
    """客户数据根目录（可配置）。所有 `clients/<客户>/...` 都从这里派生。"""
    env = os.environ.get(STORAGE_ENV)
    if env and env.strip():
        return Path(env.strip()).expanduser()
    cfg = load_storage_cfg()
    if cfg.get("clientsDir"):
        return Path(str(cfg["clientsDir"])).expanduser()
    return SKILL_DIR / "clients"


def dir_size_bytes(p) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(p):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def free_gb(p) -> float:
    """p 所在盘的可用空间（GB）。取不到返回 -1。"""
    try:
        q = Path(p)
        while not q.exists() and q != q.parent:
            q = q.parent
        return shutil.disk_usage(str(q)).free / (1024 ** 3)
    except Exception:                                            # noqa: BLE001
        return -1.0


def is_on_system_drive(p) -> bool:
    """是否落在系统盘（Windows 看 %SystemDrive%，其余看 '/' 是不是根）。"""
    try:
        q = Path(p).resolve()
        sysdrive = os.environ.get("SystemDrive", "C:")
        return q.drive.upper().startswith(sysdrive.upper()[:2])
    except Exception:                                            # noqa: BLE001
        return False


def storage_status() -> dict:
    """给 agent / 首次使用提示用的一览。"""
    d = clients_dir()
    cfg = load_storage_cfg()
    return {
        "configured": client_data_dir_configured(),
        "dir": str(d),
        "source": (f"环境变量 {STORAGE_ENV}" if os.environ.get(STORAGE_ENV)
                   else (f"配置文件 {cfg['_from']}" if cfg.get("_from")
                         else "内置默认（技能目录内）")),
        "exists": d.exists(),
        "size_mb": round(dir_size_bytes(d) / 1048576, 1) if d.exists() else 0.0,
        "free_gb": round(free_gb(d), 1),
        "on_system_drive": is_on_system_drive(d),
    }


def client_dir(client: str) -> Path:
    return clients_dir() / client


def storage_first_use_hint() -> str:
    """首次使用提示：还没设置存放目录时返回一段给 agent 看的话，已配置则返回空串。

    接在「建客户 / 建期 / 开看板」这些**第一次必然经过**的入口打印，
    保证 agent 在用户第一次用这个技能时就会去问「数据放哪个盘」。
    """
    if client_data_dir_configured():
        return ""
    st = storage_status()
    return (
        "⚠️ 还没设置『客户数据存放目录』—— 现在用的是技能目录内的 clients/，\n"
        "   也就是跟着技能包一起躺在系统盘（C 盘）。\n"
        f"   出片很占空间：实测 6 期 ≈ 1.08 GB，当前已占 {st['size_mb']} MB；"
        f"所在盘只剩 {st['free_gb']} GB。\n"
        "   👉 【agent 请先问用户数据放哪个盘，再执行下面这条】\n"
        '      python tools/set_storage.py --dir "D:/你的目录" --move\n'
        "   （--move 会先完整复制、校验文件数与字节数，通过后才删源；不加 --move 只改设置不搬数据）"
    )


def episode_dir(client: str, episode: str) -> Path:
    return client_dir(client) / "episodes" / episode


def find_client_root(start=None) -> Path:
    """从当前目录向上找 clients/<客户>/episodes/<期>/ 的层，返回 (client_dir, episode_dir)。
    找不到就返回 (None, None)。"""
    p = Path(start or Path.cwd()).resolve()
    for cand in [p] + list(p.parents):
        if cand.parent.name == "episodes":
            return cand.parent.parent, cand
    return None, None


# ---------------- 落盘 ----------------
def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                        # noqa: BLE001
        raise SystemExit(f"[ERROR] JSON 解析失败 {p}: {e}")


def safe_unlink(p) -> bool:
    """删临时文件 —— **清理失败绝不允许把主流程判成失败**。返回是否删掉。

    🔴 铁律 27 的同源收口（2026-09-24 把漏网的两处补上：`plan_cuts` / `split_audio`）：
    宿主对 Python 子进程注入了**批量删除守卫**（per-turn 计数超阈值即拦），
    被拦时 `Path.unlink()` 抛的是 **`SystemExit(1)`**、不是 OSError ——
    `missing_ok=True` 只兜 FileNotFoundError，兜不住 SystemExit，而它**穿透一切 except Exception**。

    实测事故（2026-09-18）：`concat_by_order` 里紧跟 ffmpeg 拼接的那行 `tmp.unlink()`
    被拦 → `/api/merge` 返 500、`merge.status=failed`，而 100 MB 成片**其实早就生成好了**。
    同一个坑在 `plan_cuts.write_segments()` 尾部还有一份：切片已真切完，
    只在删临时分析 wav 时被拦 → **整个切割被判失败**（客户那边数据放在非工作区盘时更容易撞上）。

    临时文件删不掉最多留个垃圾，绝不能升级成"主流程失败"。
    （不吞 `KeyboardInterrupt`：那是用户按 Ctrl-C，得让他停下来。）
    """
    try:
        Path(p).unlink(missing_ok=True)
        return True
    except (Exception, SystemExit):                            # noqa: BLE001
        return False


def safe_rmtree(p) -> bool:
    """删临时目录 —— 同 `safe_unlink()` 的道理，但 `shutil.rmtree(ignore_errors=True)`
    只吞 OSError，**吞不住 `SystemExit`**（守卫被触发时 unlink 在 rmtree 内部抛它）。
    2026-11-07 安全整改配套：既然不再摘守卫变量，这类删除点必须自己扛住。"""
    import shutil
    try:
        shutil.rmtree(p, ignore_errors=True)
        return True
    except (Exception, SystemExit):                            # noqa: BLE001
        return False


def save_json(path, data, retries=4, retry_delay=0.06):
    """原子写 JSON（带短重试）。

    🔴 2026-09-18 追加短重试：Windows 上杀毒软件（Defender 实时保护）和搜索索引服务
    会在文件刚创建的**极短窗口**里锁住它，于是 `tmp.write_text` / `tmp.replace` 抛
    `PermissionError`（`[Errno 13]`，底层是 WinError 32 共享冲突）。

    这不是理论风险：本机实测 5 连跑就有 2 次撞上，报错形如
    `Permission denied: '…state.json.tmp'`，而 `/api/state` 会因此**整体**返回
    `{"ok": false, ...}` —— 看板拿不到状态。退让几十毫秒重试通常就能救回来。

    ⚠️ 仍然失败就**照原样抛出** —— 不掩盖真错误（磁盘满、路径不存在、权限真的不对）。
    也**不吞** `KeyboardInterrupt`（它不是 OSError）。
    """
    import time
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    last = None
    for i in range(max(1, int(retries))):
        try:
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(p)                        # 原子替换，避免半截文件被看板读到
            return p
        except OSError as ex:                     # PermissionError 是其子类 → 瞬时占用就退让重试
            last = ex
            time.sleep(retry_delay * (i + 1))     # 60 / 120 / 180ms，最坏多等约 0.36s
    raise last


def now_str():
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def die(msg, code=1):
    print(f"❌ {msg}")
    sys.exit(code)


def ok(msg):
    print(f"✅ {msg}")
