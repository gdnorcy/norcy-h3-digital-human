#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""prompt_consistency.py —— 跨段「镜头 / 构图」一致性检查与修复（v1.34）

【为什么需要它】
口播版是多段拼接：一段一条 H3 任务。**镜头/构图的口径必须全期逐字一致**，否则模型会
把每段不同的措辞当成不同的目标，在拼接处出现「缓慢推近 / 景别跳变」。v1.33 已经把
模板（build_prompt 的 lean 路径）压成固定句，但**实际提交用的是 agent 手写的 promptEn**，
手写稿没人管：2026-10-23 全量检查 36 个多段期，**39% 存在段间镜头句不一致、22% 还在写
具体景别词**（近景/中景/半身/正面平视…）。

【两条规则（与 v1.33 口径一致）】
1. 🔴 **不写具体景别 / 机位**：只指向 `<Picture 1>`。命中黑名单的分句直接删掉
   （分句级删除，不整句删，避免把人物站位/服装一起丢掉）。
2. **段间逐字一致**：以**段 1**的「镜头约束句」为**期级基准**，其余段缺哪句补哪句
   （追加到 `detailed_description` 末尾，不新增段名）。
   段 1 自己也没有基准句时，回落到 `build_prompt` 的中/英文标准句。

【为什么以「段 1」为基准，而不是硬塞模板句】
手写稿有的走中文、有的走英文（C1/B5 那批是英文），硬塞中文模板句会造成"中英混排"，
反而比原来更差。以段 1 为准 = 尊重已经跑通过的措辞，只把**不一致**的部分抹平。

【写法】
    python tools/prompt_consistency.py --episode <期>/episode.json            # 只检查
    python tools/prompt_consistency.py --episode <期>/episode.json --fix      # 检查并修
    python tools/prompt_consistency.py --episode <期>/episode.json --json     # 机器可读

【退出码】
0 一致（或修完已一致） / 2 不一致（未 --fix） / 1 参数/文件错
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

SECTIONS = ("subject_definitions", "summary", "retention_analysis",
            "detailed_description", "overall_soundscape", "non_diegetic_music")

# 具体景别 / 机位词 —— v1.33 明令不写（写具体 = 模型会朝它漂）
BAD_CAM = [
    "近景", "中景", "远景", "特写", "大特写", "半身", "七分身", "全景", "胸像", "全身镜头",
    "正面平视", "平视", "俯视", "仰视", "略俯", "略仰", "机位压低", "机位抬高",
    "收紧景别", "放宽景别", "景别既不收紧", "镜头推近", "镜头拉远",
    "medium shot", "close-up", "close up", "wide shot", "full shot", "half body",
    "full body", "cowboy shot", "eye level", "eye-level", "high angle", "low angle",
    "push in", "pull back", "zoom in", "zoom out",
]

# 判定"这句是镜头/构图约束"—— 必须命中强约束词
CAM_RE = re.compile(
    r"(机位|景别|构图|取景|固定镜头|静止镜头|摄影机|距离保持|距离在全片|"
    r"画面(大小|位置|比例|边缘|留白)|"
    r"locked off|static shot|framing|composition|shot size|camera (position|distance|angle)|"
    r"same framing|frame to last|first frame)", re.I)

# 🔴 即便命中 CAM_RE 也不能当基准：身份/服装/场景/表演类句子。
#   口播版 2026-10-23 实测：罗曼斯期的基准句里混进了「<Subject 1> 是<Picture 1>中的主播：…服装…」
#   和「唯一的动作来自面部：…」，若照原样补到其他段 = 身份描述重复、与各段自己的 subject 定义打架。
PERF_RE = re.compile(
    r"(<Subject\s*\d>\s*是|身穿|穿着|T恤|衬衫|西装|外套|裙|裤|鞋|"
    r"发型|短发|长发|卷发|刘海|胡须|首饰|手串|佛珠|眼镜|工牌|徽标|"
    r"项链|手链|手镯|戒指|耳环|手表|吊坠|bra celet|bracelet|necklace|ring|earring|watch|chain|wrist|"
    r"表情|眼神|眼睛|微笑|点头|眉|脸|嘴角|语气|说话|<d>|眨眼|呼吸|抬手|手势|"
    r"双手|头部|面部|肩|躯干|重心|动作|坐姿|站姿|"
    r"画面(左|右)侧|墙上|架上|桌面|背景是|陈设|"
    r"performance|expression|smile|nod|eyebrow|eyes|lip|voice|delivery|gesture|"
    r"speaks|narrat|wearing|shirt|jacket|dress|hair|glasses|beard)", re.I)

