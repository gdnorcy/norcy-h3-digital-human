#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_prompt.py — episode.json → 每镜一份官方六段式英文 H3 prompt + nodeInfoList + 机械自检

范式（固定机位口播 · H3 通用版 · 单图槽）
--------------------------------
每个镜头 = **一个独立提交单元**：一份完整六段式 prompt + 一份节点绑定。
多镜之间各自独立生成，最后按客户选定顺序合并 —— 好处是单条重跑只花一条的钱。

六段式顺序固定（官方 Ref2VA）：
    subject_definitions / summary / retention_analysis /
    detailed_description / overall_soundscape / non_diegetic_music

两条硬约束（不可协商）
----------------------
· **0 引号**（官方 base-en §4.5：双引号 = 屏幕文字 = 字幕元凶）。
  🔴 **包括 `<d>` 台词容器内部的引号** —— 2026-09-18 首跑实锤：6 个成片里唯一出烧入
  字幕的那一镜，其 `<d>` 恰好是唯一带中文引号的。引号不发声，剥掉不影响口型/音频，
  所以 `write_prompts.py` 写入时会**自动剥**；自检第 7 条全篇查引号，防手改绕过。
· **0 自造约束块**（`CONSTRAINT` / `HAIRSTYLE LOCK` / `must remain` 等官方 refs 中 0 次出现）
· **机位必须静止**：写成 `locked off on a fixed tripod ... held completely steady`，
  不出现 orbit / pan / dolly / zoom / tracking / handheld 等运镜词（含 pans / zooming
  这类动词变位，词边界匹配，见 `CAM_MOVE_RE`）

第三件事：环境必须**写实**，不能只写"见图"
----------------------------------------
2026-09-18 实锤：同一镜重跑两次，提交参数**逐字节相同**，背景却从暗色影棚漂成
明亮白房间（上部背景灰度 130 vs 形象照 57）。→ H3 是参考图条件生成、**非首帧锁定**，
环境描述越空，模型越自由发挥。所以 `<Subject 2>` 必须有**具体锚点**
（`env_def()`：优先读 `ep["envDescEn"]`，否则用通用兜底句）。
⚠️ 锚点里**别写招牌上的文字** —— 那会引入引号，又踩字幕那条雷。

用法
----
    # 生成 + 自检（写 prompts.json 到 episode 目录）
    python tools/build_prompt.py clients/启元科技/episodes/第01期/episode.json

    # 只看 prompt 与自检，不写盘
    python tools/build_prompt.py <episode.json> --dry-run

    # 只导出某一镜
    python tools/build_prompt.py <episode.json> --shot s2

    # 生成 taskspec（单镜，供 submit_h3.py 直接提交）
    python tools/build_prompt.py <episode.json> --shot s1 --taskspec out/taskspec_s1.json

退出码：0 全部 PASS / 1 有 FAIL
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import (  # noqa: E402
    DEFAULT_ASPECT, DEFAULT_INSTANCE, DUR_MAX, INSTANCE_TYPES, SPEED_MAX, SPEED_MIN,
    SPEED_TARGET, WORKFLOW_ID, aspect_ratio_key, audio_duration, die, episode_dir,
    load_json, save_json, speed_of, syllables,
)

# 🔴 duration 与音频真实时长的容差（秒）。超过就判 FAIL —— 因为 H3 那边
#    node85.duration 决定"截断到多长"，node71 又按音频真实长度算帧数，
#    两者不一致会截断尾音或留空档（H3 会在空档里自加戏）。
DUR_MATCH_TOL = 0.15

# ---------------- 标准句（固定机位口播范式） ----------------
# 🔴 2026-09-26 改：原来写的是 `in a static medium shot`，两个问题：
#    ① **没有官方口径** —— H3 官方运镜词表（base-en/ref-en §4.3）对"镜头不动"的定义词是
#       `Static Shot — The camera position and lens remain still`；`locked off … static
#       medium shot` 不在表里，实测压不住推拉（C1 第01期 s2 用旧措辞**推了 +27~33%**）。
#    ② **`medium shot` 是景别名（中景）**，与规矩 3.5 的"景别照原图"直接打架。
#    → 现在改成「官方 Static Shot + 三脚架锁死 + 头部钉帧」，并删掉 `medium shot`。
# 🔴 2026-09-28 改（用户实锤「堆叠稀释权重」）：**一处说清，不再复述**。
#    旧句 35 词里塞了 6 个"不要动"的同义词（locked off / fixed tripod / one fixed position /
#    held completely steady / Static Shot / remain still），全篇"静止"类表述达 19 处
#    （静止同义词 15 + 首末帧锚 4）。
#    为什么"写越多越动"（这是 09-26 量到 25% 漂移率之后的关键认知）：
#      ① 同义反复**不累加**约束力 —— 它只是挤掉"人物 / 环境 / 表演"这些有效条件的 token 预算；
#      ② `camera` 这个语义节点被反复激活 → 正好和"静图 + 音频"的 **Ken Burns 先验**共振。
#    → 只留两个锚：自检第 2 条要的 `locked off` + 官方词表的 `Static Shot`（base-en §4.3）。
#      17 词，比旧句短 51%。
STATIC_CAM_EN = ("The camera stays locked off on a fixed tripod and holds a Static Shot "
                 "throughout the clip.")

# 🔴 2026-09-28 改（**这条最可能是镜头漂移的真凶**）：旧句 `presents with small, natural
#    hand gestures` 是**主动要求主体做手势**。而 H3 是「单图 + 音频」条件生成，静图配音频的
#    默认先验就是缓慢推近 —— 模型对"主体在动"和"镜头在动"**没有强区分**，你要求了画面里有
#    运动，它就顺带把运动"配"进机位。用户那版之所以稳，正是因为**手与躯干全锁死、只留面部
#    微表演**（`Her other hand remains resting naturally on her lap with only extremely subtle
#    natural finger movement`）。
#    → 本版一律「照形象照的姿势锁死」，**不再主动要求手势**。
#      需要手势时由 `shot.motionEn` 显式给（agent 按文案设计，见 SKILL.md 规矩 3 的例子）。
# 🔴 2026-10-05 修（**站姿「人物往前走」的确切根因**）：
#   本条原来只锁 `torso, shoulders, hips, arms and hands` —— **腿和脚完全自由**，
#   于是模型就在"唯一还允许运动的地方"让人物迈步/前移（实测 t2：背景位移仅 0.78% 画幅高，
#   镜头稳住了，但人物走了）。坐姿镜头之所以从没暴露这个问题，是因为腿在桌下不可见。
#   另：尾部 `with only the faintest natural finger movement` 与上面 2026-09-28 的
#   「不再主动要求手势、照形象照锁死」自相矛盾（注释说锁死，句子却许可指部动作），
#   一并删掉。
#   ⚠️ 与 CN_MOTION 必须同步改（两份模板各一份，改一处必改另一处）。
MOTION_EN = ("{He} stays in exactly the pose shown in <Picture 1>, keeping {his} torso, "
             "shoulders, hips, arms, hands, legs and feet in the same position, with both feet "
             "planted on the same spot on the floor as in <Picture 1>.")
MOTION_EN_SHE = MOTION_EN
MOTION_EN_SEATED = MOTION_EN
MOTION_EN_SEATED_SHE = MOTION_EN

# 🔴 2026-09-28 改（**景别漂移的货源地**）：旧句硬编码 `framed from the chest upward in the
#    centre of the frame` —— 而 SKILL.md 规矩 3.5 ④ 早就写明「**别默认套胸上特写**，原图若是
#    坐姿半身，写真了 chest-up 等于主动把景别换掉」。**文档改了、代码没改**。
#    ⚠️ 而且这很可能就是"缓慢推近"的推手：提示词要"胸上特写"、参考图是坐姿半身，
#       模型就会在整条片子里**慢慢往胸上推** —— 看起来正是轻推。
#    → 景别一律**照 <Picture 1>**，交给 `GEO_ANCHOR_EN` 的可校准几何量表达，模板不再假设景别。
POSITION_EN = "framed as in <Picture 1>"
POSITION_SEATED_EN = POSITION_EN
POSITION_SEATED_EN_SHE = POSITION_EN
CLOSE_EN = ("Throughout the shot, the performance stays inside the real boundaries of the audio: "
            "it neither completes an unfinished opening nor extends, repeats or continues the line "
            "past the audio's actual ending, and the mouth rests closed during any silence or pause. "
            "Natural blinking, breathing, slight eye movement and small head-and-shoulder motion are "
            "allowed; there is no exaggerated waving beyond the host's natural presenting style, "
            "no sudden turn and no sustained occlusion of the mouth.")
# ---------------- 画面一致性锁：防段间色彩偏移（2026-09-19 用户实测实锤） ----------------
# 现象：多段各自独立生成、拼成一条之后，**段与段之间的色彩对不上**（色温/饱和度/肤色
#       整体偏移，切镜处一眼可见）—— 明明是同一张形象照、同一个影棚。
# 根因同「背景漂移」：`node36` 进的是 `ref_images.ref_image_0`，是**参考图不是首帧**
#       （见 `_diag/h3_api.json`）→ 模型重绘整幅画面，**色彩也属于"它自己可发挥的部分"**；
#       而旧模板只在 subject_definitions 写了"外貌 + 开帧构图"，**没有一句要求色彩一致**。
#
# 🔴 修法（用户 2026-09-19 实测：按这套措辞改提示词后连跑 ~10 条视频，色彩偏移**有效解决**）：
#       三条缺一不可 ——
#       ① 参考范围**列全**：把 camera position / camera angle / composition /
#          subject scale / background 明确写进 `<Picture 1>` 的参考范围（旧版只写外貌 + 构图）；
#       ② 显式声明"**首帧到末帧**与 <Picture 1> 全等"（只写"开帧构图"约束太松）；
#       ③ 单列一句 `Maintain consistent image color.`（这条是色彩偏移的正面靶心）。
# ⚠️ 全部是**正向陈述**，不违反「0 自造约束块」铁律（**不许**改写成 NEGATIVE 列表）。
# ⚠️ `color` 拼写按用户实测原文保留（本文件其他地方写 colour，混用无害，短语别改）。
# 🔴 2026-09-28 扩（吸收用户那版把"姿态 + 道具"写进参考范围的做法）：
#    原范围里**漏了姿态与手部** —— 而"坐姿 / 手上的饰品"正是用户 2026-09-26 逐条点名要锁的
#    六项之二（见 SKILL.md 规矩 3.5）。H3 是参考图条件生成，**没列进参考范围的东西
#    就等于允许它自由发挥**（同 §2.1 色彩偏移的根因）。补上 pose / hand positions / prop。
PICTURE_REF_SCOPE_EN = ("is the strict visual reference for {his} facial identity, hairstyle, "
                        "clothing, accessories, body proportions, {his} seated or standing pose, "
                        "{his} hand positions, any prop in {his} hands, framing, camera position, "
                        "camera angle, composition, subject scale and background.")
COMPOSITION_LOCK_EN = ("The visual composition remains identical to <Picture 1> from the first "
                       "frame to the last frame.")
COLOR_LOCK_EN = "Maintain consistent image color."
CAM_DISTANCE_LOCK_EN = ("The distance between the camera and S1 remains constant for the entire "
                        "clip.")
# 🔴 2026-09-28 改（原 `STATIC_SHOT_LOCK_EN` 拆成两句，各管一件事）。
#    原句把「官方 Static Shot」和「头部钉帧」揉在一起，等于**把 STATIC_CAM_EN 又说了一遍**
#    （Static Shot 全篇出现 3 次、`remain still` 2 次）—— 正是用户点的"堆叠"。
#    现在拆开：
#      ① `Static Shot` 只在 STATIC_CAM_EN 里说**一次**（详细描述段的唯一静止锚）；
#      ② summary 里这条换成**可校准的几何量**，换的是**维度**、不是复述 ——
#         依据 `tools/measure_camera_drift.py` 的三条结论之 ③：
#         "光写'同景别 / 保持构图'这种**抽象目标**，模型会在整条片子里慢慢找目标，
#          看起来就是轻推/轻拉" → 所以要给**写死的量**（尺度 / 位置 / 头顶余量 / 左右间距）。
GEO_ANCHOR_EN = ("S1 keeps exactly the same scale and position in the frame as in <Picture 1>, "
                 "with the same margin above {his} head and the same spacing to the left and "
                 "right edges of the frame.")

# 🔴 2026-09-28 新增（吸收用户那版的 `SUBJECT MOTION` 内核）：**把"允许什么"写清楚，而不是
#    把"禁止什么"罗列一遍**。用户原句是 `Only natural facial performance is animated: …` +
#    `Head movement must remain minimal and must never change the framing or cause the body to
#    shift` —— 后半句是本条最有价值的：它把"头动"和"构图/身体"**绑**起来。
#    ⚠️ 但**不能照抄** `must remain`（自检第 8 条 FORBIDDEN_BLOCKS 会判 FAIL），
#       所以改写成陈述式（`never changes`），语义一样、不进否定清单。
FACE_ONLY_EN = ("The only movement is the facial performance: {his} lip movement matches "
                "<Audio 1>, with natural blinking, subtle eye movement, subtle eyebrow movement, "
                "subtle breathing and very small natural head movement that never changes the "
                "framing or shifts {his} body.")

# 🔴 2026-10-05 修（v1.30 只补齐了中文模板，**英文路径漏改**）：
#   官方明写 `overall_soundscape` 要分三层写实（环境声 / 物体动作声 / 非语言人声）、
#   `non_diegetic_music` 没有画外音乐时必须写 `N/A`。
#   中文模板当时按此改了（CN_SOUNDSCAPE / CN_MUSIC="N/A"），英文这两条却仍是老写法：
#   soundscape 只有"环境声 + 人声"两层且带「随完整信号一并保留」这种无法验证的套话；
#   music 写一整段"不新增画外音乐"—— 被 self_check 判 WARN，且与中文稿口径不一致。
#   ⇒ 本次对齐中文口径。
SOUNDSCAPE_EN = ("Room tone: low and even, matching the quiet interior of the setting. "
                 "Physical action sounds: none beyond what the reused <Audio 1> signal already "
                 "carries. Non-linguistic vocal detail: breathing, breath pauses and lip noise, "
                 "retained exactly as carried in the complete <Audio 1> signal.")
