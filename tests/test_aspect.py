#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_aspect.py — 画幅归一化（RH node 11 ResolutionSelector 只认带英文后缀的枚举）

为什么必须有这个测试（真实事故）
--------------------------------
2026-09-17 NORCY自述片，两条任务全部 FAILED：

    exception_type = prompt_outputs_failed_validation
    node_name      = ResolutionSelector   node_id = 11
    traceback      = aspect_ratio: '16:9' not in
                     ['1:1 (Square)', '2:3 (Portrait Photo)', '3:2 (Photo)',
                      '3:4 (Portrait Standard)', '4:3 (Standard)',
                      '9:16 (Portrait Widescreen)', '16:9 (Widescreen)', '21:9 (Ultrawide)']
    current_outputs = []        ← 节点根本没跑，参数校验阶段就死了

我们传的是简写 '16:9'，节点要的是 '16:9 (Widescreen)'。
本套件锁死：**任何写法进 submit_h3 之前，都必须被归一成枚举全值。**
"""

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))

from h3_common import ASPECT_ENUM, H3_NODES, aspect_ratio_key, resolve_aspect   # noqa: E402
import submit_h3 as S                                                # noqa: E402
from build_prompt import aspect_en                                   # noqa: E402

PASS = FAIL = 0


def ck(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✅ " + msg)
    else:
        FAIL += 1
        print("  ❌ " + msg)


print("准备：画幅归一化回归（零网络、零花费）")
print()

print("--- ① 简写 → RH 枚举全值 ---")
for k, v in {
    "16:9": "16:9 (Widescreen)",
    "9:16": "9:16 (Portrait Widescreen)",
    "1:1": "1:1 (Square)",
    "21:9": "21:9 (Ultrawide)",
    "3:4": "3:4 (Portrait Standard)",
    "4:3": "4:3 (Standard)",
    "2:3": "2:3 (Portrait Photo)",
    "3:2": "3:2 (Photo)",
}.items():
    got = resolve_aspect(k)
    ck(got == v, f"{k!r} → {got!r}" + ("" if got == v else f"（应为 {v!r}）"))
print()

print("--- ② 枚举全值必须幂等（已经带后缀的不能二次加工）---")
for e in ASPECT_ENUM:
    ck(resolve_aspect(e) == e, f"{e!r} 原样返回")
print()

print("--- ③ 中文别名 ---")
for cn, exp in [("横屏", "16:9 (Widescreen)"), ("竖屏", "9:16 (Portrait Widescreen)"),
                ("竖版", "9:16 (Portrait Widescreen)"), ("方屏", "1:1 (Square)")]:
    ck(resolve_aspect(cn) == exp, f"{cn!r} → {resolve_aspect(cn)!r}")
print()

print("--- ④ 空值/None 回落到默认竖屏 ---")
ck(resolve_aspect("") == "9:16 (Portrait Widescreen)", "空串 → 9:16 (Portrait Widescreen)")
ck(resolve_aspect(None) == "9:16 (Portrait Widescreen)", "None → 9:16 (Portrait Widescreen)")
print()

print("--- ⑤ 非法值必须当场拦下（不能带着错值去提交、白花钱）---")
for bad in ("16:10", "abc", "正方形"):
    try:
        resolve_aspect(bad)
        ck(False, f"非法值 {bad!r} 应报错退出")
    except SystemExit:
        ck(True, f"非法值 {bad!r} 已拦下（exit 1）")
print()

print("--- ⑥ submit_h3 注入画幅节点的值必须是合法枚举（事故根因链）---")
# ⚠️ 节点号从 h3_common 的实锤表取，**不要写死** —— 换工作流时节点号会变
#    （定制版是 node 11，本版是 node 61），写死会让这条测试在换流后"假通过/假失败"
ASP_NODE, ASP_FIELD = H3_NODES["aspect"]
print(f"    （本版画幅节点 = node {ASP_NODE}.{ASP_FIELD}）")
for asp in ("16:9", "横屏", "16:9 (Widescreen)"):
    spec = {"phase": "h3", "aspectRatio": asp, "durationSec": 9.0, "nodes": []}
    nodes = S.build_node_info(spec, {}, "dummy-key", dry=True)
    got = [n.get("fieldValue") for n in nodes
           if str(n.get("nodeId")) == ASP_NODE and n.get("fieldName") == ASP_FIELD]
    val = got[0] if got else None
    ck(val in ASPECT_ENUM, f"输入 {asp!r} → node {ASP_NODE} 拿到 {val!r}"
                           + ("" if val in ASPECT_ENUM else "（非法，RH 会 FAILED）"))
print()

print("--- ⑥b duration 必须注入到真实的 TrimAudioDuration 节点 ---")
DUR_NODE, DUR_FIELD = H3_NODES["duration"]
spec = {"phase": "h3", "aspectRatio": "9:16", "durationSec": 7.25, "nodes": []}
nodes = S.build_node_info(spec, {}, "dummy-key", dry=True)
d = [n.get("fieldValue") for n in nodes
     if str(n.get("nodeId")) == DUR_NODE and n.get("fieldName") == DUR_FIELD]
ck(d and abs(float(d[0]) - 7.25) < 1e-6,
   f"duration 注入 node {DUR_NODE}.{DUR_FIELD} = {d[0] if d else None}")
print()

print("--- ⑥c tts 阶段不该注入画幅（那条流没有 ResolutionSelector）---")
spec = {"phase": "tts", "aspectRatio": "16:9", "nodes": []}
nodes = S.build_node_info(spec, {}, "dummy-key", dry=True)
ck(not [n for n in nodes if n.get("fieldName") == "aspect_ratio"],
   "tts 阶段没有画幅节点被注入")
print()

print("--- ⑦ prompt 文案里的画幅写法不受全值影响 ---")
for a, exp in [("16:9", "16:9 horizontal"), ("16:9 (Widescreen)", "16:9 horizontal"),
               ("9:16", "9:16 vertical"), ("9:16 (Portrait Widescreen)", "9:16 vertical")]:
    got = aspect_en(a)
    ck(got == exp, f"aspect_en({a!r}) = {got!r}")
ck(aspect_ratio_key("16:9 (Widescreen)") == "16:9", "纯比例提取 16:9 (Widescreen) → 16:9")
print()

print("=" * 66)
print(f"共 {PASS + FAIL} 项 · ✅ {PASS} · ❌ {FAIL}")
print("ALL OK" if FAIL == 0 else "HAS FAILURE")
sys.exit(1 if FAIL else 0)