# 中文标准句（回落用；与 build_prompt.CN_LEAN_* 同源，这里不 import 以免循环依赖）
CN_STD = (
    "机位和景别保持与<Picture 1>一致",
    "景别不变",
    "摄影机全程保持固定镜头",
    "全片画面色彩保持一致，构图从头到尾保持不变，摄影机到 S1 的距离在全片保持恒定",
)
EN_STD = (
    "The framing and shot size stay identical to <Picture 1>",
    "no change in shot size",
    "The camera stays locked off on a fixed tripod and holds a Static Shot",
    "Color, framing and the camera-to-subject distance stay identical from first frame to last",
)

# 🔴 每段必须覆盖的 4 类镜头/构图约束（缺任一类 = 该段口径不全，模型会自己补一套）
KEEP = r"(保持|不变|一致|相同|恒定|保留|固定|retain|held|preserved|kept|maintained|consistent|identical|same|unchanged|constant|static|stay)"
KEY_CLASSES = [
    # K1 必须是「指向参考图」：只有"构图保持不变"不算（那是 K2）
    ("机位·景别指向参考图", re.compile(
        r"(机位|景别|取景|构图)[^。；\n]{0,30}<Picture 1>|"
        r"(机位|景别|取景|构图)[^。；\n]{0,20}(与|和)?[^。；\n]{0,4}(参考图|原图)[^。；\n]{0,6}(一致|相同)|"
        r"(framing|camera|lens|composition)[^.;\n]{0,90}<Picture 1>", re.I)),
    ("构图/景别不变", re.compile(
        r"(构图|景别)[^。；\n]{0,26}" + KEEP + r"|"
        r"(framing|shot size|composition)[^.;\n]{0,90}" + KEEP, re.I)),
    # ⚠️ 不能把「固定镜头真人口播风格」当成镜头约束（那只是风格词）——
    #   2026-10-23 单测实锤：`固定镜头(?!真人)` 才不会把风格句误判成"已有固定镜头声明"。
    ("固定镜头", re.compile(
        r"固定镜头(?!真人)|静止镜头|固定机位|"
        r"(摄影机|机位)[^。；\n]{0,12}(固定|静止|锁死)|"
        r"locked off|static shot", re.I)),
    ("距离·色彩恒定", re.compile(
        r"(距离|色彩)[^。；\n]{0,26}" + KEEP + r"|"
        r"(distance|color|colour)[^.;\n]{0,90}" + KEEP, re.I)),
]

_SENT_SPLIT = re.compile(r"(?<=[。；;!?！？\n])")
_CLAUSE_SPLIT = re.compile(r"(?<=[，,])")


def bad_hits(text):
    """返回文本里出现过的具体景别/机位词（**大小写不敏感** —— 英文手写稿常写
    `Medium Shot` / `Medium shot`，用 `w in text` 会漏判，2026-10-23 实测漏了 4 期）"""
    low = (text or "").lower()
    return [w for w in BAD_CAM if w.lower() in low]


def has_cn(t):
    return bool(re.search(r"[\u4e00-\u9fa5]", t or ""))


def stds_for(text):
    return CN_STD if has_cn(text) else EN_STD


def _norm(s):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s


FRAME_RE = re.compile(r"(reference generation|audio reuse|audio voice clone|"
                      r"参考生成|音频复用)", re.I)