MUSIC_EN = "N/A"

# 运镜词 —— 一律用「词边界 + 动词变位」的正则匹配。
# ⚠️ 早期版本写成 "pan " / "tracking shot" 这类字面量，结果 pans / panning / zooms / tilts
#    全部漏网（负向测试实锤：坏 prompt 只被"缺机位声明"兜住，运镜那一条根本没报）。
#    加 \b 是为了不误伤 company / panel / Japan 这类词内出现的字母组合。
CAM_MOVE_PATTERNS = [
    r"\borbit\w*",
    r"\bpan\b", r"\bpans\b", r"\bpanning\b", r"\bpanned\b",
    r"\bdolly\w*",
    r"\bzoom\w*",
    r"\btrack(?:s|ing|ed)?\s+(?:shot|in|out)\b", r"\btracking\s+shot\b",
    r"\bhand[- ]held\b", r"\bsteadicam\b", r"\bgimbal\b", r"\bcrane\b",
    r"\bpush(?:es|ing)?\s+in\b", r"\bpull(?:s|ing)?\s+out\b",
    r"\bwhip\s+pan\w*", r"\barc\s+shot\b", r"\bcirc(?:le|ling|ular)\w*\b",
    r"\b(?:camera|lens)\s+sweep\w*",
    r"\b(?:camera|lens)\s+(?:move|moves|movement|travels|drifts|glides)\b",
    r"\bcamera\s+tilt\w*", r"\btilt(?:s|ing|ed)?\s+(?:up|down|toward)\b",
    r"运镜", r"推镜", r"拉镜", r"摇镜", r"旋转镜头", r"环绕镜头",
]
CAM_MOVE_RE = re.compile("|".join(CAM_MOVE_PATTERNS), re.I)
FIXED_WORDS = ("固定", "静止", "锁定", "不动", "锁死")
FORBIDDEN_BLOCKS = ["CONSTRAINT", "HAIRSTYLE", "must remain", "VERBATIM", "NEGATIVE PROMPT"]


# ---------------- 引号：字幕元凶（2026-09-18 实跑实锤） ----------------
# 官方 base-en §4.5：**双引号 = 屏幕文字**。
# 首跑 6 个成片里**唯一**出现「烧进画面的字幕」的那一镜（s2_v1），其 <d> 台词恰好是
# **唯一**带中文引号的（`做“我和 AI 到底谁是牛马？”`）—— 画面里的字幕就是 <d> 原文
# 按标点切块渲染出来的，连动效 emoji 都带上了。
#
# 🔴 所以结论是：**不允许任何引号进入 prompt，包括 <d> 逐字口播容器内部**。
#    当天早些时候为了「让 s2 过自检」把第 7 条放宽成"只查描述部分、<d> 内不算"
#    —— 那个放宽是错的，已收回。
#
# 安全前提（为什么能放心剥）：**引号不发声**。本版音频是 TTS 生成好后 **1:1 复用**的
# 成品音轨，剥引号一个发音都不动 → 口型、时长、内容全不受影响。
QUOTE_CHARS = "\"\u201c\u201d\u2018\u2019\u300c\u300d\u300e\u300f\u2032\u2033\uff02"
QUOTE_RE = re.compile("[" + re.escape(QUOTE_CHARS) + "]")

# `<d>…</d>` 逐字口播容器的**语言标签**（官方 base-en §4.4：`<d>[English] …</d>`）。
# 🔴 2026-09-26 修（英文口播把整期卡死在提交闸上）：原来这里只认 `[Chinese]`，
#    于是**纯英文口播**（官方 ref-en 明示用 `[English]`）会被第 9 条误判成
#    "缺逐字口播容器"→ 硬 FAIL、根本提交不出去；而改成 `[Chinese]` 又与实际语种不符。
#    现在两种标签都认，另加第 9.5 条：标签要与 line 的实际语种对上（只 WARN 不 FAIL）。
#    中文期行为**逐字节不变**（`[Chinese]` 仍是默认、仍是模板输出值）。
# 🔴 2026-09-29 扩（日语口播）：同上一次英文事故一模一样的形状 —— 日语期（客户「日语杀虫喷雾」，
#    「临时代跑」业务里的日语带货单）line 是「家里にゴキブリ…」，标签写 `[Japanese]`
#    会被第 9 条判成"缺逐字口播容器"直接卡死在提交闸上；而按老路改写成 `[Chinese]`，
#    又会把"这段是什么语言"告诉给模型时的信息**指向错误语种**（口型对齐靠的就是这句）。
#    故把 `Japanese` 也纳入白名单；第 9.5 条的"该用什么标签"同步按**假名**判定（见下方 kana 分支）。
#    第 11 条（`<d>` 外不得有汉字）本来就靠 D_ANY_RE 剥块，方块剥掉后日语台词不会误伤。
# ★ 2026-10-05：`中文` 加进白名单 —— 用户实测 **H3 的中文提示词同样成立**，
#   官方中文口径的容器写法就是 `<d>[中文] …</d>`。原来只认 [Chinese]/[English]/[Japanese]，
#   改成中文稿会被第 9 条硬 FAIL 拦死。`中文` 在下方按 Chinese 同等处理。
D_TAG = r"\[(?:Chinese|English|Japanese|中文)\]"
D_TAG_RE = re.compile(r"<d>" + D_TAG + r"\s*(.*?)</d>", re.S)
D_ANY_RE = re.compile(r"<d>" + D_TAG + r".*?</d>", re.S)
D_LANG_RE = re.compile(r"<d>\[(Chinese|English|Japanese|中文)\]")

# ==================== 中文提示词支持（2026-10-05） ====================
# 背景：英文六段式模板一套 ~5.5k 字符，其中大量是"同一句静止说三遍"的冗余。
# 用户 2026-10-05 实测中文稿（六段式字段名保留英文、正文中文）出片同样成立，
# 且更短更好写。于是自检必须**按语种分流**，否则中文稿必挂三条：
#   #2 机位静止（只认英文字面 locked off）/ #9 语言标签（白名单）/ #11 <d> 外不得有汉字。
# 🔴 铁律：**判定为英文稿时，下面所有中文分支一律不生效** —— 不许因为支持中文
#    就把英文那套判据放松（防回潮）。回归测试 `tests/test_prompt_selfcheck.py` 盯着。
CN_MIN_HAN = 20                      # 正文（`<d>` 之外）汉字数 ≥ 此值 → 认定中文稿
CN_HAN_RE = re.compile(r"[\u4e00-\u9fa5]")

# 「机位静止」的中文等价说法（正面陈述，任一句在场即算过）
CN_STATIC_WORDS = ("固定机位", "机位固定", "固定镜头", "镜头固定", "机位锁定",
                   "镜头锁定", "机位静止", "镜头静止", "机位锁死",
                   "静态镜头", "静态机位")   # ★ 2026-10-05：「静态镜头」是官方口径的静止定义词
# 三条一致性锁 + 官方静止口径的中文等价说法（只 WARN，容错优先）
CN_LOCK_PATTERNS = (
    ("图像色彩一致", r"(?:色彩|色温|色调)[^。；\n]{0,8}一致"),
    ("构图首末帧全等", r"(?:首末帧|首尾帧|从头到尾)[^。；\n]{0,12}(?:一致|全等|不变)"),
    # 🔴 2026-10-05 修：`摄影机` 是**中文模板自己**的用词（「摄影机到 S1 的距离在全片保持恒定」），
    #   而原正则只认 机位/镜头/相机 → **每一份中文稿都误报「缺机位距离恒定」**。
    #   WARN 不拦提交，但假告警会让人学会忽略这条 —— 一旦真丢锁就没人看得见了。
    ("机位距离恒定", r"(?:机位|镜头|相机|摄影机)[^。；\n]{0,6}距离[^。；\n]{0,8}(?:恒定|不变|保持)"),
    # ★ 2026-10-13 v1.32：补认「固定镜头 / 镜头固定」—— 它已成为中文稿默认用词
    #   （`CN_LEAN_STATIC`），而原正则只认 静态镜头/静止镜头/Static Shot
    #   → 新模板每一份稿都误报「缺官方 Static Shot 口径」。实测踩到过。
    ("官方 Static Shot 口径", r"静态镜头|静止镜头|固定镜头|镜头固定|Static\s*Shot"),
)
# 音频 1:1 复用的中文等价说法
CN_REUSE_WORDS = ("1:1", "完全复用", "原声复用", "完整复用", "不作重建")
# 否定式运镜罗列 —— 中文稿里同样有害（文本编码器不理解否定，等于递菜单）
CN_NEG_CAM_RE = re.compile(r"无(?:推拉|摇移|运镜|推镜|拉镜|摇镜|旋转|环绕|镜头运动)")


def is_cn_prompt(p):
    """这份 prompt 是不是**中文稿**。

    判据：剥掉 `<d>` 口播块后，正文里的汉字数 ≥ CN_MIN_HAN。
    为什么按数量而不是比例：英文模板里 `<d>[Chinese] 中文台词</d>` 本身带汉字，
    必须先剥块；剥完还剩大量汉字，才说明正文本身就是中文写的。
    """
    body = D_ANY_RE.sub("", str(p or ""))
    return len(CN_HAN_RE.findall(body)) >= CN_MIN_HAN


def find_quotes(s):
    """返回文本里出现过的引号字符（去重排序），用来报错时指明"是哪种引号" """
    return sorted(set(QUOTE_RE.findall(str(s or ""))))


def count_quotes(s):
    return len(QUOTE_RE.findall(str(s or "")))


def strip_quotes(s):
    """剥掉所有引号（含中文引号）+ 收拾剥完留下的双空格。

    只删引号字符本身，**不删任何文字** —— 逐字口播的"字"一个不少，
    所以自检第 9 条的逐字比对仍是硬校验（只是比对前两边都归一化一次）。
    """
    if not s:
        return s
    t = QUOTE_RE.sub("", str(s))
    t = re.sub(r"[ \t]{2,}", " ", t)            # 引号两侧的空格合并
    t = re.sub(r"[ \t]+(?=[，。！？；：、）】》])", "", t)
    t = re.sub(r"(?<=[（【《])[ \t]+", "", t)
    return t.strip()


def norm_verbatim(s):
    """逐字比较前的归一化：忽略空白差异 + 忽略引号差异。

    ⚠️ 两边处置**故意不同**：prompt 里必须剥掉引号（防字幕），而 episode 的
       `line` 保留用户原文（看板要给人看）。引号不发声，所以两者等价。
       文字本身仍逐字比对 —— 漏字/改字/错配照样 FAIL。
    """
    return re.sub(r"\s+", "", strip_quotes(s or ""))


# ---------------- 环境锚点：防背景漂移（2026-09-18 实跑实锤） ----------------
# 实锤：s2 的 v1 / v2 提交参数**逐字节相同**（nodes sha1 一致、prompt sha1 一致），
#       但 v2 的背景整个漂成明亮白房间（上部背景灰度 130 vs 形象照 57，
#       v1 是 74）。→ 排除"参数被改坏"，是 H3 **参考图条件生成、非首帧锁定** 的
#       重采样随机性；而模板里环境只有一句抽象指代（`the interior setting visible
#       behind the host in <Picture 1>`），模型无权可依，每次自由发挥。
# 修法：把环境**写实**（正向陈述，不写 NEGATIVE 列表，也**不写招牌上的文字**
#       —— 那会引入引号，又踩字幕那条雷）。
# 🔴 2026-09-29 修（B7 第01期实锤）：旧兜底句**硬编码了具体家具**（furniture and shelving /
#    lamps and light sources / desk surface / objects resting on it）。形象照若是**素墙背景**
#    （B7：纯青蓝墙 + 左后方黑色椅背 + 下缘浅色横带），这句会**主动把书架、台灯、桌面写进
#    prompt** → 模型照着加，背景凭空长出家具。
#    兜底句的职责只是"防漂移"，**不该虚构画面里没有的东西**。
#    ⚠️ 正解仍是建期填 `envDescEn`（照着实拍写），兜底句只做保底。
ENV_ANCHOR_FALLBACK = (
    "It stays exactly as pictured: the same wall treatment, the same background elements and "
    "the same objects already visible behind the host, in the same positions, in the same "
    "colour palette and the same lighting level, with nothing added to or removed from it.")


# ============================================================================
#  中文六段式模板（2026-10-05 新增）
# ============================================================================
# 背景：用户 2026-10-05 定「尽量用中文提示词」（已实测中文稿可用）。
# 🔴 **诚实定位**：官方 `h3-prompt-writing/references/ref-en.txt` 第 5 行明写
#    `Write all six rewrite sections in English` —— 六段式改写段的官方口径是**英文**，
#    中文只允许出现在 `<d>` 内的对白/歌词与画面可见文字。所以本模板是**偏离官方口径的变体**，
#    实测可用，但**不要当成等价替代**（要回到官方口径就把 episode.json 的 promptLang 置 "en"）。
#
# 本模板同时补齐了官方另外几条我们原先没做对的（见 references/prompt-paradigm.md）：
#   · `overall_soundscape` 按官方定义**分三层写实**：环境声 / 物体动作声 / 非语言人声
#     （原模板是「随完整信号一并保留」这种无法验证的套话）
#   · `non_diegetic_music` 没有画外音乐时**必须写 `N/A`**（官方明写；不写抽象情绪词、
#     不解释配乐的情感功能）
#   · `<d>[Chinese] …</d>` —— 官方标签是语言名，且 `<d>` 内**只放语言标签 + 原话**，
#     音色/表演描述一律放 `<d>` **外面**
# ============================================================================

