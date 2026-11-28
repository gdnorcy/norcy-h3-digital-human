#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_prompt_consistency.py —— 跨段「镜头/构图」一致性回归（v1.34）

**零成本：纯本地字符串运算，不联网、不提交任务、不写客户真实数据。**

为什么要有这套：
口播版是「一段一条 H3 任务」再拼接。镜头/构图的措辞必须**全期逐字同一口径**，
否则模型会把每段不同的写法当成不同目标 → 拼接处缓慢推近 / 景别跳变。
v1.33 把模板压成固定句了，但**实际提交的是 agent 手写的 promptEn**：
2026-10-23 全量实测 36 个多段期，39% 段间不一致、22% 还在写具体景别词（近景/中景/半身/正面平视）。

覆盖：
  ① 判定：缺 4 类约束里的任意一类 → FAIL
  ② 判定：出现具体景别/机位词（中文 + 英文、大小写混合）→ FAIL
  ③ 修复：以段 1 为基准补齐缺失类；段 1 也没有时回落中/英标准句
  ④ 修复：删词不删句 —— 「画面从 <Picture 1> 的构图状态开始并保持：固定中近景」必须保住锚句
  ⑤ 修复：`<d>` 台词逐字不变（一个字符都不许动）
  ⑥ 修复：幂等（连跑两次结果相同）
  ⑦ 修复：shots 与 cuts.plan.segments 两桶都写回
  ⑧ write_prompts 接入：写入飘移稿后自动一致，退出码 0

用法：python tests/test_prompt_consistency.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

import prompt_consistency as PC          # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"　{detail}" if detail else ""))


CN_BASE = (
    "subject_definitions:\n<Subject 1> 是<Picture 1>中的主播：四十多岁男性，白色短袖Polo衫。\n\n"
    "summary:\n目标视频采用固定镜头真人口播风格，机位和景别保持与<Picture 1>一致，构图稳定。"
    "画面构图与<Picture 1>相比从头到尾保持一致。摄影机全程保持固定镜头。"
    "全片画面色彩保持一致，构图从头到尾保持不变，摄影机到 S1 的距离在全片保持恒定。\n\n"
    "retention_analysis:\n<Subject 1>: fully_preserved - 保留服装、发型。\n\n"
    "detailed_description:\n[Shot 1] 画面从 <Picture 1> 的构图状态开始并保持：景别不变，<Subject 1> 位于画面中央。"
    "她说出本镜台词：<d>[Chinese] 跑步是对身体的承诺。</d>\n\n"
    "overall_soundscape:\n室内安静。\n\nnon_diegetic_music:\nN/A"
)

CN_DRIFT = CN_BASE.replace(
    "画面构图与<Picture 1>相比从头到尾保持一致。摄影机全程保持固定镜头。全片画面色彩保持一致，构图从头到尾保持不变，摄影机到 S1 的距离在全片保持恒定。",
    "画面从上一镜自然衔接。"
).replace(
    "[Shot 1] 画面从 <Picture 1> 的构图状态开始并保持：景别不变",
    "[Shot 1] 画面从 <Picture 1> 的构图状态开始并保持：固定中近景，正面平视机位"
).replace("跑步是对身体的承诺", "喝酒是对灵魂的诚实")

EN_BASE = (
    "subject_definitions:\n<Subject 1> is the host from <Picture 1>.\n\n"
    "summary:\nThe camera stays locked off on a fixed tripod and holds a Static Shot. "
    "The framing and shot size stay identical to <Picture 1>. "
    "Color, framing and the camera-to-subject distance stay identical from first frame to last.\n\n"
    "retention_analysis:\n<Subject 1>: fully_preserved\n\n"
    "detailed_description:\n[Shot 1] The shot opens on the framing established by <Picture 1>. "
    "He says: <d>[English] Running is a promise to the body.</d>\n\n"
    "overall_soundscape:\nQuiet room.\n\nnon_diegetic_music:\nN/A"
)
EN_DRIFT = EN_BASE.replace("a Static Shot", "a Static Medium Shot").replace(
    "The framing and shot size stay identical to <Picture 1>. ", "")


def make_ep(prompts, two_buckets=True):
    shots = [{"id": f"s{i}", "promptEn": p} for i, p in enumerate(prompts, 1)]
    segs = [{"id": f"s{i}", "promptEn": p} for i, p in enumerate(prompts, 1)] if two_buckets else []
    ep = {"shots": shots}
    if two_buckets:
        ep["cuts"] = {"plan": {"segments": segs}}
    return ep