def cam_sentences(text):
    """抽镜头/构图约束句（按 。；\n 切，排除表演句），保序去重"""
    out, seen = [], set()
    for sent in _SENT_SPLIT.split(text or ""):
        s = sent.strip()
        if not s or not CAM_RE.search(s) or PERF_RE.search(s):
            continue
        k = _norm(s)
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def strip_bad_clauses(text):
    """删除具体景别/机位词。**两级**处理，避免把锚句整句误删：
      ① 先做**词级剔除**（把「固定中近景」「正面平视机位」去掉）；
      ② 只有剔除后分句只剩残片（有效字符 < 4）才整分句丢弃。
    2026-10-23 实测教训：老写法按分句整删，把
      「[Shot 1] 画面从 <Picture 1> 的构图状态开始并保持：固定中近景，」
    整句删掉了 —— 那是关键锚点，删完整段就没有"从参考图构图开始"的约束了。"""
    removed, kept_sents = [], []
    for sent in _SENT_SPLIT.split(text or ""):
        if not sent:
            continue
        if not bad_hits(sent):
            kept_sents.append(sent)
            continue
        keep = []
        for clause in _CLAUSE_SPLIT.split(sent):
            if not clause:
                continue
            hits = bad_hits(clause)
            if not hits:
                keep.append(clause)
                continue
            trimmed = clause
            for w in sorted(hits, key=len, reverse=True):
                trimmed = re.sub(re.escape(w), "", trimmed, flags=re.I)
            trimmed = re.sub(r"\s{2,}", " ", trimmed)
            trimmed = re.sub(r"^[\s，,、]+", "", trimmed)
            trimmed = re.sub(r"[，,]\s*([。；;!?！？]|$)", r"\1", trimmed)
            trimmed = re.sub(r"[:：]\s*(?=[，,。；;]|$)", "", trimmed)
            core = re.sub(r"[\s，,。；;.、:：!?！？]", "", trimmed)
            if len(core) >= 4:
                keep.append(trimmed)               # 词被剃掉、句子还在 → 保留
                removed.append("[词] " + "、".join(hits))
            else:
                removed.append("[句] " + _norm(clause))
        if keep:
            kept_sents.append("".join(keep))
    out = "".join(kept_sents)
    out = re.sub(r"([，,])\s*([。；;])", r"\2", out)
    out = re.sub(r"。{2,}", "。", out)
    return out, removed


# ============================================================================
# 🔴 v1.35（2026-10-27）判据 3：首尾帧双端锁定
#
# 为什么：口播版走 `ref_images.ref_image_0`（参考图条件生成，**没有首帧通道**），
# 模型每段自由重画整幅 → 构图属于"它自己可发挥的部分"。把图**显式声明为首帧同时也是尾帧**
# （官方 ref-en §2.2 / §4 `keyframe completion`）后，模型被约束成两端都要回到这张图。
# 实测 n=12：声明后 6/6 判静止，未声明 1/5 判静止，Fisher 双尾 p=0.0152。
#
# 位置：模板（build_prompt）已默认产出；**本判据专门管 agent 手写的 promptEn**。
# ============================================================================

def has_dual_lock(text):
    """是否已声明「首帧 = 尾帧」（中英 + 第一帧/最后一帧 两种说法都认）"""
    t = text or ""
    low = t.lower()
    cn = ("首帧" in t and "尾帧" in t) or ("第一帧" in t and "最后一帧" in t)
    en = "first frame" in low and "last frame" in low
    return cn or en


def _insert_into_section(text, name, sentence, before_pat=None):
    """把一句插到指定段的开头（或段内某模式之前）；找不到段就返回原文本"""
    sp = _section_span(text, name)
    if not sp:
        return text
    a, b = sp
    body = text[a:b]
    if before_pat:
        m = re.search(before_pat, body)
        if m:
            return text[:a] + body[:m.start()] + sentence + "\n" + body[m.start():] + text[b:]
    # 插在「段名:」那一行之后
    m = re.match(rf"^{name}\s*[:：][ \t]*\n?", body, re.M)
    if m:
        return text[:a] + body[:m.end()] + sentence + "\n" + body[m.end():] + text[b:]
    return text