CN_PICTURE_REF_SCOPE = (
    "是{his}面部身份、发型、服装、配饰、身体比例、{his}的坐姿或站姿、{his}的手位、"
    "{his}手中持有的道具、构图、机位、镜头角度、画面构成、被摄体尺度与背景的严格视觉依据。")
CN_MOTION = ("{He}保持<Picture 1>中的姿势不变：躯干、双肩、髋部、双臂、双手、双腿与双脚"
             "都停在同一位置，双脚踩在原地、不移动也不转向。")
# ⚠️ 这是**遗留的堆叠式**（`promptStyle="classic"` 才走），仅供回归对比，**不要用它写新稿**：
#    v1.32 起默认走 `CN_LEAN_STATIC`（一句「摄影机全程保持固定镜头。」）。见 §2.0。
CN_STATIC_CAM = "本镜为静态镜头，摄影机锁在三脚架上，机位与镜头全程静止。"
CN_GEO_ANCHOR = ("S1 在画面中的大小与位置与<Picture 1>完全一致，头顶留白相同，"
                 "到画面左右两侧边缘的间距也相同。")
CN_FACE_ONLY = ("唯一的动作是面部表演：{his}唇形配合 <Audio 1>，加上自然的眨眼、轻微的眼神移动、"
                "轻微的眉部起伏、自然的呼吸，以及不会改变构图、不会移动身体的极小头部动作。")
CN_COMPOSITION_LOCK = "画面构图与<Picture 1>相比从头到尾保持一致。"
CN_COLOR_LOCK = "画面色彩保持一致。"
CN_CAM_DISTANCE_LOCK = "摄影机到 S1 的距离在全片保持恒定。"
CN_CLOSE = ("整个镜头里，表演都不超出音频的真实边界：不会把没说完的开头补完，"
            "也不会在音频实际结束之后延长、重复或继续台词，任何静音或停顿期间嘴部保持闭合。"
            "允许自然的眨眼、呼吸、轻微的眼神移动与小幅的头部肩部动作；"
            "没有超出主播自然讲述习惯的夸张挥手，没有突然转头，也不会有持续遮挡嘴部的情况。")
# 官方定义：ambient sound + physical action sounds + non-verbal human sounds 三层
CN_SOUNDSCAPE = ("室内底噪低而平稳，与安静的空间相符；非语言人声（呼吸声、气息停顿、唇齿音）"
                 "随 <Audio 1> 的完整信号一并保留；环境事件声与物体动作声只保留原音频里已有的部分，"
                 "不额外添加。")
# 官方明写：没有画外音乐时用 N/A；禁止抽象情绪词、禁止解释配乐的情感功能
CN_MUSIC = "N/A"
CN_ENV_ANCHOR_FALLBACK = ("背景完整照<Picture 1>：同样的墙面处理、同样的背景陈设与物件、"
                          "同样的位置、同样的色彩体系与光照水平，不新增也不减少任何东西。")

ASPECT_CN = (("21:9", "21:9 宽幅"), ("16:9", "16:9 横版"), ("9:16", "9:16 竖版"),
             ("4:3", "4:3 横版"), ("3:4", "3:4 竖版"), ("3:2", "3:2 横版"),
             ("2:3", "2:3 竖版"), ("1:1", "1:1 方形"))


def aspect_cn(asp):
    """画幅 → 中文说法（模板 summary 用）"""
    s = str(asp or "")
    for k, v in ASPECT_CN:
        if s.startswith(k):
            return v
    return s or "9:16 竖版"


def env_def_cn(ep):
    """中文环境描述：优先 `envDescCn`，没有就回落到中文兜底句。

    ⚠️ 不回落 `envDescEn` —— 那会把一整段英文塞进中文 prompt 里，中英混排既难读，
       也会让模型的语言判断摇摆。要写中文稿就在建期时补 `envDescCn`。
    """
    v = (ep or {}).get("envDescCn")
    if v and str(v).strip():
        return str(v).strip()
    return CN_ENV_ANCHOR_FALLBACK


def speech_lang_en(line):
    """台词语种 → 英文说法（英文模板的 summary 用；原版写死 Mandarin Chinese，粤语/英语期会写错）"""
    s = str(line or "")
    if re.search(r"[\u3040-\u309f\u30a0-\u30ff]", s):
        return "Japanese"
    if re.search(r"[\u4e00-\u9fa5]", s):
        return "Chinese"
    return "English"


def prompt_lang(ep):
    """本期的提示词语言：**默认 zh**（用户 2026-10-05 定「尽量用中文提示词」）。

    要回到官方英文口径：`episode.json` 里置 `"promptLang": "en"`。
    """
    v = str((ep or {}).get("promptLang") or "").strip().lower()
    return "en" if v in ("en", "english", "英文") else "zh"


def audio_def_cn(ep, shot, mode):
    """中文版音轨定义行"""
    if mode == "voice_clone":
        return ("<Audio 1> 是音色参考音频，<Subject 1> (S1) 据此保持本镜固定的音色特征，"
                "本片音轨由该音色念出本镜台词生成。")
    return ("<Audio 1> 是本镜完整的口播音频，1:1 复用为本片最终音轨，"
            "对应 (S1) 的说话内容。")


def audio_summary_cn(ep, mode, his):
    """中文版 summary 里的音轨句"""
    if mode == "voice_clone":
        return ("作为画面中唯一开口说话的人，他的口型、下颌、气息停顿与表情跟随 <Audio 1> 的语音。")
    return ("<Audio 1> 1:1 复用为本片完整音轨。")


def audio_retention_cn(mode):
    if mode == "voice_clone":
        return "<Audio 1>：reference - 只参考音色特征，不复用原始信号。"
    return "<Audio 1>：fully_copy - <Audio 1> 1:1 复用为本片完整音轨。"


def env_def(ep):
    """`<Subject 2>` 的写实锚点句。

    优先用 `ep["envDescEn"]`（本期的具体环境描述，如"dark home-office studio with
    charcoal shelving and a lit neon sign above the host"）；没填就用通用兜底句 ——
    **必须有内容**，"见图"这种纯指代会让背景在重跑时漂。
    """
    extra = str(ep.get("envDescEn") or (ep.get("enBlock") or {}).get("env") or "").strip()
    if extra:
        if not extra.endswith((".", "!", "?")):
            extra += "."
        return extra
    return ENV_ANCHOR_FALLBACK


# ---------------- 片段拼装 ----------------
# 🔴 2026-09-29 修（B7 第01期实锤）：`host_pronoun` 缺失时旧逻辑**默认 he** ——
#    形象照明明是女性，期文件没这个字段 → 模板整篇 `his / he`，与 <Picture 1> 直接打架，
#    还污染 `her mouth / her lip movement` 这些口型句。
#    现在缺字段时**从形象描述里推断**，推断不出才回落旧的 he；
#    显式给了字段则字段优先（老客户行为不变）。
_FEMALE_HINTS = (" she ", " her ", " hers ", " woman", " female", " lady", " girl",
                 "女士", "女性", "女子", "女儿", "妈妈", "母亲", "阿姨", "小姐", "姐", "妹", "女")
_MALE_HINTS = (" he ", " him ", " his ", " man", " male", " gentleman", " boy",
               "男士", "男性", "男子", "儿子", "爸爸", "父亲", "叔叔", "先生", "哥", "弟", "男")


def pron(ep):
    p = (ep.get("enBlock") or {}).get("host_pronoun") or ep.get("host_pronoun")
    if p:
        return "she" if str(p).strip().lower() in ("she", "her", "female", "f", "女", "女性") else "he"
    blob = f" {ep.get('hostDesc') or ''} {ep.get('hostDescEn') or ''} "
    low = blob.lower()
    nf = sum(1 for h in _FEMALE_HINTS if h in low)
    nm = sum(1 for h in _MALE_HINTS if h in low)
    if nf > nm:
        return "she"
    if nm > nf:
        return "he"
    return "he"


def cap(s):
    s = str(s or "")
    return s[:1].upper() + s[1:] if s else s


def aspect_en(a):
    """prompt 文案里的画幅写法（'16:9 horizontal'）。

    入参可能是 '16:9'、'16:9 (Widescreen)' 或 '横屏' —— 先归一到枚举再取纯比例，
    否则全值写法会退化成 "16:9 (Widescreen) framed" 混进 prompt。
    """
    key = aspect_ratio_key(a)
    return {"9:16": "9:16 vertical", "16:9": "16:9 horizontal",
            "3:4": "3:4 vertical", "4:3": "4:3 horizontal",
            "2:3": "2:3 vertical", "3:2": "3:2 horizontal",
            "1:1": "1:1 square", "21:9": "21:9 ultrawide"}.get(key, f"{key} framed")


def audio_def(ep, shot, mode):
    """`<Audio 1>` 在 subject_definitions 里的定义句"""
    if mode == "full_track":
        return ("<Audio 1> is the complete supplied audio segment for this clip, mapped to "
                "<Subject 1> (S1) as the performing voice.")
    return ("<Audio 1> is the voice reference sample from ref_audio_0 - a clear recording of "
            "<Subject 1>'s natural speaking voice, used as the timbre reference for all spoken "
            "dialogue in this clip.")


def audio_summary(ep, mode, pr):
    if mode == "full_track":
        return (f"As the only visible speaker, {pr} mouth, jaw, breath pauses and expression follow "
                f"the actual vocal activity in <Audio 1>, which is reused 1:1 as the complete final "
                f"audio track.")
    return (f"{cap(pr)} voice is produced by a voice clone of the timbre and natural speaking cadence "
            f"of <Audio 1>, and {pr} mouth and jaw movements synchronize naturally with the cloned "
            f"voice delivering the line.")


def audio_retention(mode):
    if mode == "full_track":
        return ("<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as this clip's complete final "
                "audio track.")
    return ("<Audio 1> (voice timbre reference for <Subject 1>): fully_preserved - the voice stays "
            "consistent with the reference timbre and natural speaking cadence throughout the clip.")


def scene_en(ep, shot):
    sc = shot.get("scene") or ""
    for s in (ep.get("images") or {}).get("scenes") or []:
        if s.get("name") == sc:
            return s.get("en") or sc
    return sc


def bare_scene(s):
    """去掉句首冠词。

    模板里有三处已经自带 the（`is the {X} environment` / `stands in the {X} of` /
    `opens on the {X} of`），而用户按「描述一张图」的习惯写 scene-en 多以 a/an 开头，
    直接拼会产出 `the a dark and moody ...` 这种冠词重复。带冠词的那处
    （`showing {X}.`）不调用本函数，保持原样。
    """
    return re.sub(r"^(?:a|an|the)\s+", "", str(s or "").strip(), flags=re.I)


def is_seated(ep):
    """坐姿开关（默认站立，不影响既有项目）。

    形象图里主播本来就坐在桌前时，若 prompt 仍写 `stands` + `both feet planted`，
    模型可能把人物从桌后「拽起来」站位，与参考图的姿态/前景桌面对不上。
    置 ep["posture"] = "seated" 即切到坐姿句。
    """
    p = str(ep.get("posture") or (ep.get("enBlock") or {}).get("posture") or "").strip().lower()
    return p in ("seated", "sit", "sitting", "坐", "坐姿", "坐着", "坐着讲")


def prompt_style(ep):
    """中文稿的模板风格开关。

    缺省 = `lean`（**极简式**，2026-10-10 起为默认 —— 用户实测定稿：画面色彩/镜头/人物
    三项控制都稳）。置 `ep["promptStyle"] = "classic"` 回旧的堆叠式模板（老项目兼容用）。
    """
    return str((ep or {}).get("promptStyle") or "").strip().lower() or "lean"


def build_prompt(ep, shot, mode, idx):
    """单镜完整六段式 prompt —— 按 `promptLang` 与 `promptStyle` 分派

    `promptLang`: 缺省 `zh`（中文）；`"en"` 走官方英文口径。
    `promptStyle`: 缺省 `lean`（极简式）；`"classic"` 回旧堆叠式（只对中文稿有意义）。
    """
    if prompt_lang(ep) == "en":
        return build_prompt_en(ep, shot, mode, idx)
    if prompt_style(ep) == "classic":
        return build_prompt_cn(ep, shot, mode, idx)
    return build_prompt_cn_lean(ep, shot, mode, idx)