print("\n【① 判定：缺约束类要 FAIL】")
items = [("s1", CN_BASE), ("s2", CN_DRIFT)]
rep = PC.analyze(items)
ok("段2 缺约束类被识别", not rep["ok"] and "s2" in rep["missing_classes"],
   str(rep["missing_classes"].get("s2")))

print("\n【② 判定：具体景别/机位词要 FAIL（含英文大小写）】")
rep_cn = PC.analyze([("s1", CN_DRIFT)])
ok("中文「固定中近景/正面平视」被识别",
   bool(rep_cn["bad_hits"]) and any("近景" in w for w in rep_cn["bad_hits"]["s1"]),
   str(rep_cn["bad_hits"]))
rep_en = PC.analyze([("s1", EN_DRIFT), ("s2", EN_DRIFT)])
ok("英文 Static Medium Shot（大写 M）被识别",
   bool(rep_en["bad_hits"]) and any("medium shot" in w.lower() for w in rep_en["bad_hits"]["s1"]),
   str(list(rep_en["bad_hits"].values())[0]))

print("\n【③ 修复：以段1 为基准补齐，修完必须一致】")
ep = make_ep([CN_BASE, CN_DRIFT])
rep2, changed = PC.fix(ep)
ok("有改动", changed)
ok("修完 ok=True", rep2["ok"], str(rep2.get("missing_classes")))
s2 = ep["shots"][1]["promptEn"]
for kw in ("<Picture 1>一致", "摄影机全程保持固定镜头", "构图从头到尾保持不变"):
    ok(f"段2 已补齐「{kw}」", kw in s2)

print("\n【④ 修复：删词不删句（锚句必须保住）】")
# 🔴 v1.35：旧锚句会被**有意替换**成双端锁定锚（画面构图以 <Picture 1> 为准 + 首尾帧），
#    所以判据改成"锚还在不在"，而不是"旧措辞还在不在"—— 防的是**整句被删空**。
ok("锚句仍在（旧锚或 v1.35 双端锁定锚）",
   ("的构图状态开始并保持" in s2) or ("为首帧与尾帧" in s2 and "画面构图以 <Picture 1> 为准" in s2))
ok("「固定中近景」已消失", "中近景" not in s2)
ok("「正面平视机位」已消失", "正面平视" not in s2)

print("\n【⑤ 台词逐字不变】")
import re
ok("段2 <d> 台词未被动过",
   re.findall(r"<d>(.*?)</d>", CN_DRIFT, re.S) == re.findall(r"<d>(.*?)</d>", s2, re.S))

print("\n【⑥ 幂等：连跑两次结果相同】")
ep_idem = make_ep([CN_BASE, CN_DRIFT])
PC.fix(ep_idem)
once = [s["promptEn"] for s in ep_idem["shots"]]
PC.fix(ep_idem)
twice = [s["promptEn"] for s in ep_idem["shots"]]
ok("第二次 fix 不再改动", once == twice)

print("\n【⑦ 两桶都写回】")
seg_prompts = [s["promptEn"] for s in ep_idem["cuts"]["plan"]["segments"]]
ok("cuts.plan.segments 与 shots 一致", seg_prompts == twice)

print("\n【⑧ 英文稿：补齐用英文标准句，不混中文】")
ep_en = make_ep([EN_BASE, EN_DRIFT], two_buckets=False)
rep_en2, _ = PC.fix(ep_en)
p_en2 = ep_en["shots"][1]["promptEn"]
ok("修完 ok=True", rep_en2["ok"], str(rep_en2.get("missing_classes")))
ok("补齐句是英文（无汉字）", not re.search(r"[\u4e00-\u9fa5]", p_en2))
ok("Medium Shot 已消失", "medium shot" not in p_en2.lower())

