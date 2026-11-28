#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""write_prompts.py —— agent 把 h3-prompt-writing 产出的提示词写进 episode.json

【为什么单独做一个脚本】
本版流程规定：提示词由 agent 结合「本镜文案 + 用户形象照」**现写**，
不展示给用户，直接进 node 95。所以 agent 必须把结果落到 episode.json 里，
而手改 JSON 有两个真实风险：
  1) 写到错的层级（写进 cuts.plan.segments 还是 shots？）—— 本脚本**两边都写**，不用选；
  2) 漏写某一段 —— 漏写的那段会走模板回退（质量悄悄降级），
     所以默认 `--require-all`：**只要有一段没写就报错退出**，逼你补全。

【写法】
    # 一次写完所有段（推荐）
    python tools/write_prompts.py --episode <期目录>/episode.json \
        --prompts prompts.json

    # 只写一段（改完一段就重跑该段时用）
    python tools/write_prompts.py --episode <期目录>/episode.json \
        --id s3 --text-file s3_prompt.txt

prompts.json 支持三种形状，随便挑一种：
    {"s1": "…六段式…", "s2": "…"}
    [{"id": "s1", "promptEn": "…"}, {"id": "s2", "promptEn": "…"}]
    {"prompts": [{"id": "s1", "promptEn": "…"}]}
也接受 prompt / text / content 作为 promptEn 的别名键。

【时机】
· stage=cuts（还没确认切割）：段在 cuts.plan.segments 里，**此时写最稳**
· stage=first / h3（已确认）：段在 shots 里，两边一起更新
· 两边都会写，所以任何时点调用都安全，且可重复调用覆盖旧值。

【引号会被自动剥掉（重要）】
官方 base-en §4.5：**双引号 = 屏幕文字 = 字幕元凶**。2026-09-18 首跑实锤：6 个成片里
唯一出现「烧进画面的字幕」的那一镜，其 `<d>` 台词恰好是唯一带中文引号的 —— 画面里的
字幕就是 `<d>` 原文按标点切块渲染的（连动效 emoji 都带上了）。
所以本脚本写入时**强制剥掉所有引号**（含中文引号），并打印剥了几处。
⚠️ 剥引号是**安全的**：引号不发声，音频是 TTS 生成后 1:1 复用的成品音轨，
   口型/时长/内容一个字都不动。**不需要**为了引号去重生成音频。

【退出码】
0 全写成功 / 2 有段缺提示词（--require-all 生效时）/ 1 参数或文件错误
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_prompt import count_quotes, strip_quotes     # noqa: E402
from h3_common import load_json, save_json              # noqa: E402
from prompt_consistency import analyze as pc_analyze, fix as pc_fix   # noqa: E402

ALIAS = ("promptEn", "prompt", "text", "content")


def normalize(raw):
    """把各种形状的输入统一成 {id: prompt}"""
    out = {}
    items = []
    if isinstance(raw, dict):
        if isinstance(raw.get("prompts"), list):
            items = raw["prompts"]
        else:
            # {id: prompt} 形式；值也可能是 dict（含 promptEn 键）
            for k, v in raw.items():
                if isinstance(v, str):
                    out[str(k)] = v.strip()
                elif isinstance(v, dict):
                    for a in ALIAS:
                        if isinstance(v.get(a), str) and v[a].strip():
                            out[str(k)] = v[a].strip()
                            break
            return out
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("prompts 文件必须是 JSON 对象或数组")

    for it in items:
        if not isinstance(it, dict):
            raise ValueError(f"数组元素必须是对象，收到 {type(it).__name__}")
        sid = str(it.get("id") or it.get("segment") or it.get("shot") or "").strip()
        if not sid:
            raise ValueError("数组元素缺 id")
        for a in ALIAS:
            if isinstance(it.get(a), str) and it[a].strip():
                out[sid] = it[a].strip()
                break
    return out