def build_prompt_en(ep, shot, mode, idx):
    """单镜完整六段式 prompt（**英文 · 官方 Ref2VA 口径**）—— 单图槽范式

    ⚠️ 本函数是「agent 没手写 prompt 时的回退模板」。
    正常流程下 agent 会调 h3-prompt-writing 技能，把结果写进 `shot["promptEn"]`，
    由 `prompt_of()` 优先取用。回退模板也按单图槽构造 —— 若还留着
    `<Picture 2>/<Picture 3>` 这类引用，工作流里根本没有对应槽位，画面会跑偏。
    """
    pr = pron(ep)
    he = "She" if pr == "she" else "He"
    his = "her" if pr == "she" else "his"
    host = ep.get("hostDescEn") or ep.get("hostDesc") or "the presenter"
    asp = aspect_en(ep.get("aspectRatio"))
    dur = float(shot.get("durationSec") or shot.get("duration") or 0)
    line = shot.get("line") or ""
    seated = is_seated(ep)
    dual = dual_lock_on(ep)   # 🔴 v1.35：首尾帧双端锁定
    # 🔴 2026-09-28：`motionEn` **显式给了才用**（= agent 按文案设计的手势）。
    #    模板默认**不再主动要求手势** —— 见本文件顶部 MOTION_EN 的注释（镜头漂移真凶）。
    mov = shot.get("motionEn") or MOTION_EN.format(He=he, his=his)
    cam = shot.get("cameraEn") or STATIC_CAM_EN
    geo = GEO_ANCHOR_EN.format(his=his)
    face = FACE_ONLY_EN.format(his=his)

    subj = "\n".join([
        *([EN_PIC_DUAL] if dual else []),
        # 🔴 2026-09-30 修（**v1.21 只改了手写稿、模板漏改**）：原句是
        #    f"<Subject 1> is {host} from <Picture 1>, the only visible person …" —— 而
        #    `hostDescEn` 常以介词短语结尾（本单："…dark wooden shelving units on both sides"），
        #    拼出来是 "…on both sides from <Picture 1>, the only visible person…"：
        #    `from <Picture 1>` 悬空挂住，会被读成"从 Picture 1 里走出来" = 暗示位移。
        #    → 先交代来源、再补特征（与 v1.21 手写稿的写法一致）。
        f"<Subject 1> is the host shown in <Picture 1>: {host}. {he} is the only visible person "
        f"and the only visible speaker, assigned (S1).",
        # 🔴 参考范围必须**列全**（2026-09-19）：只写"外貌 + 开帧构图"时，色彩/机位/被摄体
        #    尺度都被模型当成可自由发挥的部分 → 段间色彩偏移就是这么来的。
        f"<Picture 1> {PICTURE_REF_SCOPE_EN.format(his=his)}",
        audio_def(ep, shot, mode),
        # ⚠️ 2026-09-28 顺手修：`env_def()` 有两条返回路径 —— 兜底句以 "It stays exactly as
        #    pictured: …" 开头（本来就大写），而**自定义 `envDescEn` 是小写开头**（"a traditional
        #    apothecary room…"）→ 句号后接小写，读起来是断的。用 `cap()` 统一大写首字母。
        f"<Subject 2> is the interior setting visible behind the host in <Picture 1>. "
        f"{cap(env_def(ep))} "
        "It stays unchanged throughout the clip and no additional environment is introduced.",
    ])

    summ = " ".join([
        TASK_SUMMARY_DUAL if dual else TASK_SUMMARY_BASE,
        f"A {asp} digital-human talking-head clip in a single uninterrupted shot.",
        f"<Subject 1> (S1) stays in exactly the pose shown in <Picture 1> within the setting of "
        f"<Subject 2>, and speaks straight to the camera in {speech_lang_en(line)} with only the "
        f"natural facial performance of the line.",
        # 🔴 画面一致性三连（2026-09-19 用户实测有效，别删/别改成否定式）
        COMPOSITION_LOCK_EN,      # 首帧 → 末帧构图与 <Picture 1> 全等
        COLOR_LOCK_EN,            # ★ 段间色彩偏移的正面靶心
        CAM_DISTANCE_LOCK_EN,     # 机位距离恒定（防段间忽远忽近）
        # ★ 2026-09-28：原 `STATIC_SHOT_LOCK_EN` 撤销 —— 它把 `Static Shot` 又复述了一遍
        #   （用户点的"堆叠，稀释权重"）。它要治的"缓慢推拉"现在改由
        #   **detailed_description 里的 `GEO_ANCHOR_EN`**（可校准的几何量）承担，
        #   ⚠️ **只在 detailed 出现一次** —— 一开始我把它同时塞进 summary，等于自己又造了一处
        #   同义复述（实测全篇出现 2 次），已撤掉。summary 只留「构图 / 色彩 / 距离」三条锁。
        audio_summary(ep, mode, his),
        "Clean, frameless footage with no subtitles, no captions and no on-screen text.",
    ])

    ret = "\n".join([
        "<Subject 1> (appears in [Shot 1]): fully_preserved - the visible identity from "
        "<Picture 1> is retained.",
        # 🔴 2026-09-28：原「camera anchor」「composition anchor」**两行合并成一行** ——
        #    两行加起来把"别动"说了 6 遍（locked off / fixed tripod / one fixed position /
        #    Static Shot / remain still / first frame to the last frame），是用户点的"堆叠"重灾区。
        #    合并后只留 2 个锚：`Static Shot`（唯一静止词）+ 首末帧全等（色彩/构图那条实测要保留）。
        ("<Picture 1> ([Shot 1] first and last frame): fully_preserved - the opening and final "
         "frames of the clip both match <Picture 1>, and the camera ")
        if dual else
        "<Picture 1> ([Shot 1] camera and composition anchor): fully_preserved - the camera "
        "holds a Static Shot at the same position, height, angle and distance from the host as "
        "<Picture 1>, and the framing, subject scale and overall image color are retained from "
        "the first frame to the last frame.",
        # 🔴 2026-09-29 修：同 ENV_ANCHOR_FALLBACK 的毛病 —— 硬编码 furniture / lamps /
        #    desk objects，素墙形象照会被凭空加家具。
        "<Subject 2> (appears in [Shot 1]): fully_preserved - the setting behind the host is "
        "retained exactly as in <Picture 1>, including its wall treatment, its background "
        "elements, its colour palette and its lighting level.",
        audio_retention(mode),
    ])

    detail = "\n\n".join([
        # 🔴 2026-09-28 重排：顺序即权重 —— **主体锁定 → 机位一句 → 几何锚点 → 面部表演**，
        #    全部正向陈述。原来那版把机位句（35 词 / 6 个静止词）夹在中间，等于用一半篇幅
        #    反复说"别动"，把"人物什么姿势、表演是什么样"这些**有效条件**挤扁了。
        f"[Shot 1] Live-action, cinematic. "
        + ("The shot uses <Picture 1> as its first frame and its last frame: the framing opens on "
           "<Picture 1> itself and returns exactly to <Picture 1> at the end, with no compositional "
           "change in between. " if dual else
           "The shot opens on the framing established by <Picture 1>. ")
        + f"The setting is <Subject 2>. <Subject 1> (S1) is the host from "
        f"<Picture 1>. {mov} {cam} {geo} {face} {he} speaks the supplied line verbatim: "
        f"<d>[Chinese] {line}</d>",
        CLOSE_EN,
    ])

    return "\n\n".join([
        "subject_definitions:\n" + subj,
        "summary:\n" + summ.strip(),
        "retention_analysis:\n" + ret,
        "detailed_description:\n" + detail,
        "overall_soundscape:\n" + SOUNDSCAPE_EN,
        "non_diegetic_music:\n" + MUSIC_EN,
    ])


def build_prompt_cn(ep, shot, mode, idx):
    """单镜完整六段式 prompt（**中文**）—— 单图槽范式，字段名保留英文。

    🔴 这是**偏离官方 Ref2VA 英文口径的变体**（官方 ref-en 第 5 行要求六段式写英文）。
       用户 2026-10-05 定「尽量用中文」并已实测可用，故设为默认；要回官方口径置
       `promptLang: "en"`。本模板已按官方另几条要求补齐：音效三层写实 / `N/A` / `<d>` 规范。
    """
    pr = pron(ep)
    he = "她" if pr == "she" else "他"
    his = "她" if pr == "she" else "他"
    dual = dual_lock_on(ep)   # 🔴 v1.35：首尾帧双端锁定（classic 走同一开关）
    host = (ep.get("hostDesc") or ep.get("hostDescCn") or "").strip() or "出镜主播"
    asp = aspect_cn(ep.get("aspectRatio"))
    line = shot.get("line") or ""
    # ⚠️ 不回落到英文 motionEn —— 那会把英文塞进中文稿，语言判断会摇摆
    mov = (shot.get("motionCn") or "").strip() or CN_MOTION.format(He=he)

    subj = "\n".join([
        *([CN_PIC_DUAL] if dual else []),
        f"<Subject 1> 是<Picture 1>中的主播：{host}。{he}是画面中唯一可见的人物，"
        f"也是唯一开口说话的人，标记为 (S1)。",
        f"<Picture 1> {CN_PICTURE_REF_SCOPE.format(his=his)}",
        audio_def_cn(ep, shot, mode),
        f"<Subject 2> 是<Picture 1>中主播身后的室内环境。{env_def_cn(ep)} "
        f"该环境在全片保持不变，不引入其它场景。",
    ])

    summ = " ".join([
        TASK_SUMMARY_DUAL if dual else TASK_SUMMARY_BASE,
        f"一段 {asp} 固定机位口播，单镜到底。",
        f"<Subject 1> (S1) 待在<Subject 2>中、保持<Picture 1>的姿势，"
        f"面对镜头用本镜台词的语言说话，只做台词所需的自然面部表演。",
        CN_COMPOSITION_LOCK, CN_COLOR_LOCK, CN_CAM_DISTANCE_LOCK,
        audio_summary_cn(ep, mode, his),
        "画面干净无边框，不带字幕、不带说明文字、不带任何屏幕文字。",
    ])

    ret = "\n".join([
        "<Subject 1>（出现在 [Shot 1]）：fully_preserved - 完整保留<Picture 1>中可见的人物身份。",
        # 🔴 v1.35：dual 时把这张图的角色从「机位依据」升级为「首帧与尾帧」
        #   （classic 本来就有这条 Picture 条目，不另加一行，避免同一 key 出现两次）
        ("<Picture 1>（[Shot 1] 的首帧与尾帧）：fully_preserved - 本镜首帧与尾帧都与<Picture 1>"
         "完全一致；机位保持静态镜头，位置、高度、角度与到人物的距离都与<Picture 1>一致；"
         "构图、被摄体尺度与整体画面色彩从头到尾保持不变。"
         if dual else
         "<Picture 1>（[Shot 1] 的机位与构图依据）：fully_preserved - 机位保持静态镜头，"
         "位置、高度、角度与到人物的距离都与<Picture 1>一致；构图、被摄体尺度与整体画面色彩"
         "从头到尾保持不变。"),
        "<Subject 2>（出现在 [Shot 1]）：fully_preserved - 背景完整保留<Picture 1>的墙面处理、"
        "背景元素、色彩体系与光照水平。",
        audio_retention_cn(mode),
    ])

    detail = "\n\n".join([
        f"[Shot 1] 写实电影质感。"
        + ("画面以<Picture 1>为首帧与尾帧：第一帧就是<Picture 1>本身，最后一帧精确回到"
           "<Picture 1>本身，中间全程不产生任何构图变化。所在场景为<Subject 2>。"
           if dual else "画面起于<Picture 1>确立的构图，所在场景为<Subject 2>。")
        + f"<Subject 1> (S1) 就是<Picture 1>里的主播。{mov} {CN_STATIC_CAM} {CN_GEO_ANCHOR} "
        f"{CN_FACE_ONLY.format(his=his)} {he}说出本镜台词：<d>[Chinese] {line}</d>",
        CN_CLOSE,
    ])

    return "\n\n".join([
        "subject_definitions:\n" + subj,
        "summary:\n" + summ.strip(),
        "retention_analysis:\n" + ret,
        "detailed_description:\n" + detail,
        "overall_soundscape:\n" + CN_SOUNDSCAPE,
        "non_diegetic_music:\n" + CN_MUSIC,
    ])


# ============================================================================
# ★★ 极简式中文模板（2026-10-10 用户定稿 → **新的默认**）
#
# 来源：用户提供的实测范本（智能锁展厅 5s 口播），其「画面色彩 + 镜头 + 人物」
#       三项控制都稳；第11期（NORCY数字人 3 段）实跑复现，用户确认为准。
#
# 与旧的堆叠式 `build_prompt_cn` 的差异（照范本学到的五条）：
#   ① **一句说一件事**，不做从句套从句；
#   ② **静止控制用正面陈述、每样只说一次** —— 「身体不移动」「头部保持基本不动」
#      「整体动作幅度极小」；不再罗列「躯干、双肩、髋部、双臂、双手、双腿与双脚
#      都停在同一位置」（v1.21 已证：同义反复不累加约束力，只会稀释人物/表演条件）；
#   ③ **首句先给影调**（风格 + **镜头景别指向参考图** + 构图补充 + 灯光 + 构图稳定），不埋进 [Shot 1]；
#      🔴 v1.33 起**不写具体景别名/机位**了 —— 详见 `CN_LEAN_SHOT` 上方注释；
#   ④ **环境用方位词清点**，全部交给 `envDescCn`（建期时按左/上/右/地面写）；
#   ⑤ `<Picture 1>` **不单列定义段**，直接在使用处引用。
#
# 🔴 但**三条画面一致性锁必须留**（09-19 治色彩偏移 / 09-26 治缓慢推拉）：
#    范本只有 5 秒所以没写，我们 9~12 秒的段会漂 —— 已压成一句话保留（CN_LEAN_LOCKS）。
#
# 🔴 口径提醒：官方 Ref2VA 要求六段式写英文，中文是**实测可用的变体**（见 §4）。
#    这里仍是中文稿；要回官方口径置 `promptLang: "en"`。
# ============================================================================
CN_LEAN_POSE_SEATED = "保持原有坐姿，双手交叠放在身前"
CN_LEAN_POSE_STAND = "保持原地站立，身体重心不变"
# 🔴 v1.33（2026-10-14 用户定稿）：**首句不再逐项描述镜头与景别**。
#    旧口径（v1.31~v1.32）是「目标视频采用真人口播风格，**近景，正面平视机位，与原图同景别**，
#    …，**景别既不收紧也不放宽**，…」—— 这些是**景别名 + 机位 + 景别变化方向**的具体描述，
#    写具体了等于在参考图之外**另立一套景别**：模型会拿它当"要达成的目标"，
#    然后在整条片子里慢慢往那个目标靠 —— 正是 §2.0 那条「缓慢推近」的推手
#    （v1.21 ⑯i 已实锤「chest upward」会催出推近，同一个机制）。
#    用户原话：「我们不特别去描述镜头和景别，就写与 <Picture 1> 保持一致。」
#    → 新口径：镜头与景别**一律不单独描述**，固定一句 `机位和景别保持与<Picture 1>一致`；
#       `shotCn` 从"景别与视角"**降级为可选的构图补充**（只写人物在画面中的位置/占比
#       这类跟**人物**有关的事，**不写景别名、不写机位、不写视角**）。
CN_LEAN_SHOT = "机位和景别保持与<Picture 1>一致"
# [Shot 1] 里对景别的呼应 —— 同样只指向参考图，不写具体景别名。
CN_LEAN_SHOT_BRIEF = "景别不变"
# v1.33：`shotCn` 里**不该再出现**的词（景别名 + 机位名 + 景别变化方向）。
#   用途只有一处：`self_check` 里报一条 **WARN**（不拦提交）—— 见该处注释的取舍说明。
CN_SHOT_BAN_WORDS = ("近景", "中景", "远景", "全景", "特写", "半身", "胸上",
                     "景别", "平视", "俯视", "仰视", "机位", "视角")