print("\n【⑨ write_prompts 接入：写飘移稿 → 自动一致】")
tmp = Path(tempfile.mkdtemp(prefix="pc_test_"))
try:
    ep_path = tmp / "episode.json"
    ep0 = make_ep([CN_BASE, CN_DRIFT])
    ep_path.write_text(json.dumps(ep0, ensure_ascii=False, indent=1), encoding="utf-8")
    pj = {"s1": CN_BASE, "s2": CN_DRIFT}
    pj_path = tmp / "prompts.json"
    pj_path.write_text(json.dumps(pj, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([sys.executable, str(TOOLS / "write_prompts.py"),
                        "--episode", str(ep_path), "--prompts", str(pj_path)],
                       capture_output=True, text=True)
    ok("write_prompts 退出码 0", r.returncode == 0, (r.stderr or "")[-120:])
    ok("输出里报了一致性通过", "提示词一致性" in r.stdout and "✅ 通过" in r.stdout)
    ep1 = json.loads(ep_path.read_text(encoding="utf-8"))
    ok("写回后整期一致", PC.analyze([(s["id"], s["promptEn"]) for s in ep1["shots"]])["ok"])
    ok("写回后台词仍在", "喝酒是对灵魂的诚实" in ep1["shots"][1]["promptEn"])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n【⑩ v1.35 判据 3：用了参考图却缺「首帧=尾帧」要 FAIL】")
rep_lock = PC.analyze([("s1", CN_BASE)])
ok("缺双端锁定被识别", (not rep_lock["ok"]) and "s1" in rep_lock.get("no_dual_lock", {}),
   str(rep_lock.get("no_dual_lock")))
ok("报告里有 no_dual_lock 字段", "no_dual_lock" in rep_lock)
ok("已锁定的稿不报（模板口径）",
   PC.has_dual_lock("<Picture 1> 是 [Shot 1] 的首帧，同时也是 [Shot 1] 的尾帧"))

print("\n【⑪ v1.35 修复：自动补齐四处 + 幂等 + 台词逐字不变】")
# ⚠️ CN_BASE 的 summary 没写任务类型标记（合成稿），而①只做「替换」不做「凭空插入」——
#    真实手写稿基本都带 `[reference generation + audio reuse]`，所以用带标记的版本测四项。
CN_BASE_T = CN_BASE.replace("summary:\n", "summary:\n[reference generation + audio reuse] ")
locked, acts = PC.apply_dual_lock(CN_BASE_T)
ok("四项都补齐", len(acts) == 4, str(acts))
ok("任务类型切到 keyframe completion", "[keyframe completion + audio reuse]" in locked)
ok("不带标记的稿只补三项、不硬插任务类型",
   len(PC.apply_dual_lock(CN_BASE)[1]) == 3)
ok("subject_definitions 顶部有图角色声明",
   locked.split("summary:")[0].count("<Picture 1> 是 [Shot 1] 的首帧") == 1)
ok("retention 里有 Picture 首尾帧条目",
   "<Picture 1> ([Shot 1] 首帧与尾帧): fully_preserved" in locked)
ok("首句换成双端锁定锚", "以 <Picture 1> 为首帧与尾帧" in locked)
ok("台词逐字不变",
   "<d>[Chinese] 跑步是对身体的承诺。</d>" in locked)
again, acts2 = PC.apply_dual_lock(locked)
ok("幂等（二次无动作、文本不变）", again == locked and not acts2, str(acts2))
ok("补完 analyze 通过", PC.analyze([("s1", locked)])["ok"],
   str(PC.analyze([("s1", locked)]).get("missing_classes")))

print("\n【⑫ v1.35 不误伤：模板直出的稿应当空转】")
sys.path.insert(0, str(TOOLS))
import build_prompt as BP                                    # noqa: E402
_ep = {"hostDescCn": "四十岁男性，白色短袖Polo衫", "envDescCn": "素色墙面，左侧一盆绿植",
       "posture": "stand", "aspectRatio": "9:16 (Portrait Widescreen)",
       "images": {"host": "x.jpg"}, "audioMode": "full_track",
       "shots": [{"id": "s1", "line": "跑步是对身体的承诺。", "durationSec": 5.0}]}
_tpl = BP.build_prompt_cn_lean(_ep, _ep["shots"][0], "reference", 1)
ok("模板稿已自带双端锁定", PC.has_dual_lock(_tpl) and "[keyframe completion + audio reuse]" in _tpl)
_same, _acts = PC.apply_dual_lock(_tpl)
ok("模板稿零改动（幂等空转）", _same == _tpl and not _acts, str(_acts))
_ep_off = dict(_ep, dualLock=False)
_tpl_off = BP.build_prompt_cn_lean(_ep_off, _ep_off["shots"][0], "reference", 1)
ok("dualLock=false 能回退老写法",
   (not PC.has_dual_lock(_tpl_off))
   and "[reference generation + audio reuse]" in _tpl_off
   and "画面从 <Picture 1> 的构图状态开始并保持" in _tpl_off)

print("\n" + "=" * 62)
print(f"通过 {len(PASS)} / {len(PASS) + len(FAIL)}")
if FAIL:
    print("未通过：")
    for f in FAIL:
        print("  ❌ " + f)
sys.exit(1 if FAIL else 0)
