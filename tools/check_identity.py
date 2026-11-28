#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_identity.py — 主播外观一致性校验（防「漏译导致发型/服装漂移」）

背景（真实事故 2026-09-05 精装好房）：
    storyboard 的 hostDesc 写的是「深蓝色马甲西装套裙、黑白条纹衬衫、**低马尾**、黑色高跟鞋」，
    但翻译成英文 prompt 时，发型被我写成了泛化的
        "Her hair is shoulder-length, straight and dark"
    ——「低马尾(low ponytail)」直接丢失。这句话与参考图（低马尾）**互相冲突**，
    模型在 10s 双镜任务里失去锚定，结果镜 3/镜 4 发型变了。

    根因不是模型漂移，是 **prompt 漏译 + 描述与图冲突**。

本脚本做的事：
    1. 从 hostDesc（中文）抽出所有外观特征词（发型/发长/发色/上装/下装/鞋/配饰/年龄气质）
    2. 检查每个特征在英文 prompt 里是否有对应英文词
    3. 检查 prompt 里是否出现「与参考图冲突」的危险泛化描述
       （例：图是低马尾，prompt 却写 shoulder-length hair / hair flowing down）
    4. 检查身份锁行、NEGATIVE 里的发型锁是否齐全

用法:
    python check_identity.py taskspec.json [--host-desc "中文描述"] [-s storyboard.json]

退出码:
    0 = PASS（可提交）   1 = FAIL（必须修 prompt 再提交）