# 🔴 v1.33：影调首句的风格词里带上「固定镜头」（用户手改稿定稿用词）。
#    ⚠️ 与 v1.32「静止声明全篇只写一处」有张力：现在「固定镜头」共出现 2 处
#       （本句 + `CN_LEAN_STATIC`）→ `check_prompt.py` 的静止同义词基线随之 1 → 2。
#       用户当前选择保留两处，属**已知并接受**的偏差，别再"顺手优化"回 1 处。
CN_LEAN_STYLE = "固定镜头真人口播风格"
# 🔴 v1.32（2026-10-13 用户定稿）：静止声明**只写一句、只此一处**，用词「固定镜头」。
#    旧句「本镜为静态镜头，摄影机锁在三脚架上，机位与镜头全程静止。」= 一处里塞 3 个同义说法，
#    正是 §2.0 说的「同义反复不累加约束力、只稀释人物/环境条件」。
#    官方口径（base-en §4.3）：`Static Shot` 是 motion type token，且官方要求写成
#    **自然动作句**（官方示例 `The camera holds a static shot as the runner exits the frame.`）
#    → 所以这里用动词「保持」，不写「本镜**为**静态镜头」那种名词判断句。
#    ⚠️ 「固定镜头」≡ 官方 `Static Shot` 的中文等价说法；已同步补进
#       CN_STATIC_WORDS / CN_LOCK_PATTERNS / check_prompt 的密度词表，
#       否则新模板每份稿都会误报「缺官方 Static Shot 口径」（2026-10-13 实测踩到）。
CN_LEAN_STATIC = "摄影机全程保持固定镜头。"
# ⚠️ 措辞别改：`摄影机到 S1 的距离在全片保持恒定。` 这个句式被
#    tests/test_prompt_selfcheck.py ⑱p 当作「抽掉距离锁」的替换目标，改了会失配。
# 🔴 2026-11-19（张艳第01期：接力第 4~5 代明显发灰发暗）：色彩锁**不能只说"全片一致"** ——
#    "全片一致"只约束段内，模型仍会按自己的曝光重画整幅；必须给**绝对基准 = <Picture 1>**，
#    把色温/白平衡/饱和度/肤色明暗都钉到参考图上。接力模式下更关键：<Picture 1> 已经是
#    归一化过的帧（见 tools/ref_color.py），于是每一代都被锚回原素材色域。
CN_LEAN_LOCKS = ("全片图像色彩一致：色温、白平衡、饱和度和肤色的明暗都与 <Picture 1> 保持同一水平；"
                 "构图从头到尾保持不变，摄影机到 S1 的距离在全片保持恒定。")
# 口型这句是 2026-10-10 第11期实测后**专门加固**的：音频 1:1 复用时，模型必须让唇形
# 去贴合一段外部音频（它拿不到精确时序），不写这句就会出现「静音段人物仍在张嘴」。
CN_LEAN_LIPS = ("其嘴唇随 <Audio 1> 的语音精确开合，下颌只在音频有声时打开、静音处保持闭合；"
                "头部保持基本不动，眼神直视镜头，整体动作幅度极小，确保构图与景别始终一致。")
# 🔴 必须凑齐官方三层：环境声 / 物体动作声 / 非语言人声（自检 ⑱f 逐词查
#    「底噪」「动作声」「人声」，缺一个就 FAIL）。范本那句只有两层，这里补齐。
CN_LEAN_SOUNDSCAPE = ("室内环境安静，仅有轻微空间混响与极低底噪；无额外物体动作声；"
                      "非语言人声（呼吸、气息停顿）随 <Audio 1> 完整保留。")
CN_LEAN_RETAIN_HOST = "服装、发型、姿态、手部位置与面向镜头的状态"
CN_LEAN_RETAIN_ENV = "背景的墙面处理、陈设物件、色彩体系与光照水平"

# 🔴 2026-11-26（官方《视频扩写 Prompt 写作全能指南》§5.4「说话人、音频来源与台词」）：
#    说话人**第一次出现**时必须给出稳定的声音身份 —— 音高、音色、语速、口音。
#    官方示例：`a quiet, breathy voice` / `a casual young male voice with a playful tone
#    and an easy conversational pace`。
#    中文口径同样要写：H3 靠这段描述把「这副声音是谁的」和 (Sx) 编号绑在一起；缺了它，
#    多人物时模型只能凭编号猜，音色容易往参考图/平均声线漂（2026-11-25 双人物串音的根因之一）。
#    期级可用 `voiceDescCn` 覆盖 —— 写成**谓语式短语**，直接接在「声线」后面。
CN_VOICE_MALE = "低沉厚实、语速中等偏快"
CN_VOICE_FEMALE = "明亮、语速中等"


def voice_desc_cn(ep):
    """说话人的声线描述（官方 §5.4）。期级 `voiceDescCn` 优先，否则按性别兜底。"""
    v = (ep.get("voiceDescCn") or "").strip()
    if v:
        return v
    return CN_VOICE_FEMALE if pron(ep) == "she" else CN_VOICE_MALE

# ============================================================================
# 🔴 v1.35（2026-10-27）**首尾帧双端锁定** —— 把参考图同时声明为「首帧 + 尾帧」
#
# 为什么加（两轮实测，n=12 个样本）：
#   口播版的 `node36` 走 `ref_images.ref_image_0`（参考图条件生成），**没有首帧通道**
#   → 模型每段自由重画整幅，构图属于"它自己可发挥的部分"。实测形态有两种：
#     · 段内缓慢推拉（v1.20 之前的主诉）
#     · **整幅重绘成另一个景别**（2026-10-27 新闻播报 s2_v1：从大特写一路拉到中景，背景中位差 51）
#   把图**显式声明为首帧同时也是尾帧**后（官方 ref-en §2.2 明写图可当 first/keyframe/last frame，
#   §4 表里这种组合叫 `keyframe completion`），模型被约束成"两端都要回到这张图"→ 只能做面部表演。
#
# 实测（同一音轨/同一工作流/唯一变量=提示词，判据 `tools/measure_camera_drift.py` 背景掩膜法）：
#   臂 B（双端锁定 6/6 判静止）vs 臂 A（默认模板 1/5 判静止）→ Fisher 精确检验 双尾 p = 0.0152
#   跨形象照复现：演播室坐姿（3/3 静止）+ 办公室站姿（3/3 静止）
#
# ⚠️ 边界（别当成根治）：末帧**并没有真的**精确回到 <Picture 1> —— 工作流物理上没有尾帧通道。
#   现在是"模型行为变稳了"（概率↓），不是"约束被强制了"。根治仍要换首帧锁定工作流。
# ⚠️ 关掉它：episode.json 里置 `"dualLock": false`（复现老期 / 做对照实验用）。
# ============================================================================
CN_PIC_DUAL = ("<Picture 1> 是 [Shot 1] 的首帧，同时也是 [Shot 1] 的尾帧："
               "本镜的第一帧与最后一帧都是 <Picture 1> 本身。")
# [Shot 1] 首句的替换目标 —— 旧句是「画面从 <Picture 1> 的构图状态开始并保持：」
CN_SHOT_OLD_PREFIX = "[Shot 1] 画面从 <Picture 1> 的构图状态开始并保持："
# 🔴 措辞要求（2026-10-27 踩坑）：这句**必须同时充当「构图指向参考图」那一类约束**
#   （prompt_consistency 的 K1：`构图...<Picture 1>` 30 字内）。第一版只写「以 <Picture 1>
#   为首帧与尾帧」，把旧锚句换掉后 K1 被掏空 → 英文稿 fix 完仍报缺类。所以保留
#   「画面构图以 <Picture 1> 为准」这半句 —— 它既是语义需要，也是 K1 的合法锚。
CN_SHOT_DUAL_PREFIX = ("[Shot 1] 以 <Picture 1> 为首帧与尾帧：画面构图以 <Picture 1> 为准，"
                       "本镜第一帧就是 <Picture 1> 本身，最后一帧精确回到 <Picture 1> 本身，"
                       "中间全程不产生任何构图变化：")
CN_RETAIN_PIC = ("<Picture 1> ([Shot 1] 首帧与尾帧): fully_preserved - "
                 "本镜首帧与尾帧都与 <Picture 1> 完全一致。")
EN_PIC_DUAL = ("<Picture 1> is the first frame of [Shot 1] and also the last frame of [Shot 1]: "
               "the opening and the final frame of the clip are <Picture 1> itself.")
EN_RETAIN_PIC = ("<Picture 1> ([Shot 1] first and last frame): fully_preserved - "
                 "the opening and the final frames of the clip both match <Picture 1>.")
# 官方 ref-en §4 任务类型表：图充当首/中/尾帧 → `keyframe completion`（与 audio reuse 可叠加）
TASK_SUMMARY_BASE = "[reference generation + audio reuse]"
TASK_SUMMARY_DUAL = "[keyframe completion + audio reuse]"


def dual_lock_on(ep):
    """期级开关：**默认开**。`ep["dualLock"] = False` 可关（老期复现 / 对照实验）。"""
    v = ep.get("dualLock", True)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off", "n", "f", "")
    return bool(v)



def _lean_env(env):
    """去掉 `envDescCn` 开头冗余的「与 <Picture 1> 完全相同的」——
    模板已经写了「<Subject 2> 是 <Picture 1> 中的…」，不清理会重复指代。
    """
    e = (env or "").strip()
    e = re.sub(r"^与\s*<?\s*Picture\s*1\s*>?\s*完全相同的[：:]?\s*", "", e)
    e = re.sub(r"^与\s*<Picture\s*1>\s*(完全)?(相同|一致)的[：:]?\s*", "", e)
    return e.strip()