def apply_dual_lock(text):
    """补齐双端锁定（**幂等**）。返回 (新文本, 动作列表)。

    做四件事，全部有官方出处：
      ① summary 任务类型 `[reference generation + audio reuse]` → `[keyframe completion + audio reuse]`
      ② `[Shot 1]` 老首句（「画面从 <Picture 1> 的构图状态开始并保持：」）→ 双端锁定句
      ③ subject_definitions 顶部补 `<Picture 1>` 首帧+尾帧角色声明
      ④ retention_analysis 补 `<Picture 1> (... 首帧与尾帧): fully_preserved - ...`
    """
    import build_prompt as B          # 延迟 import：避免模块级循环依赖
    acts = []
    t = text or ""
    if not t.strip():
        return t, acts
    if "<Picture 1>" not in t and "<Picture1>" not in t.replace(" ", ""):
        return t, acts                # 没用参考图的稿子不适用

    cn = has_cn(t)
    low = t.lower()

    # ① 任务类型
    if B.TASK_SUMMARY_BASE in t:
        t = t.replace(B.TASK_SUMMARY_BASE, B.TASK_SUMMARY_DUAL, 1)
        acts.append("任务类型 → keyframe completion")

    # ② 首句
    if B.CN_SHOT_OLD_PREFIX in t:
        t = t.replace(B.CN_SHOT_OLD_PREFIX, B.CN_SHOT_DUAL_PREFIX, 1)
        acts.append("[Shot 1] 首句 → 以参考图为首尾帧")
    elif not cn:
        old_en = "The shot opens on the framing established by <Picture 1>"
        if old_en in t:
            # ⚠️ 必须保留 framing + <Picture 1> 这组搭配（K1 类的锚），
            #    2026-10-27 实测：第一版写成 pure keyframe 句 → K1 被掏空，修完仍报缺类
            t = t.replace(old_en,
                          "The shot uses <Picture 1> as its first frame and its last frame: the "
                          "framing opens on <Picture 1> itself and returns exactly to <Picture 1> "
                          "at the end, with no compositional change in between", 1)
            acts.append("[Shot 1] 首句 → first/last frame")

    # ③ 图角色声明 —— 🔴 判据要**只看 subject_definitions 段里有没有一条 `<Picture 1>` 开头的
    #    首/尾帧声明**。不能复用 has_dual_lock：② 改完首句后全文已含「首帧/尾帧」，
    #    会导致这一步被误跳过（2026-10-27 实测踩到，声明根本没插进去）。
    sp = _section_span(t, "subject_definitions")
    head = t[sp[0]:sp[1]] if sp else ""
    pic_decl = re.search(r"^<Picture 1>[^\n]{0,90}(首帧|第一帧|first frame)", head, re.M | re.I)
    if not pic_decl:
        t = _insert_into_section(t, "subject_definitions",
                                 B.CN_PIC_DUAL if cn else B.EN_PIC_DUAL)
        acts.append("补 <Picture 1> 首帧+尾帧声明")

    # ④ retention_analysis 的 Picture 条目
    if not re.search(r"<Picture 1>[^\n]{0,60}fully_preserved", t):
        t2 = _insert_into_section(t, "retention_analysis",
                                  B.CN_RETAIN_PIC if cn else B.EN_RETAIN_PIC,
                                  before_pat=r"[^\n]*<Audio 1>")
        if t2 != t:
            t = t2
            acts.append("补 <Picture 1> 保留条目")
    return t, acts


def _section_span(text, name):
    m = re.search(rf"^{name}\s*[:：]", text, re.M)
    if not m:
        return None
    nxt = None
    for other in SECTIONS:
        m2 = re.search(rf"^{other}\s*[:：]", text[m.end():], re.M)
        if m2:
            pos = m.end() + m2.start()
            nxt = pos if nxt is None else min(nxt, pos)
    return (m.start(), nxt if nxt is not None else len(text))


def append_to_section(text, sentences):
    """把句子追加到 detailed_description 末尾（没有就 summary，再没有就整体末尾）"""
    if not sentences:
        return text
    block = "".join(s if s.endswith(("。", ".", "；", ";")) else s + ("。" if has_cn(s) else ". ")
                    for s in sentences)
    for name in ("detailed_description", "summary"):
        sp = _section_span(text, name)
        if sp:
            a, b = sp
            body = text[a:b].rstrip()
            tail = "\n" if text[b:b + 1] != "\n" else ""
            return text[:a] + body + (" " if not has_cn(body[-1:]) else "") + block + tail + text[b:]
    return text.rstrip() + (" " if not has_cn(text[-1:]) else "") + block


def episodes_shots(ep):
    shots = ep.get("shots") or []
    segs = ((ep.get("cuts") or {}).get("plan") or {}).get("segments") or []
    return shots, segs