"""
import argparse
import json
import re
import sys
from pathlib import Path

# ---------------------------------------------------------------- 特征词典
# 中文特征词 → 英文 prompt 中必须出现的任一同义词（小写匹配）
FEATURE_DICT = {
    "发型": {
        "马尾":   ["ponytail", "pony tail", "tied back", "pulled back"],
        "低马尾": ["low ponytail", "ponytail at the nape", "ponytail low"],
        "高马尾": ["high ponytail", "ponytail high"],
        "丸子头": ["bun", "top knot"],
        "盘发":   ["updo", "hair up", "chignon"],
        "短发":   ["short hair", "bob", "cropped hair"],
        "波波头": ["bob", "bob cut"],
        "齐肩":   ["shoulder-length", "shoulder length"],
        "长发":   ["long hair"],
        "直发":   ["straight hair", "straight"],
        "卷发":   ["curly", "wavy", "waves"],
        "披肩":   ["hair down", "loose hair", "flowing"],
        "刘海":   ["bangs", "fringe"],
        "中分":   ["centre part", "center part", "middle part"],
        "侧分":   ["side part"],
    },
    "发色": {
        "黑发": ["dark hair", "black hair"],
        "棕发": ["brown hair", "chestnut"],
        "染发": ["dyed hair", "highlighted"],
    },
    "上装": {
        "西装":   ["suit", "tailored", "blazer"],
        "马甲":   ["vest", "waistcoat"],
        "衬衫":   ["shirt", "blouse"],
        "条纹":   ["striped", "stripes"],
        "旗袍":   ["qipao", "cheongsam"],
        "连衣裙": ["dress"],
        "T恤":    ["t-shirt", "tee"],
        "针织":   ["knit", "knitwear", "cardigan"],
        "外套":   ["jacket", "coat", "blazer"],
    },
    "下装": {
        "套裙": ["skirt", "suit skirt"],
        "裙子": ["skirt"],
        "西裤": ["trousers", "suit pants", "pants"],
        "阔腿裤": ["wide-leg", "wide leg"],
        "牛仔裤": ["jeans"],
    },
    "鞋": {
        "高跟鞋": ["high heels", "heels", "stiletto", "high-heeled"],
        "平底鞋": ["flats"],
        "运动鞋": ["sneakers"],
        "靴子":   ["boots"],
    },
    "配饰": {
        "眼镜": ["glasses", "spectacles"],
        "耳环": ["earrings"],
        "项链": ["necklace"],
        "手表": ["watch"],
        "胸牌": ["badge", "name tag"],
        "帽子": ["hat", "cap"],
    },
    "气质": {
        "专业":   ["professional"],
        "亲和":   ["approachable", "warm", "friendly"],
        "干练":   ["crisp", "decisive", "sharp"],
        "优雅":   ["elegant", "graceful"],
        "活力":   ["energetic", "vibrant"],
    },
}

# 颜色词单独抽（中→英）
COLOR_DICT = {
    "深蓝": ["navy", "navy-blue", "dark blue"],
    "藏青": ["navy", "navy-blue"],
    "白色": ["white"],
    "黑色": ["black"],
    "灰色": ["grey", "gray"],
    "米色": ["cream", "beige"],
    "紫色": ["purple"],
    "红色": ["red"],
    "卡其": ["khaki"],
    "牛仔蓝": ["denim"],
}

# 危险泛化：图里是 X，prompt 却写 Y → 直接冲突，会让模型放弃参考图
CONFLICT_RULES = [
    # (中文特征出现时, 英文里禁止出现的正则, 说明)
    ("马尾", r"\bhair\s+(?:is\s+)?(?:flowing|loose|down)\b|loose hair|hair\s+down\s+(?:past|over)",
     "参考图是马尾（头发扎起），prompt 却写头发披散，二者直接冲突"),
    ("短发", r"long\s+hair|hair\s+(?:falling|flowing)\s+(?:past|over|down)\s+(?:her\s+)?(?:shoulders|back)",
     "参考图是短发，prompt 却写长发及肩"),
    ("盘发", r"hair\s+(?:flowing|down)|loose hair",
     "参考图是盘发，prompt 却写散发"),
    ("直发", r"\b(curly|wavy|waves)\b", "参考图是直发，prompt 却写卷发"),
]


# ---------------------------------------------------------------- 工具
def extract_features(host_desc: str):
    """从中文 hostDesc 抽出所有外观特征（返回 [(类别, 中文词, [英文候选])]）"""
    found = []
    if not host_desc:
        return found
    for cat, table in FEATURE_DICT.items():
        for cn, ens in table.items():
            if cn in host_desc:
                found.append((cat, cn, ens))
    # 长词优先去重：命中「低马尾」就丢掉「马尾」
    by_cat = {}
    for cat, cn, ens in found:
        by_cat.setdefault(cat, []).append((cn, ens))
    dedup = []
    for cat, items in by_cat.items():
        # 若某词是另一词的子串且长度更短 → 丢弃
        keep = []
        for cn, ens in items:
            if any(cn != o and cn in o for o, _ in items):
                continue
            keep.append((cat, cn, ens))
        dedup.extend(keep)
    return dedup


def extract_colors(host_desc: str):
    return [(cn, ens) for cn, ens in COLOR_DICT.items() if cn in host_desc]


def find_prompt(spec: dict) -> str:
    """取 taskspec 的英文 prompt

    兼容三种写法（2026-09-06 修：v1.1 实锤 prompt 在 node 65 的 fieldName="value"，
    旧写法只认 fieldName="prompt" / 顶层 prompt，会把 node 65 写法误判 FAIL）：
      1. 顶层 spec["prompt"]
      2. nodes[] 里 fieldName == "prompt"（旧写法）
      3. nodes[] 里 nodeId == 65 且 fieldName == "value"（v1.1 实锤写法）
    """
    if spec.get("prompt"):
        return spec["prompt"]
    for n in spec.get("nodes", []):
        if str(n.get("fieldName", "")).lower() == "prompt":
            return n.get("fieldValue", "")
    for n in spec.get("nodes", []):
        if str(n.get("nodeId")) == "65" and str(n.get("fieldName", "")).lower() == "value":
            return n.get("fieldValue", "")
    return ""


# ---------------------------------------------------------------- 主校验
def check(spec: dict, host_desc: str) -> list:
    """返回问题列表 [(级别, 说明)]，级别 FAIL / WARN"""
    issues = []
    prompt = find_prompt(spec)
    low = prompt.lower()

    if not prompt:
        return [("FAIL", "taskspec 里没有 prompt")]

    # 1) 特征漏译
    feats = extract_features(host_desc)
    if not feats and host_desc:
        issues.append(("WARN", f'hostDesc「{host_desc}」没解析出任何已知特征词，'
                               f'请人工核对 prompt 是否写全'))
    for cat, cn, ens in feats:
        if not any(e in low for e in ens):
            issues.append(("FAIL", f'【{cat}】hostDesc 写了「{cn}」，但英文 prompt 里'
                                   f'找不到对应词（应在 {ens} 中出现至少一个）'))

    # 2) 颜色漏译
    for cn, ens in extract_colors(host_desc):
        if not any(e in low for e in ens):
            issues.append(("FAIL", f'【颜色】hostDesc 写了「{cn}」，prompt 里找不到 {ens}'))

    # 3) 冲突泛化描述
    #    ⚠️ 只扫「NEGATIVE PROMPT 之前」的正向描述段。
    #    NEGATIVE 里必然会出现 "NO loose hair / NO hair down" 这类否定式写法，
    #    把整段 prompt 拿去匹配会误报（2026-09-05 修：新 prompt 因此被误判 FAIL）。
    pos_end = prompt.lower().find("negative prompt")
    pos_part = prompt[:pos_end] if pos_end >= 0 else prompt
    m = re.search(r"^(subject_definitions:)", pos_part, re.M | re.I)
    subj_part = pos_part[m.start():] if m else pos_part
    for cn, pat, why in CONFLICT_RULES:
        if cn in host_desc and re.search(pat, subj_part, re.I):
            issues.append(("FAIL", f'【冲突】hostDesc 含「{cn}」，但正向描述（subject_definitions）里'
                                   f'出现冲突写法：{why}'))

    # 4) 身份锚定必备行（2026-09-13 对齐官方机制）
    #    ⚠️ 旧版要求 `identity reference` + `must remain EXACTLY the same`，
    #    这两句都是**自造**的（官方 base-en/ref-en 里 CONSTRAINT / must remain / HAIRSTYLE 均为 0 次）。
    #    官方靠 retention_analysis 的 `fully_preserved` 锁身份，故改为认官方写法，
    #    否则本工具会逼着后续项目继续注入自造约束块（实测会污染视频）。
    must_have = [
        (r"identity\s+frame|identity\s+reference|appearance\s+anchor|from\s+<Picture\s*1>",
         "身份锚定行（说明主播外观来自哪张参考图）"),
        (r"fully_preserved",
         "跨帧身份一致性锚定（官方机制 = retention_analysis 里 `<Subject N>: fully_preserved`）"),
        (r"\bhair(?:style)?\b|\bhair\s+is\s+(?:a\s+)?(?:deep|dark|light|brown|black|blonde|shoulder-length|short|long|straight|curly|wavy|low|high|neat|loose|flowing|tied|bob|ponytail|bun|updo)", "prompt 里必须显式描述发型（hairstyle 词或 hair is <特征> 都可）"),
    ]
    for pat, why in must_have:
        if not re.search(pat, low, re.I):
            issues.append(("FAIL", f"缺少{why}（正则 {pat}）"))

    # 4b) 自造 imperative 约束块告警（非官方六段式内容）
    invented = re.findall(r"CRITICAL\s+[A-Z][A-Z \-]*CONSTRAINT|HAIRSTYLE\s+LOCK", prompt, re.I)
    if invented:
        issues.append(("WARN", f"含自造约束块 {sorted(set(x.strip() for x in invented))} —— "
                               f"user 2026-09-13 明令：prompt 内容只允许「官方文档有依据」或「用户明确要求」"
                               f"（HAIRSTYLE / VERBATIM 已按此全删），请确认是否保留"))

    # 5) 锁的发型/脸/服装（V28 已删 NEGATIVE 段——正向陈述句 OK，NEGATIVE 不再强制）
    neg_start = prompt.lower().find("negative prompt")
    neg = prompt[neg_start:] if neg_start >= 0 else ""
    neg_low = neg.lower()
    if neg_start >= 0:
        for pat, why in [
            (r"no\s+hairstyle\s+change", "NEGATIVE 缺 'NO hairstyle change'"),
            (r"no\s+face\s+change", "NEGATIVE 缺 'NO face change'"),
            (r"no\s+clothing\s+change", "NEGATIVE 缺 'NO clothing change'"),
        ]:
            if not re.search(pat, neg_low):
                issues.append(("WARN", why))
    else:
        # 无 NEGATIVE 段（官方范式）→ 身份一致性由 retention_analysis 的 fully_preserved 承担，
        # 已在上方 #4 校验。**不再要求**自造的正向锚定句
        # （如 "Visual identity must stay strictly consistent"，官方 refs 无此写法，2026-09-13 移除）
        pass

    # 6) 槽位重复检查：host 填充槽是预期行为，非 host 的重复才是问题
    #    2026-09-09 用户定规则：场景图不足时用形象照填满剩余槽，节点不禁用。
    img_nodes = [n for n in spec.get("nodes", [])
                 if str(n.get("fieldName", "")).lower() == "image"]
    host_val = next((n.get("fieldValue", "") for n in img_nodes
                     if str(n.get("nodeId")) == "14"),
                    img_nodes[0].get("fieldValue", "") if img_nodes else "")
    others = [n for n in img_nodes if str(n.get("nodeId")) != "14"]
    fill = [n for n in others if n.get("fieldValue", "") == host_val and host_val]
    dup_other = [n.get("fieldValue", "") for n in others
                 if n.get("fieldValue", "") != host_val]
    if fill:
        issues.append(("INFO", f"node {', '.join(str(n.get('nodeId')) for n in fill)} "
                               f"用主播形象照填充（场景图不足时的预期行为，同图去重只传 1 次）；"
                               f"确认 prompt 里已为这些槽写了 <Subject N>/<Picture N> 身份锚描述"))
    if len(set(dup_other)) < len(dup_other):
        issues.append(("WARN", "场景槽位之间出现重复图（非 host 填充），确认是否传错图"))

    return issues


def main():
    ap = argparse.ArgumentParser(description="主播外观一致性校验（防漏译导致发型/服装漂移）")
    ap.add_argument("taskspec", help="taskspec.json 路径")
    ap.add_argument("--host-desc", default=None, help="中文 hostDesc（不给则从 -s storyboard 读）")
    ap.add_argument("-s", "--storyboard", default=None, help="storyboard.json 路径")
    args = ap.parse_args()

    spec = json.loads(Path(args.taskspec).read_text(encoding="utf-8"))
    host = args.host_desc
    if not host and args.storyboard:
        host = json.loads(Path(args.storyboard).read_text(encoding="utf-8")).get("hostDesc", "")
    if not host:
        host = spec.get("hostDesc", "")
    if not host:
        print("[FAIL] 拿不到 hostDesc，用 --host-desc 或 -s storyboard.json 提供")
        return 1

    print(f"[check] taskspec : {args.taskspec}")
    print(f"[check] hostDesc : {host}")

    feats = extract_features(host)
    if feats:
        print("[check] 解析到的外观特征：")
        for cat, cn, ens in feats:
            print(f"         · [{cat}] {cn}  →  英文需含 {ens[0]}")

    issues = check(spec, host)

    if not issues:
        print("\n[PASS] ✅ 身份一致性校验通过，可以提交")
        return 0

    print("\n发现的问题：")
    for lvl, msg in issues:
        print(f"  [{lvl}] {msg}")
    n_fail = sum(1 for l, _ in issues if l == "FAIL")
    if n_fail:
        print(f"\n[FAIL] ❌ {n_fail} 项必须修 —— 改完 prompt 再跑一次，别直接提交")
        return 1
    n_warn = sum(1 for l, _ in issues if l == "WARN")
    print(f"\n[PASS] ✅ 无致命项（{n_warn} 条 WARN，可自行判断是否修）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