def build_prompt_cn_lean(ep, shot, mode, idx):
    """单镜完整六段式 prompt（**中文 · 极简式 —— 2026-10-10 起的默认**）。

    可选的期级字段（都不填也能跑，走默认值）；建期时按素材写准会更稳：
      `shotCn`      ⚠️ v1.33 起**降级为可选的构图补充**（人物在画面中的位置/占比，
                    例如「双肩抵到画面左右两侧、双手位于画面底部」）。缺省不提。
                    🔴 **别在这里写景别名（近景/中景/特写）或机位（正面平视/略俯），
                    也别写「景别既不收紧也不放宽」** —— 镜头与景别现在由模板固定写成
                    `机位和景别保持与<Picture 1>一致`，写具体了会另立一套景别催出推拉。
      `styleCn`     影调风格，缺省「固定镜头真人口播风格」
      `lightCn`     灯光，缺省留空
      `toneCn`      语气，缺省「平稳、清晰的口播语气」
      `poseCn`      姿态句，缺省按 `posture` 判坐/站
      `envKeepCn`   背景里要「保持原位」的具体元素（方位词清点），缺省泛写
      `retainHostCn`/`retainEnvCn`  retention_analysis 的保留项
      `soundscapeCn` 环境声，缺省室内安静
      `musicCn`      画外音乐，缺省 N/A
    镜级字段：`shot["openStateCn"]` 覆盖开场状态句。
    """
    he = "她" if pron(ep) == "she" else "他"
    seated = is_seated(ep)
    dual = dual_lock_on(ep)   # 🔴 v1.35：首尾帧双端锁定（默认开，见常量区注释）
    host = (ep.get("hostDescCn") or ep.get("hostDesc") or "出镜主播").strip()
    host = re.sub(r"^是\s*", "", host)
    env = _lean_env(ep.get("envDescCn") or ep.get("envDesc") or "") or "与 <Picture 1> 相同的室内环境"
    dur = shot.get("durationSec") or shot.get("duration") or 0
    line = shot.get("line") or ""
    # 🔴 v1.33（2026-10-14 用户定稿）：summary 里的秒数**取一位小数**（用户手改稿写「10.8 秒」，
    #    而不是模板原先原样吐出的「10.751 秒」）。摘要里的秒数只交代片子多长；
    #    真实时长由 node85（截断）与 node71（算帧）按音频实测值处理，写全精度反而读着像"要求精确到毫秒"。
    try:
        dur_txt = ("%g" % round(float(dur), 1)) if dur else "0"
    except (TypeError, ValueError):
        dur_txt = str(dur)

    # 🔴 v1.33：`shotCn` 只当**可选构图补充**用，缺省为空（旧版缺省是「固定中近景，正面平视机位」）。
    shot_cn = (ep.get("shotCn") or "").strip()
    # 🔴 2026-10-10 用户定：**不写「电影质感」**；2026-10-14（v1.33）再进一步：
    #    **镜头与景别一律不单独描述**，只指向参考图（见 `CN_LEAN_SHOT` 的注释）。
    style = (ep.get("styleCn") or "").strip() or CN_LEAN_STYLE
    light = (ep.get("lightCn") or "").strip()
    tone = (ep.get("toneCn") or "").strip() or "平稳、清晰的口播语气"
    voice = voice_desc_cn(ep)   # 官方 §5.4：说话人的稳定声音身份
    pose = (ep.get("poseCn") or "").strip() or (CN_LEAN_POSE_SEATED if seated else CN_LEAN_POSE_STAND)
    env_keep = (ep.get("envKeepCn") or "").strip()
    retain_host = (ep.get("retainHostCn") or "").strip() or CN_LEAN_RETAIN_HOST
    retain_env = (ep.get("retainEnvCn") or "").strip() or CN_LEAN_RETAIN_ENV
    sound = (ep.get("soundscapeCn") or "").strip() or CN_LEAN_SOUNDSCAPE

    # 表演设计：★ 2026-10-10 用户定 —— **[Shot 1] 的主要变动点**。agent 要**分析本镜口播文案**，
    # 给人物设计简单的表情与手势（写进 `shot["performanceCn"]`）。
    # 给了就用；没给才回落「首帧不中性」的通用钩子/承接。
    start = (shot.get("performanceCn") or "").strip()
    if not start:
        start = (shot.get("openStateCn") or "").strip()
    if not start:
        # 🔴 2026-10-29 用户指正（真 bug）：旧版 idx>1 回落成
        #    「本镜开场时{他}的表情**与上一镜结尾自然衔接**」—— 这句是**废指令**：
        #    每段都是独立渲染（单图 + 单音频各推一次），模型根本看不到上一镜；
        #    而且在 v1.35「首帧=尾帧=<Picture 1>」下**自相矛盾**：首帧就是那张图，
        #    没有"承接上一镜"的余地。→ 一律指向 <Picture 1>，不提别的段。
        start = (f"本镜第一个画面就是 <Picture 1> 本身，{he}的表情与 <Picture 1> 一致，"
                 f"不是从一张空白的脸开始。"
                 if dual else
                 f"本镜第一个画面里{he}的表情已经进入状态，不是从一张空白的脸开始。")

    # 🔴 v1.33：镜头与景别**不单独描述** —— 固定一句「机位和景别保持与<Picture 1>一致」，
    #    `shotCn`（构图补充）与 `lightCn` 依次接在后面。三者都不填也不会有空逗号。
    style_line = (f"目标视频采用{style}，{CN_LEAN_SHOT}"
                  + (f"，{shot_cn}" if shot_cn else "")
                  + (f"，{light}" if light else "") + "，构图稳定。")
    # [Shot 1] 里对景别的呼应 —— v1.33 起固定写「景别不变」（旧版是取 shotCn 的首分句，
    # 那会把它变成景别名，正是本次要消掉的东西）。
    shot_brief = CN_LEAN_SHOT_BRIEF
    # summary 里的姿态必须**短**：「保持原有坐姿，双手交叠放在身前」直接插进
    # 「…中{pose}与构图不变」会连读成病句。缺省自动取 pose 的第一个分句。
    pose_brief = ((ep.get("poseBriefCn") or "").strip()
                  or pose.split("，")[0].split(",")[0].strip())
    env_line = (f"<Subject 2> 作为背景，{env_keep}均保持原位。"
                if env_keep else "<Subject 2> 作为背景，其全部元素均保持原位。")

    dd = (f"{style_line}\n"
          f"{(CN_SHOT_DUAL_PREFIX if dual else CN_SHOT_OLD_PREFIX)}{shot_brief}，"
          f"<Subject 1> 位于画面中央，{pose}，身体不移动；{env_line}"
          f"{CN_LEAN_STATIC}{CN_LEAN_LOCKS}"
          f"{start}"
          f"<Subject 1> (S1) 面向镜头，声线{voice}（以 <Audio 1> 为准），以{tone}说出本镜台词："
          f"<d>[Chinese] {line}</d> "
          f"{CN_LEAN_LIPS}")

    return "\n\n".join([
        "subject_definitions:\n" + "\n".join([
            # 🔴 v1.35：双端锁定声明必须**放在最前面** —— 官方 ref-en §2.2 要求先定义
            #    <Picture N> 的角色，后面才引用它；写在中途等于"图已经用了一半才说它是首帧"。
            *([CN_PIC_DUAL] if dual else []),
            f"<Subject 1> 是 <Picture 1> 中{host}。",
            f"<Subject 2> 是 <Picture 1> 中的{env}。",
            "<Audio 1> 是目标视频的口播音频，用于 <Subject 1> (S1) 的语音内容，"
            "并作为本片的最终音轨。",
        ]),
        "summary:\n"
        # 🔴 v1.32（2026-10-13）：summary **不再写「固定机位」**。
        #    官方 ref-en §3 对 summary 的定义 = 「任务类型标记 + 主要引用关系」，**不含镜头行为**；
        #    而「固定机位」是官方运镜词表的 motion type 名 —— 写在开篇等于**提前点亮 camera 节点**
        #    （§2.0 ② 的机制：camera 与"运动"在训练数据里天然同现）。
        #    静止声明改由 `CN_LEAN_STATIC` 在 detailed_description **一处**说清。
        # 🔴 v1.35：任务类型带 dual → `keyframe completion`（官方 §4：图当首尾帧即此类型）。
        f"{TASK_SUMMARY_DUAL if dual else TASK_SUMMARY_BASE} 目标视频为 {dur_txt} 秒单镜口播："
        f"<Subject 1> 在 <Subject 2> 中{pose_brief}与构图不变，按 <Audio 1> 的内容说话，"
        "<Audio 1> 1:1 复用为本片完整音轨。",
        "retention_analysis:\n" + "\n".join([
            f"<Subject 1> (出现在 [Shot 1]): fully_preserved - 保留其{retain_host}。",
            f"<Subject 2> (出现在 [Shot 1]): fully_preserved - 保留{retain_env}。",
            *([CN_RETAIN_PIC] if dual else []),
            "<Audio 1>: fully_copy - <Audio 1> 1:1 复用为本片完整音轨。",
        ]),
        "detailed_description:\n" + dd,
        "overall_soundscape:\n" + sound,
        "non_diegetic_music:\n" + ((ep.get("musicCn") or "").strip() or "N/A"),
    ])


def prompt_of(ep, shot, mode, idx):
    """取本镜要提交的 prompt：**agent 手写优先**，没有才回退模板。

    用户 2026-09-17 定：提示词由 agent 结合音频文案与形象照，调 h3-prompt-writing
    技能现写，**不展示给用户**，直接传入 node 95。

    agent 把结果写到 `shot["promptEn"]`（episode.json 里），本函数优先取用。
    兼容 `shot["prompt"]` 别名。

    ⚠️ 返回的是**存档原文**（可能带引号）。提交前一律经 `finalize_prompt()` 强制剥引号
       —— 剥的是"引号"这个字符本身，逐字口播一个字不少（引号本来也不发声）。
    """
    for k in ("promptEn", "prompt"):
        v = shot.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return build_prompt(ep, shot, mode, idx)


def finalize_prompt(raw):
    """提交前的最后一道：强制剥引号（字幕元凶）。

    返回 `(剥后 prompt, 剥掉几处)`。2026-09-18 实锤：唯一带引号的那一镜唯一出了
    烧入字幕。所以无论 prompt 来自 agent 手写还是模板回退，**都过这一道**。
    """
    txt = str(raw or "")
    return strip_quotes(txt), count_quotes(txt)


def prompt_source(ep, shot):
    """本镜 prompt 是 agent 手写还是模板回退（看板/日志用）"""
    for k in ("promptEn", "prompt"):
        v = shot.get(k)
        if isinstance(v, str) and v.strip():
            return f"agent 手写（{len(v.strip())} 字符）"
    return "⚠ 模板回退（agent 尚未写 prompt）"


def prompt_export(ep, shot):
    """给看板「一键复制」用的提示词文本 —— 与**提交时实际送进 node 95 的那份**逐字一致。

    🔴 2026-09-18：用户要求在看板上点「✍ 提示词就绪」就能把这一镜的提示词复制走。
    两条约束：
      · **不回退模板** —— 只有 agent 手写过（`promptEn` / `prompt` 有值）才给文本，
        没写就返回空串（看板据此保持"不可点"）。否则用户会复制走一份模板 prompt
        却以为是自己那份。
      · **过 `finalize_prompt()` 剥引号** —— 与提交路径同源。复制出去的文本拿去别处
        用，不会再把引号带成烧入字幕（引号不发声，逐字口播一个字不少）。

    ⚠️ 这**改动了原先"提示词不展示给用户"的约定**（2026-09-17 定）—— 属于用户
       2026-09-18 明确要求的新交互，以新需求为准。
    """
    for k in ("promptEn", "prompt"):
        v = shot.get(k)
        if isinstance(v, str) and v.strip():
            return finalize_prompt(v.strip())[0]
    return ""


def build_nodes(ep, shot, mode, base):
    """节点绑定：**单图槽**（node 36 = 形象照）+ 音频槽（node 34 = 本段口播音轨）

    与 H3 定制版的根本差异：
      · 本工作流全流**只有 1 个图槽**，且**没有场景图** —— 环境完全由形象照自带
        （定制版是 4 槽必满，空槽会被上一单残留图污染，所以那里必须重复填形象）
      · 音频恒为「本段切出来的克隆音轨」，1:1 复用（不存在"参考音色"分支）
    """
    imgs = ep.get("images") or {}
    # ★ 2026-10-03：支持**每镜独立形象图** —— shot["image"] 优先（一支片里换机位/换场景时用），
    #    没设该字段就回落到期级 images.host（旧行为完全不变，向后兼容）。
    host = str(shot.get("image") or "").strip() or imgs.get("host") or ep.get("hostImage") or ""

    def abspath(v):
        if not v:
            return ""
        p = Path(v)
        if p.is_absolute():
            return str(p).replace("\\", "/")
        for cand in (base / v, base.parent / v, base.parent.parent / v):
            if cand.exists():
                return str(cand.resolve()).replace("\\", "/")
        return str((base / v).resolve()).replace("\\", "/")

    nodes = [
        {"nodeId": "36", "fieldName": "image", "fieldValue": abspath(host)},
    ]

    audio = ep.get("audio") or {}
    afile = ""
    for c in audio.get("segClips") or []:
        if str(c.get("segment")) == str(shot.get("id")):
            afile = c.get("file") or ""
            break
    if not afile:
        afile = audio.get("file") or ""
    if afile:
        nodes.append({"nodeId": "34", "fieldName": "audio",
                      "fieldValue": abspath(afile)})
    return nodes