def collect(ep):
    """取「哪一边真的有 prompt」作为主桶，并**按索引**记录 id。

    🔴 2026-10-23 踩坑：原来写回时用 `x.get("id")` 去 match fixed 的 key，
    但有的期 shots 的 id 是 `s1/s2`、cuts.plan.segments 的 id 是 `1/2`，
    两边对不上 → 修完只写了 segments，shots 仍是旧文本，复检照样报错（4 期）。
    现在统一按**位置**对齐，两个桶一起更新。"""
    shots = ep.get("shots") or []
    segs = ((ep.get("cuts") or {}).get("plan") or {}).get("segments") or []

    def has_prompt(lst):
        return any((x.get("promptEn") or x.get("prompt") or "").strip() for x in lst)

    primary = shots if has_prompt(shots) else (segs if has_prompt(segs) else (shots or segs))
    items = [(str(x.get("id") or f"s{i + 1}"),
              (x.get("promptEn") or x.get("prompt") or "").strip())
             for i, x in enumerate(primary)]
    return items, (shots, segs, primary)


def coverage(text):
    """判定 4 类约束是否覆盖 —— **全文正则判定**（不按分句、不过表演过滤）。

    2026-10-23 两次踩坑后的结论：
      · 整句判定 → 英文手写稿把身份+构图塞一句，被 'hair' 误伤；
      · 分句判定 → 中文剔除景别词后逗号消失、分句合并，判定又飘。
    所以：**判定只看全文有没有这个语义**（宽松正则），
    「挑一句用于补齐」才走 cam_sentences（带表演过滤、带违规词排除）。"""
    t = text or ""
    out = {}
    for name, rx in KEY_CLASSES:
        m = rx.search(t)
        if not m:
            out[name] = None
            continue
        pick = None
        for sent in cam_sentences(t):
            if rx.search(sent) and not bad_hits(sent):
                pick = sent
                break
        out[name] = pick or "（文本中已覆盖）"
    return out


def analyze(items):
    base_id, base_txt = items[0]
    base_cov = coverage(base_txt)
    rep = {"base_id": base_id, "base_classes": {k: v for k, v in base_cov.items() if v},
           "rows": [], "bad_hits": {}, "missing_classes": {}, "no_dual_lock": {}, "ok": True}
    for sid, txt in items:
        cov = coverage(txt)
        miss = [k for k, v in cov.items() if not v]
        bad = sorted(set(bad_hits(txt)))
        if bad:
            rep["bad_hits"][sid] = bad
        if miss:
            rep["missing_classes"][sid] = miss
        # 🔴 v1.35 判据 3：用了参考图却没声明「首帧 = 尾帧」
        no_lock = ("<Picture 1>" in txt or "<Picture1>" in txt.replace(" ", "")) \
            and not has_dual_lock(txt)
        if no_lock:
            rep["no_dual_lock"][sid] = "缺首帧=尾帧声明"
        rep["rows"].append({"id": sid, "chars": len(txt),
                            "classes": sum(1 for v in cov.values() if v),
                            "missing": miss, "bad": bad, "no_dual_lock": no_lock})
    if not any(base_cov.values()):
        rep["ok"] = False
        rep["error"] = f"段 {base_id} 没有可识别的镜头约束句，无法建立基准"
    elif rep["bad_hits"] or rep["missing_classes"] or rep["no_dual_lock"]:
        rep["ok"] = False
    return rep