def write(ep_path, prompts, require_all=True, dry_run=False, consistency=True):
    p = Path(ep_path)
    if not p.exists():
        print(f"[ERROR] 找不到 {p}", file=sys.stderr)
        return 1
    ep = load_json(p, {}) or {}

    segs = ((ep.get("cuts") or {}).get("plan") or {}).get("segments") or []
    shots = ep.get("shots") or []
    if not segs and not shots:
        print("[ERROR] 既没有 cuts.plan.segments 也没有 shots —— 先跑完语音克隆拿到切割方案",
              file=sys.stderr)
        return 1

    # 目标 id 全集（以段/镜为准，而不是以 prompts 为准 —— 这样漏写能被发现）
    ids = [str(x.get("id")) for x in (segs or shots)]

    # 🔴 强制剥引号（字幕元凶，2026-09-18 实锤）—— 在**入库之前**做，
    #    这样 episode.json 里的存档永远是干净的，后续任何提交路径都不会带引号。
    stripped_note = []
    for sid in list(prompts):
        n = count_quotes(prompts[sid])
        if n:
            prompts[sid] = strip_quotes(prompts[sid])
            stripped_note.append((sid, n))

    unknown = sorted(set(prompts) - set(ids))
    if unknown:
        print(f"[WARN] 这些 id 不在本期里，已忽略：{unknown}", file=sys.stderr)

    missing = [i for i in ids if i not in prompts]

    n_hit = 0
    for bucket in (segs, shots):
        for x in bucket:
            sid = str(x.get("id"))
            if sid in prompts:
                x["promptEn"] = prompts[sid]
                x.pop("prompt", None)          # 清掉别名，避免两个来源打架
                n_hit += 1
    # ---- v1.34：写完全局一致化（镜头/构图口径） ----
    rep = None
    if consistency:
        before_ok = pc_analyze([(str(x.get("id")), (x.get("promptEn") or "").strip())
                                for x in (segs or shots)]).get("ok")
        rep, changed = pc_fix(ep, dry_run=dry_run)
        if changed and not dry_run:
            save_json(p, ep)
        print(("🤖 提示词一致性：" + ("本就一致" if before_ok else
               ("已按段1 基准清理景别词并补齐 4 类镜头约束" if changed else "⚠ 未改动"))
               + f" · 结果：{'✅ 通过' if rep.get('ok') else '❌ 仍有不一致'}"))
        if rep.get("removed"):
            n = sum(len(v) for v in rep["removed"].values())
            print(f"   删除冲突景别/机位词 {n} 处（不写具体景别，只指向 <Picture 1>）")
        for sid, miss in (rep.get("missing_classes") or {}).items():
            print(f"   ⚠ {sid} 仍缺约束类：{miss}")

    if not dry_run:
        save_json(p, ep)

    print(f"{'（dry-run，未落盘）' if dry_run else '✅'} 已写入 {len(set(prompts) & set(ids))} 段提示词"
          f" · 命中 {n_hit} 处（cuts.plan.segments + shots）")
    if stripped_note:
        print(f"🔴 自动剥掉引号 {sum(n for _, n in stripped_note)} 处（字幕元凶）："
              + "、".join(f"{s}×{n}" for s, n in stripped_note))
        print("   （引号不发声 → 音频/口型/时长都不受影响；不需要重生成音频）")
    for i in ids:
        mark = "✅" if i in prompts else "❌"
        n = len(prompts.get(i, ""))
        print(f"   {mark} {i}  {n if i in prompts else '—'} 字符")

    if missing and require_all:
        print(f"\n[ERROR] 还有 {len(missing)} 段没写提示词：{missing}\n"
              f"        这些段提交时会被自检拦下（除非 episode.json 置 allowTemplatePrompt=true）",
              file=sys.stderr)
        return 2
    return 0


def main():
    ap = argparse.ArgumentParser(description="把 agent 手写的 H3 提示词写进 episode.json")
    ap.add_argument("--episode", required=True, help="期目录下的 episode.json 路径")
    ap.add_argument("--prompts", help="提示词 JSON（{id: prompt} 或 [{id, promptEn}]）")
    ap.add_argument("--id", help="只写一段：段 id（如 s3）")
    ap.add_argument("--text", help="只写一段：提示词正文")
    ap.add_argument("--text-file", help="只写一段：提示词文件（UTF-8）")
    ap.add_argument("--allow-missing", action="store_true",
                    help="允许有段没写（默认每段都必须写）")
    ap.add_argument("--dry-run", action="store_true", help="只看命中情况，不落盘")
    ap.add_argument("--no-consistency", action="store_true",
                    help="跳过后置的跨段镜头/构图一致性处理（默认开启）")
    a = ap.parse_args()

    if a.prompts:
        try:
            raw = json.loads(Path(a.prompts).read_text(encoding="utf-8"))
            prompts = normalize(raw)
        except Exception as ex:                             # noqa: BLE001
            print(f"[ERROR] 读 prompts 失败：{ex}", file=sys.stderr)
            return 1
    elif a.id and (a.text or a.text_file):
        body = a.text if a.text else Path(a.text_file).read_text(encoding="utf-8")
        prompts = {a.id: body.strip()}
    else:
        print("[ERROR] 需要 --prompts 文件，或者 --id + (--text|--text-file)", file=sys.stderr)
        return 1

    if not prompts:
        print("[ERROR] 解析出来 0 条提示词", file=sys.stderr)
        return 1

    return write(a.episode, prompts, require_all=not a.allow_missing, dry_run=a.dry_run,
                 consistency=not a.no_consistency)


if __name__ == "__main__":
    sys.exit(main())