# ---------------- 自检 ----------------
def self_check(ep, items, mode):
    """返回 [(level, msg)]，level ∈ PASS/WARN/FAIL"""
    out = []

    def add(lv, m):
        out.append((lv, m))
    # 🔁 2026-11-13：用户要求优先（见 SKILL.md「0. 最高优先」）。
    #    期上显式标了 allowMotion=true 时，把「机位必须静止」这条从 FAIL 降为 WARN ——
    #    运动镜头本来就不是固定机位，硬拦等于把用户的明确要求挡死。
    #    （代价仍在：脸漂/背景变形靠抽帧人工确认，脚本不替人拍板。）
    allow_motion = bool(ep.get("allowMotion"))

    SIX = ["subject_definitions", "summary", "retention_analysis",
           "detailed_description", "overall_soundscape", "non_diegetic_music"]
    # 2.2 🔴 v1.33（2026-10-14 用户定稿）：`shotCn` 里**不该再带镜头与景别**。
    #   为什么值得单列一条：v1.32 ⑧ 量到的那条 **+35.7% 前推**，根因正是 `shotCn`
    #   写的「固定中景」**比参考图（坐姿七分身）更紧** —— 写死的景别 = 在参考图之外
    #   另立一套，模型会一路往里推。现在 `shotCn` 只该写**构图补充**
    #   （人物在画面中的位置/占比，例：`双肩抵到画面左右两侧、双手位于画面底部`）。
    #   ⚠️ **只 WARN 不 FAIL**（这是刻意的）：v1.33 之前建的期普遍带着旧缺省
    #   「固定中近景，正面平视机位」（本机 12 期里 11 期如此）—— FAIL 会把它们的
    #   重跑**直接挡死**，那比漂移更贵。而这条提示是**真的**（旧值确实会被原样拼进首句），
    #   看到就顺手清一下即可。要升级成硬闸，先想清楚怎么处理这批历史期。
    if any(is_cn_prompt(it.get("prompt") or "") for it in items):
        _sc = (ep.get("shotCn") or "").strip()
        _sc_hit = [w for w in CN_SHOT_BAN_WORDS if w in _sc]
        if _sc_hit:
            add("WARN", f"[ep] shotCn 里带了镜头/景别词 {_sc_hit} —— v1.33 起 shotCn 只写"
                        f"「人物在画面中的位置/占比」；景别与机位统一由模板写"
                        f"「{CN_LEAN_SHOT}」。写死的景别会催出缓慢推拉（v1.32 实测 +35.7%）。"
                        f"当前值：{_sc[:60]}")
    for it in items:
        sh, p = it["shot"], it["prompt"]
        tag = f"{sh.get('id')}"
        cn_prompt = is_cn_prompt(p)          # ★ 中文稿走中文判据（英文稿不受影响）

        # 0 ★ prompt 来源闸（本版最关键的新闸）
        #   用户 2026-09-17 定的流程：提示词由 agent 结合「本镜文案 + 形象照」调
        #   h3-prompt-writing 现写，不展示给用户、直接进 node95。
        #   所以「没写 promptEn 就提交」= agent 漏了一步，必须**当众拦下**，
        #   而不是静默回退模板 —— 静默回退会让成片质量悄悄降级且无人察觉。
        #   逃生门：episode.json 里显式置 allowTemplatePrompt=true（应急/回归测试）。
        if not (sh.get("promptEn") or sh.get("prompt")):
            if ep.get("allowTemplatePrompt"):
                add("WARN", f"[{tag}] 没有 agent 手写的 promptEn，本次用模板回退"
                            f"（allowTemplatePrompt=true）")
            else:
                add("FAIL", f"[{tag}] 缺 agent 手写提示词（shot.promptEn）—— 请先用 "
                            f"h3-prompt-writing 按本镜文案写 Ref2VA 六段式 prompt 再提交；"
                            f"确需模板回退请把 episode.json 的 allowTemplatePrompt 置 true")

        # 1 六段式齐全（顺序也要对）
        pos = [p.find(s + ":") for s in SIX]
        if any(x < 0 for x in pos):
            add("FAIL", f"[{tag}] 六段式缺段：{[SIX[i] for i, x in enumerate(pos) if x < 0]}")
        elif pos != sorted(pos):
            add("FAIL", f"[{tag}] 六段式顺序不对，必须按 {SIX} 排列")

        # 1.5 ★ 六段式字段名后必须是**真换行**（2026-09-27 实锤，第09期三份提示词全中）
        #     本机用 heredoc（`cat > x.py <<'EOF'`）写脚本时，字符串**中部**的 `\n` 会被
        #     Git-Bash 的路径转换改写成字面 `/n`（**独立成串**的 `"\n"` 不受影响）→ 落盘的
        #     prompt 变成 `subject_definitions:/n<Subject 1> is ...`，六段式整个塌成一行。
        #     🔴 旧检查只比对 `find("字段名:")` 的**位置递增**，而字面 `/n` 一点都不影响
        #     位置递增 → 三份带坏结构的 prompt 曾一路通过自检、差一步就提进 RH。这条钉死它。
        #     ⚠️ 与「引号」同理：这不只是美观问题 —— 六段式是模型读结构的抓手，塌了就是白跑一次。
        bad_nl = []
        for s in SIX:
            i = p.find(s + ":")
            if i < 0:
                continue
            j = i + len(s) + 1
            if j >= len(p) or p[j] != "\n":
                bad_nl.append(s)
        if bad_nl:
            add("FAIL", f"[{tag}] 六段式字段名后不是真换行（疑似被写成字面 /n）：{bad_nl}"
                        f" —— prompt 结构已塌；写脚本请用 Write 工具而不是 heredoc")
        elif "/n" in p:
            add("WARN", f"[{tag}] prompt 里出现字面 /n，确认不是换行被改写的残留")

        # 2 机位静止声明（中文稿认中文等价说法，见 CN_STATIC_WORDS）
        if cn_prompt:
            if not any(w in p for w in CN_STATIC_WORDS):
                if allow_motion:
                    add("WARN", f"[{tag}] 未声明机位静止 —— 本期 allowMotion=true，"
                                f"按用户要求允许运动镜头；请**抽帧确认**人脸/服装/背景一致")
                else:
                    add("FAIL", f"[{tag}] 中文稿缺机位静止声明（{'/'.join(CN_STATIC_WORDS[:4])}…）")
        elif "locked off" not in p and "held completely steady" not in p:
            add("FAIL", f"[{tag}] 缺机位静止声明（locked off / held completely steady）")

        # 2.5 🔴 画面一致性锁（防**段间色彩偏移** / 防构图与机位漂）
        #     2026-09-19 用户实测：按这三条改完提示词后连跑 ~10 条视频，色彩偏移**有效解决**。
        #     ⚠️ 只 WARN 不 FAIL —— 措辞允许 agent 自己组织，只要语义在场（防误拦真提交）。
        pl = p.lower()
        lack = []
        if cn_prompt:
            # 中文稿：按中文等价说法判定（仍只 WARN，容错优先；Static Shot 已并入上表）
            for human, pat in CN_LOCK_PATTERNS:
                if not re.search(pat, p):
                    lack.append(human)
        else:
            if not re.search(r"consistent (?:image )?colou?r", pl):
                lack.append("图像色彩一致（`Maintain consistent image color.`）")
            if "first frame to the last frame" not in pl:
                lack.append("构图首末帧全等（`… identical to <Picture 1> from the first frame to "
                            "the last frame.`）")
            if "distance between the camera and" not in pl:
                lack.append("机位距离恒定（`The distance between the camera and S1 remains constant "
                            "for the entire clip.`）")
        # ★ 2026-09-26 新增第 4 条：**官方 Static Shot 口径**
        #   为什么单列：前面三条管的是构图/色彩/机位距离，**"镜头有没有在推拉"它们不管**。
        #   实测（C1 第01期 s2）：老措辞 `locked off … held completely steady` 照样推了
        #   x1.000→x1.400（+27~33%）。官方词表里"镜头不动"的定义词是 `Static Shot`。
        if not cn_prompt and "static shot" not in pl:
            lack.append("官方 Static Shot 口径（`…the camera holds a Static Shot, so the camera "
                        "position and the lens remain still…` —— 官方 base-en §4.3 定义词；"
                        "不写它只写 locked off，实测压不住缓慢推拉）")
        if lack:
            add("WARN", f"[{tag}] 缺画面一致性锁/镜头静止锁 {lack} —— 段间会出**色彩偏移/构图"
                        f"漂移/缓慢推拉**（2026-09-19 补三条锁后色彩偏移解决；2026-09-26 补 "
                        f"Static Shot 治推拉）")

        # 3 运镜词
        low = p.lower()
        hit = sorted({m.group(0).lower() for m in CAM_MOVE_RE.finditer(low)})
        if hit:
            add("FAIL", f"[{tag}] 出现运镜词 {hit} —— 固定机位范式不允许设计运镜")
        # 3.5 ★ 2026-10-05：中文稿的**否定式运镜罗列**单独告警
        #   用户给的中文样例里写了「无推拉或摇移」——这正是 v1.21 实锤过的坑：
        #   文本编码器不理解否定，`NO PAN / NO ZOOM` 照样把 pan/zoom 送进上下文。
        #   只 WARN（不拦提交）：措辞升级为「镜头正面静止陈述 + 删掉否定词」。
        if cn_prompt:
            neg = sorted(set(CN_NEG_CAM_RE.findall(p)))
            if neg:
                add("WARN", f"[{tag}] 中文稿出现否定式运镜罗列 {neg} —— 文本编码器不理解否定，"
                            f"「无推拉/无摇移」等于递给模型一份运镜菜单。把静止**正面讲一次**"
                            f"（固定机位锁定、画面全程不动），然后删掉这些否定词。")

        # 4 语速（本版语速由 TTS 决定，改不了 → 只告警，用于发现"克隆语速异常"）
        syl = sh.get("syllables") or syllables(sh.get("line"))
        dur = float(sh.get("durationSec") or 0)
        v = speed_of(syl, dur)
        if v > SPEED_MAX:
            add("WARN", f"[{tag}] 语速 {v:.2f} 超硬极限 {SPEED_MAX}（TTS 念太快，字可能被吞）")
        elif v > 5.2 or (v and v < SPEED_MIN):
            add("WARN", f"[{tag}] 语速 {v:.2f} 偏离舒适区 [{SPEED_MIN}, 5.2]（TTS 决定，仅提示）")

        # 5 时长（本版 = 音频片段真实时长；硬校验见 #10.5）
        if dur > DUR_MAX + 1e-6:
            add("FAIL", f"[{tag}] 时长 {dur:.1f}s 超单次生成上限 {DUR_MAX:g}s（模型限制）")
        elif dur < 1.0:
            add("WARN", f"[{tag}] 时长 {dur:.1f}s 过短（H3 最短 3s，太短的片段建议并回上一段）")

        # 6 模式 ↔ 语义一致（本版恒为 audio reuse：音频 1:1 复用）
        low_p = p.lower()
        if cn_prompt:
            reuse_ok = any(k in p for k in CN_REUSE_WORDS)
        else:
            reuse_ok = any(k in low_p for k in
                           ("fully_copy", "reuse", "reused", "1:1", "complete supplied audio"))
        if not reuse_ok:
            add("FAIL", f"[{tag}] prompt 没说明音频是 1:1 复用 —— 请按 h3-prompt-writing 的 "
                        f"Ref2VA 范式写 `<Audio 1>: fully_copy` 与 "
                        f"`[reference generation + audio reuse]`；中文稿写「音频 1:1 复用」即可")
        if "voice clone" in low_p or (cn_prompt and "声音克隆" in p):
            add("FAIL", f"[{tag}] prompt 出现 voice clone —— 本版音频就是最终音轨（1:1 复用），"
                        f"写成克隆会让模型重建音色，口型对不上")

        # 6.6 🔴 v1.35 首尾帧双端锁定（2026-10-27 起）
        #   为什么这里只报 WARN 不报 FAIL：模板默认已经产出（新期不会缺），只有**手写稿/老稿**
        #   才会缺；而生产路径上 `write_prompts.py` 每次写完都会跑 `prompt_consistency --fix`
        #   自动补齐（那边是 FAIL + 修复）。单份体检若硬 FAIL，会把历史期的重提交全部卡住。
        if "<Picture 1>" in p or "<Picture1>" in p.replace(" ", ""):
            low_dual = p.lower()
            has_dual = (("首帧" in p and "尾帧" in p)
                        or ("first frame" in low_dual and "last frame" in low_dual))
            if not has_dual:
                add("WARN", f"[{tag}] 缺「首帧 = 尾帧」双端锁定声明 —— 2026-10-27 实测 n=12："
                            f"声明后 6/6 判静止，未声明 1/5（Fisher p=0.015）。"
                            f"`prompt_consistency.py --fix` 或 `write_prompts.py` 会自动补")
            elif "keyframe completion" not in low_dual:
                add("WARN", f"[{tag}] 有首尾帧声明，但 summary 任务类型还是 "
                            f"`[reference generation + audio reuse]` —— 官方 ref-en §4："
                            f"图当首/尾帧时为 `[keyframe completion + audio reuse]`")

        # 6.5 引号自动剥离结果（提示词存了引号 → 提交前已被剥掉，提醒洗存档）
        if it.get("quotesStripped"):
            add("WARN", f"[{tag}] 存档 prompt 里有 {it['quotesStripped']} 处引号（字幕元凶）→ "
                        f"本次提交前**已自动剥掉**。建议用 `write_prompts.py` 重写一次，"
                        f"把 episode.json 里的存档也洗干净")

        # 7 引号（字幕元凶）—— 🔴 **全篇查，不放过 <d> 台词容器**
        #   2026-09-18 首跑实锤：6 个成片里唯一出烧入字幕的那一镜，其 <d> 台词恰好是唯一
        #   带中文引号的；画面里的字幕就是 <d> 原文按标点切块渲染的。
        #   ⇒ 当天"只查描述部分、<d> 豁免"的放宽是**错的**，已收回。
        #   正常路径下 write_prompts.py 会在写入时自动剥引号，所以这条 FAIL 只在
        #   **手改 JSON 绕过写入脚本**时才会响 —— 那就该拦。
        qs = find_quotes(p)
        if qs:
            d_block = D_ANY_RE.search(p)
            in_d = bool(d_block) and bool(find_quotes(d_block.group(0)))
            add("FAIL", f"[{tag}] prompt 出现引号 {qs[:6]}"
                        f"{'（就在 <d> 逐字口播容器内）' if in_d else ''} —— "
                        f"官方 base-en §4.5：双引号 = 屏幕文字。2026-09-18 实锤：唯一带引号的"
                        f"那一镜唯一出了烧入字幕。引号不发声，剥掉不影响口型/音频 —— "
                        f"用 write_prompts.py 写入会自动剥")

        # 8 自造约束块
        for b in FORBIDDEN_BLOCKS:
            if b in p:
                add("FAIL", f"[{tag}] 出现自造约束块/弃用措辞 “{b}”（官方 refs 中 0 次出现）")

        # 9 逐字口播容器（语言标签：中文 `[Chinese]` / 英文 `[English]` / 日语 `[Japanese]`，
        #   官方 base-en §4.4）
        line = sh.get("line") or ""
        m_d = D_TAG_RE.search(p)
        if not m_d:
            add("FAIL", f"[{tag}] 缺 <d>[Chinese] …</d> / <d>[English] …</d> / "
                        f"<d>[Japanese] …</d> 逐字口播容器")
        else:
            got = m_d.group(1).strip()
            # ⚠ 比对前归一化两件事，**都不改一个字**：
            #   ① 空白差异 —— line 里保留的是用户原文的分行换行，搬进 <d> 必须能写成一行，
            #      否则会破坏六段式结构；
            #   ② 引号差异 —— prompt 里引号被强制剥掉（防字幕），line 保留原文（看板要给人看），
            #      引号不发声所以两者等价。
            #   文字本身仍**逐字比对** —— 漏字/改字/错配照样 FAIL。
            same = norm_verbatim(got) == norm_verbatim(line)
            if not same:
                add("FAIL", f"[{tag}] <d> 块内容与 line 不一致\n         line = {line!r}\n         <d>  = {got!r}")

            # 9.2 <d> 内标点规范化 —— 🔴 2026-11-26（官方《视频扩写 Prompt 写作全能指南》§5.4）：
            #     「标点统一使用表达句意所需的基础书面标点（, . ? !），删除重复波浪号、emoji、
            #      项目符号以及重复或装饰性标点；完整陈述句/疑问句/感叹句分别在 </d> 前以 . ?
            #      ! 结束。」中文稿对应「，。？！、；：」。
            #     这不是美观问题：TTS 按标点断句，装饰符会念出怪停顿或直接把符号读出来。
            #     只 WARN —— 老期里已有这类稿子，FAIL 会把它们的重跑挡死。
            _bad = sorted(set(re.findall(r"[~～…—＋+*#@$%^&|\\/\[\]{}（）()<>「」『』【】《》〈〉]", got)))
            _dup = re.findall(r"([，。？！、；：])\1+", got)
            if _bad or _dup:
                add("WARN", f"[{tag}] <d> 内有非基础标点 {_bad[:6]}"
                            f"{('／重复标点 ' + str(_dup[:4])) if _dup else ''} —— 官方 §5.4："
                            f"<d> 只保留基础标点（，。？！、；：），装饰符与重复标点会让 TTS 断句跑偏。")

        # 9.5 语言标签要与 line 的实际语种对上（只 WARN —— 音轨是 1:1 复用的成品，
        #     标签错的代价是模型对"该说什么话"的理解被误导，不改字幕/不改口型）
        m_lang = D_LANG_RE.search(p)
        if m_lang:
            ltag = m_lang.group(1)
            line_has_cjk = bool(re.search(r"[\u4e00-\u9fa5]", line))
            # 假名（平假名 / 片假名）→ 判为日语。⚠ 必须先于汉字判定：
            # 日语台词「家里にゴキブリ」既有汉字又有假名，若按汉字先判会被当成中文。
            line_has_kana = bool(re.search(r"[\u3040-\u309f\u30a0-\u30ff]", line))
            if line_has_kana:
                want, human = "Japanese", "日语"
            elif line_has_cjk:
                want, human = "Chinese", "中文"
            else:
                want, human = "English", "英文"
            if ltag != want and not (ltag == "中文" and want == "Chinese"):
                sug = "中文" if (cn_prompt and want == "Chinese") else want
                add("WARN", f"[{tag}] 语言标签与文案语种不符：line 是{human}，"
                            f"容器却写的 <d>[{ltag}] → 建议改成 <d>[{sug}]")

        if m_d and re.search(r"\[(?:Chinese|中文)\]", m_d.group(0)) and re.search(r"\d", m_d.group(1)):
            add("WARN", f"[{tag}] <d> 块内有阿拉伯数字 → 中文 TTS 易歧义读错，建议写中文读音（九十八万）")

        # 9.7 ★ 2026-10-05：按**官方口径**补三条体检（依据 MiniMax-AI/MiniMax-H3 @ b7227fa
        #     的 `references/base-en.txt` §4.6/§4.7 与 `ref-en.txt`）
        #   ① `overall_soundscape` 官方定义是三层：环境声 / 物体动作声 / 非语言人声 ——
        #      写成「随完整信号一并保留」这种套话等于没写，直接影响出片音效层次。
        #   ② `non_diegetic_music` 没有画外音乐时官方要求写 `N/A`；
        #      有音乐时要写乐器/速度/节奏/力度，**不许用抽象情绪词或解释配乐的情感功能**。
        #   ③ `detailed_description` 官方基准 350–500 英文词。中文没有官方基准，这里只卡
        #      **信息量明显不足**（<250 汉字）与**明显臃肿**（>900 汉字，v1.21 实锤堆叠会稀释权重）。
        sound = re.search(r"overall_soundscape:\s*\n?(.*?)(?=\n\s*\n|\Z)", p, re.S)
        if sound:
            s_body = sound.group(1)
            # 🔴 2026-10-05 修（**假告警**，英文路径）：
            #   ① 原来没有 re.I，英文模板首字母大写（"Room tone:"）一律匹配不上；
            #   ② 英文词表缺 "action sound / physical"，而模板写的正是
            #      "Physical action sounds:"。⇒ 英文稿恒判 1/3 层，被误报。
            #   判据必须覆盖**中文模板与英文模板实际写出的字面**，
            #   改模板措辞时记得回来 grep 一遍这两份正文。
            layers = sum(bool(re.search(rx, s_body, re.I)) for rx in
                         (r"环境|底噪|房间声|空间声|ambient|room\s*tone",
                          r"动作声|物体|脚步|碰撞|object|footstep|action\s*sound|physical\s+action",
                          r"呼吸|气息|人声|唇齿|breath|vocal"))
            if layers < 2:
                add("WARN", f"[{tag}] overall_soundscape 只写到 {layers}/3 层 —— 官方定义是"
                            f"「环境声 + 物体动作声 + 非语言人声」三层，写成套话等于没写")
        music = re.search(r"non_diegetic_music:\s*\n?(.*?)\Z", p, re.S)
        if music:
            m_body = music.group(1).strip()
            if not m_body:
                add("WARN", f"[{tag}] non_diegetic_music 段为空 —— 没有画外音乐时要写 N/A")
            elif (m_body.upper() not in ("N/A", "无", "NONE")
                  and not re.search(r"乐器|速度|节奏|力度|音量|钢琴|弦乐|鼓|吉|琴|管风|"
                                    r"instrument|tempo|rhythm|dynamic", m_body, re.I)):
                add("WARN", f"[{tag}] non_diegetic_music 建议写乐器/速度/节奏/力度，"
                            f"没有画外音乐就直接写 N/A —— 官方禁止抽象情绪词与「解释配乐的情感功能」")
        dd = re.search(r"detailed_description:\s*\n?(.*?)(?=\n\s*\n\s*overall_soundscape:|\Z)", p, re.S)
        if dd:
            body = dd.group(1)
            han = len(CN_HAN_RE.findall(body))
            words = len(re.findall(r"[A-Za-z][A-Za-z'\-]*", body))
            if cn_prompt and han and han < 250:
                add("WARN", f"[{tag}] detailed_description 偏短（{han} 汉字）—— 官方基准是 "
                            f"350–500 英文词，信息量要与之对齐")
            elif cn_prompt and han > 900:
                add("WARN", f"[{tag}] detailed_description 偏长（{han} 汉字）—— 堆叠会稀释权重"
                            f"（v1.21 实锤：同义反复不累加约束力，还会稀释人物/表演的有效条件）")
            elif not cn_prompt and words and not (250 <= words <= 600):
                add("WARN", f"[{tag}] detailed_description {words} 英文词 —— 官方基准 350–500 词")
        # 9.8 ★ 2026-10-05：半句跨段时官方有专门的标记，别硬写成整句
        #     `<scenetrans>` = 同一句台词跨切口（两段都要标）；`<cutoff>` = 语音被视频结尾截断。
        _ln = (line or "").strip()
        if _ln and not re.search(r"[。！？；\.!?;]\s*$", _ln):
            add("WARN", f"[{tag}] 本段台词结尾不是句末标点（…{_ln[-12:]}）—— 像是被切开的半句。"
                        f"若语音跨段连续，官方标记是 `<scenetrans>` + "
                        f"`carries over from the previous shot`；被结尾截断用 `<cutoff>`。")

        # 10 槽位必满（本版是**单图槽 + 单音频槽**）
        ids = [str(n["nodeId"]) for n in it["nodes"] if n.get("fieldValue")]
        if "36" not in ids:
            add("FAIL", f"[{tag}] 图槽 node36（形象照）为空 —— 唯一图槽更不能空")
        if "34" not in ids:
            add("FAIL", f"[{tag}] 音频槽 node34 为空（音频是本次的命根子）")

        # 9.9 🔴 2026-10-29（用户指正）：**每段都是独立渲染的**，模型看不到别的段。
        #    所以提示词里任何「与上一镜衔接 / 延续上一镜」的**画面或表演**指令都是**空的**，
        #    而且与 v1.35「首帧 = 尾帧 = <Picture 1>」自相矛盾（首帧已经是那张图，没有承接的余地）。
        #    ⚠️ **唯一例外**：官方 `<scenetrans>` 的 `carries over from the previous shot`
        #    是**音频跨段标记**（半句台词跨切口），合法，先摘掉再查。
        #    只 WARN 不 FAIL：历史期里可能已经这么写了，硬拦会把重跑全部挡死。
        for _it in items:
            _p = _it.get("prompt") or ""
            if not _p:
                continue
            _p2 = re.sub(r"<scenetrans\b.*?</scenetrans>", "", _p, flags=re.S | re.I)
            _p2 = _p2.replace("carries over from the previous shot", "")
            _hit = re.findall(r"(?:上一镜|前一镜|上一段|前一段|previous shot|previous clip)",
                              _p2, flags=re.I)
            if _hit:
                _sh = _it.get("shot") or {}
                add("WARN", f"[{_sh.get('id') or 'shot'}] 出现跨段引用 {sorted(set(_hit))} —— "
                            f"**每段独立渲染，模型看不到上一镜**，这类「衔接/延续上一镜」的指令"
                            f"无法执行，且与「首帧=尾帧=<Picture 1>」矛盾。"
                            f"改成「本镜第一个画面就是 <Picture 1> 本身」即可。")

        # 10.5 🔴 音频时长硬校验：node85.duration 必须 == 音频真实时长
        afile = next((n.get("fieldValue") for n in it["nodes"]
                      if str(n.get("nodeId")) == "34"), "")
        if afile and Path(str(afile)).exists():
            real = audio_duration(afile)
            if real <= 0:
                add("WARN", f"[{tag}] 读不出音频时长（{Path(str(afile)).name}）—— 无法校验 duration")
            else:
                gap = abs(float(dur) - real)
                if gap > DUR_MATCH_TOL:
                    add("FAIL", f"[{tag}] duration={dur:.2f}s 与音频真实时长 {real:.2f}s 不符"
                                f"（差 {gap:.2f}s，容差 {DUR_MATCH_TOL:g}s）—— "
                                f"H3 的 node85 会按外面填的值截断音频、node71 又按音频长度算帧数，"
                                f"两者不一致必出问题")
                if dur > 0 and real > DUR_MAX + 1e-6:
                    add("FAIL", f"[{tag}] 音频片段 {real:.2f}s 超单次生成硬上限 {DUR_MAX:g}s —— "
                                f"必须重新切割（多切一段）")

        # 11 英文洁净度：除 <d> 口播块外，不得出现汉字
        #    ★ 2026-10-05：**只对英文稿生效**。中文稿正文天然全是汉字，
        #      按语种分流后不能再拿这条去拦它（否则中文稿必挂）。
        body = D_ANY_RE.sub("", p)
        cn = re.findall(r"[\u4e00-\u9fa5]+", body)
        if cn and not cn_prompt:
            add("FAIL", f"[{tag}] 英文 prompt 混入中文 {cn[:4]}"
                        f"{'…' if len(cn) > 4 else ''} —— 多半是 hostDescEn 漏填")

        # 12 素材存在性（图/音缺任何一项，提交必失败或画面跑偏）
        miss = [n for n in it["nodes"]
                if n.get("fieldValue") and not Path(str(n["fieldValue"])).exists()]
        if miss:
            add("FAIL", f"[{tag}] 素材文件不存在：" + "；".join(
                f"node{n['nodeId']}={Path(str(n['fieldValue'])).name}" for n in miss))

    if not any(lv == "FAIL" for lv, _ in out):
        add("PASS", f"{len(items)} 镜 prompt 自检全过（六段式 / 固定机位 / 无运镜 / 无双引号 / "
                    f"音频 1:1 复用一致 / 单图槽满 / **duration = 音频真实时长**）")
    return out