def fix(ep, dry_run=False):
    """删冲突景别词 + 按 4 类约束补齐（每类只补 1 句，取段1 原句，缺则用标准句）"""
    items, (shots, segs, primary) = collect(ep)
    before = analyze(items)
    if before.get("error"):
        return before, False

    base_id, base_txt = items[0]
    # 🔴 基准句本身也要先剃掉违规景别词再拿来补 —— 否则「补进去的标准句」
    #    反而是从段1 原文抄的 `a static medium shot`，一补就把违规词又带回来了。
    std = stds_for(base_txt)
    base_cands = {}
    for k, rx in KEY_CLASSES:
        cand = None
        for sent in cam_sentences(base_txt):
            if rx.search(sent) and not bad_hits(sent):
                cand = sent.strip().rstrip("，,；;。 ")
                break
        base_cands[k] = cand
    std_map = {k: std[i] for i, (k, _) in enumerate(KEY_CLASSES)}   # 4 类 ↔ 4 条标准句

    fixed, removed_all = {}, {}
    for sid, txt in items:
        new, removed = strip_bad_clauses(txt)
        if removed:
            removed_all[sid] = removed
        cov = coverage(new)
        need = []
        for k, rx in KEY_CLASSES:
            if cov.get(k):
                continue
            cand = base_cands.get(k) or std_map.get(k)
            if cand and cand not in new:
                need.append(cand)
        if need:
            new = append_to_section(new, need)
        # 🔴 v1.35 判据 3：双端锁定（幂等；模板稿本来就有，等于空转）
        new, lock_acts = apply_dual_lock(new)
        if lock_acts:
            removed = (removed or []) + ["[锁定] " + "、".join(lock_acts)]
        if bad_hits(new):                       # 幂等：补句可能又把词带回来
            new, extra = strip_bad_clauses(new)
            if extra:
                removed = (removed or []) + extra
        fixed[sid] = new

    changed = any(fixed[sid] != txt for sid, txt in items)
    if changed and not dry_run:
        # 主桶：全量写回
        for i, x in enumerate(primary):
            sid = items[i][0]
            if sid in fixed:
                x["promptEn"] = fixed[sid]
                x.pop("prompt", None)
        # 另一桶：只在它原本就有 prompt 时按位置同步（不把空段写满）
        other = segs if primary is shots else shots
        for i, x in enumerate(other):
            if i >= len(items):
                break
            sid = items[i][0]
            if sid in fixed and (x.get("promptEn") or "").strip():
                x["promptEn"] = fixed[sid]
                x.pop("prompt", None)
    after = analyze([(sid, fixed[sid]) for sid, _ in items])
    after["removed"] = removed_all
    after["changed"] = changed
    return after, changed


def main():
    ap = argparse.ArgumentParser(description="跨段镜头/构图一致性检查与修复")
    ap.add_argument("--episode", required=True)
    ap.add_argument("--fix", action="store_true", help="按段1 基准清理并补齐，写回 episode.json")
    ap.add_argument("--dry-run", action="store_true", help="配合 --fix：只报告不落盘")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    p = Path(a.episode)
    if not p.exists():
        print(f"[ERROR] 找不到 {p}", file=sys.stderr)
        return 1
    ep = json.loads(p.read_text(encoding="utf-8"))
    items, _ = collect(ep)
    if len(items) < 2:
        print("只有 1 段，无需跨段比对")
        return 0

    rep = analyze(items)
    if a.fix:
        rep, changed = fix(ep, dry_run=a.dry_run)
        if changed and not a.dry_run:
            p.write_text(json.dumps(ep, ensure_ascii=False, indent=2), encoding="utf-8")

    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(f"期：{p.parent.name}  段数 {len(items)}  基准段 = {rep.get('base_id')}")
        print("基准（段1）已覆盖的约束类：")
        for k, v in (rep.get("base_classes") or {}).items():
            print(f"   · {k}: {v[:78]}")
        print("\n逐段：")
        for r in rep["rows"]:
            flag = []
            if r["bad"]:
                flag.append(f"❌ 具体景别词 {r['bad']}")
            if r["missing"]:
                flag.append(f"❌ 缺约束类 {r['missing']}")
            if r.get("no_dual_lock"):
                # 🔴 v1.35：必须单独点出来，否则用户只看到"❌ 不一致"却找不到原因（实测踩到）
                flag.append("❌ 缺首帧=尾帧双端锁定")
            print(f"   {r['id']:<6} {r['chars']:>5}字  约束 {r['classes']}/4  "
                  + ("；".join(flag) if flag else "✅ 齐全"))
        if rep.get("removed"):
            print("\n已删除的冲突分句：")
            for sid, ss in rep["removed"].items():
                for s in ss[:3]:
                    print(f"   - {sid}: {s[:88]}")
        if a.fix:
            print(f"\n{'（dry-run，未落盘）' if a.dry_run else '✅ 已修并写回'}"
                  f" · 一致性：{'通过' if rep['ok'] else '仍有问题'}")
        else:
            print(f"\n结论：{'✅ 全期一致' if rep['ok'] else '❌ 存在不一致（加 --fix 可自动修）'}")
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