# ---------------- 主流程 ----------------
def main():
    ap = argparse.ArgumentParser(description="episode.json → 每镜官方六段式 prompt + 自检")
    ap.add_argument("episode", help="episode.json 路径")
    ap.add_argument("--shot", help="只处理某镜（id 如 s1）")
    ap.add_argument("-o", "--out", help="prompts.json 输出路径（默认 episode 目录）")
    ap.add_argument("--taskspec", help="额外导出单镜 taskspec.json（配合 --shot）")
    ap.add_argument("--dry-run", action="store_true", help="只打印不写盘")
    ap.add_argument("--quiet", action="store_true", help="不打印完整 prompt")
    args = ap.parse_args()

    ep_path = Path(args.episode)
    if not ep_path.exists():
        die(f"episode.json 不存在：{ep_path}")
    ep = load_json(ep_path)
    base = ep_path.parent
    # 本版音频恒为「克隆后切出来的本段音轨」→ 永远 1:1 复用；voice_clone 分支仅作兼容
    mode = ep.get("audioMode") or (ep.get("audio") or {}).get("mode") or "full_track"
    shots = ep.get("shots") or []
    if not shots:
        die("episode.json 里没有 shots")
    if args.shot:
        shots = [s for s in shots if str(s.get("id")) == args.shot]
        if not shots:
            die(f"没有 id = {args.shot} 的镜头")

    items = []
    for i, sh in enumerate(shots, 1):
        clean_p, nq = finalize_prompt(prompt_of(ep, sh, mode, i))
        items.append({
            "id": sh.get("id"),
            "label": sh.get("label"),
            "durationSec": sh.get("durationSec"),
            "syllables": sh.get("syllables") or syllables(sh.get("line")),
            "shot": sh,
            "source": prompt_source(ep, sh),
            "prompt": clean_p,                 # ← 提交与自检都用这一份（已强制剥引号）
            "quotesStripped": nq,              # ← 存档里有几处引号被剥（>0 会告警）
            "nodes": build_nodes(ep, sh, mode, base),
        })

    print("=" * 78)
    print(f"prompt 生成 · {ep.get('episode') or ep_path.parent.name} · "
          f"音频 = 1:1 复用（克隆音轨切片）")
    print("=" * 78)
    for it in items:
        print(f"  {it['id']}: prompt 来源 = {it['source']}")
    if not args.quiet:
        for it in items:
            print()
            print(f"--- {it['label']} ({it['id']}) · {float(it['durationSec'] or 0):.1f}s · "
                  f"{it['syllables']} 音节 · 语速 "
                  f"{speed_of(it['syllables'], float(it['durationSec'] or 1)):.2f} " + "-" * 20)
            print(it["prompt"])
            print()
            print("节点绑定：")
            for n in it["nodes"]:
                print(f"   [{n['nodeId']:>3}] {n['fieldName']:<8} = {n['fieldValue']}")

    checks = self_check(ep, items, mode)
    print()
    print("=" * 78)
    print("机械自检")
    print("=" * 78)
    for lv, m in checks:
        icon = {"PASS": "✅", "WARN": "⚠️ ", "FAIL": "❌"}[lv]
        print(f" {icon} {m}")
    fails = sum(1 for lv, _ in checks if lv == "FAIL")

    if args.taskspec:
        if len(items) != 1:
            die("--taskspec 需要配合 --shot 使用（一次只导一镜）")
        it = items[0]
        spec = {
            "project": f"{ep.get('client') or ''}-{ep.get('episode') or ''}-{it['id']}".strip("-"),
            "phase": "h3",
            "workflowId": ep.get("workflowId") or WORKFLOW_ID,
            "instanceType": ep.get("instanceType") or DEFAULT_INSTANCE,
            "aspectRatio": ep.get("aspectRatio") or DEFAULT_ASPECT,
            "durationSec": float(it["durationSec"]),
            "prompt": it["prompt"],
            "nodes": it["nodes"],
            "outDir": str(base / "videos"),
        }
        if not args.dry_run:
            save_json(Path(args.taskspec), spec)
            print(f"\n✅ taskspec → {args.taskspec}")

    if not args.dry_run:
        out = Path(args.out) if args.out else base / "prompts.json"
        save_json(out, {"episode": ep.get("episode"), "audioMode": mode,
                        "generatedAt": ep.get("createdAt"), "shots": [
                            {"id": it["id"], "label": it["label"],
                             "durationSec": it["durationSec"], "syllables": it["syllables"],
                             "source": it.get("source"),
                             "prompt": it["prompt"], "nodes": it["nodes"]} for it in items]})
        print(f"\n✅ prompts.json → {out}")

    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
