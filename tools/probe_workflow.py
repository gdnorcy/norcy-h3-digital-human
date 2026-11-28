#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
probe_workflow.py — 只读探针（零成本、不提交、不扣费）

用途：
  1) 验 workflowId 是否有效（属于当前 apiKey 账号、且是可调度的已发布工作流）
  2) 拉线上**最新**节点结构 → 导出 api.json 存档 → 用于实锤节点映射
  3) 顺手核对关键节点字段名是否与本地常量一致（漂移检测）

⚠️ 铁律：**永不拿 `/task/openapi/create` 当结构探针** —— 打到那个接口任务就真跑了，
   无论参数合法与否都会建任务、扣费。要验证只用本脚本。

用法：
    python tools/probe_workflow.py --key <apiKey> --workflow <id> [--out online_api.json]
    python tools/probe_workflow.py --key <apiKey> --all      # 一次验技能内登记的全部工作流
"""
import argparse
import json
import sys
import urllib.request
from pathlib import Path

PROBE_URL = "https://www.runninghub.cn/api/openapi/getJsonApiFormat"

# 本技能登记的工作流（--all 时逐个验）
KNOWN = {
    "tts_clone": ("2100559046238621698", "IndexTTS2 带情绪参考 · 语音克隆"),
    "tts_voxcpm2": ("2109593189056339970", "VoxCPM2 · 方言/多语种声音克隆"),
    "h3_general": ("2120426576910307330", "H3 数字人口播版（现役 · 单图槽 · 33 节点）"),
}

# 关键节点漂移检测：(节点, 应存在的字段)
EXPECT = {
    "tts_clone": [("13", "audio"), ("14", "value"), ("12", "emo_alpha"), ("41", "audio")],
    # VoxCPM2：58=LoadAudio(参考音) 64=CR Prompt Text(文案) 61=LoadModel(LoRA) 60=Generate
    "tts_voxcpm2": [("58", "audio"), ("64", "prompt"), ("61", "lora_name"),
                    ("60", "reference_audio")],
    "h3_general": [("34", "audio"), ("36", "image"), ("61", "aspect_ratio"),
                   ("95", "value"), ("85", "duration"),
                   ("102", "seed")],   # 102=SelfLiftAvatarH3Sampler（钉 seed 用）
}


def probe(api_key: str, workflow_id: str, timeout: int = 60):
    """返回 (ok, payload_or_msg, raw_dict)"""
    body = json.dumps({"apiKey": api_key, "workflowId": str(workflow_id)}).encode()
    req = urllib.request.Request(
        PROBE_URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            j = json.loads(resp.read().decode("utf-8"))
    except Exception as e:                                        # noqa: BLE001
        return False, f"网络异常：{e}", {}
    code = str(j.get("code"))
    if code != "0":
        msg = j.get("msg")
        hint = {
            "810": "ID 无效：不是已发布工作流 / 属于别的账号 / 是 /workflow/ 运行副本",
            "806": "apiKey 无效",
            "816": "企业 Key 额度耗尽（不是 Key 无效！）",
            "1001": "URL 或参数不对",
        }.get(code, "")
        return False, f"code={code} msg={msg}  {hint}", j
    raw = j.get("data")
    if isinstance(raw, str):
        raw = json.loads(raw)
    prompt = (raw or {}).get("prompt")
    if isinstance(prompt, str):
        prompt = json.loads(prompt)
    return True, prompt or {}, j


def drift(role: str, nodes: dict) -> list:
    """对照 EXPECT 检查字段是否还在 —— 工作流被改过就会报出来"""
    out = []
    for nid, field in EXPECT.get(role, []):
        n = nodes.get(str(nid))
        if not n:
            out.append(f"❌ 节点 {nid} 不存在（工作流被改过？）")
            continue
        if field not in (n.get("inputs") or {}):
            out.append(f"❌ 节点 {nid} 缺少字段 {field}（现在有："
                       f"{', '.join((n.get('inputs') or {}).keys())}）")
        else:
            out.append(f"✅ 节点 {nid}.{field} 在位（{n.get('class_type')}）")
    return out


def main():
    ap = argparse.ArgumentParser(description="RH 工作流只读探针")
    ap.add_argument("--key", required=True, help="apiKey")
    ap.add_argument("--workflow", help="单个 workflowId")
    ap.add_argument("--all", action="store_true", help="验证技能内登记的全部工作流")
    ap.add_argument("--out", help="把线上 api.json 存到该路径")
    a = ap.parse_args()

    targets = []
    if a.all:
        targets = list(KNOWN.items())
    elif a.workflow:
        role = next((k for k, v in KNOWN.items() if v[0] == str(a.workflow)), None)
        targets = [(role or "custom", (str(a.workflow), "手工指定"))]
    else:
        print("❌ 要么 --all，要么 --workflow <id>")
        return 1

    bad = 0
    for role, (wid, desc) in targets:
        print("=" * 74)
        print(f"[{role}] {wid}  {desc}")
        ok, nodes, raw = probe(a.key, wid)
        if not ok:
            print(f"  ❌ {nodes}")
            bad += 1
            continue
        print(f"  ✅ 有效 · 线上节点数 = {len(nodes)}")
        for line in drift(role, nodes):
            print("     " + line)
        # 打关键输入值（帮助人工核对，尤其图槽残留）
        for nid in ("34", "36", "13", "14", "41", "95", "85", "61", "12"):
            n = nodes.get(nid)
            if not n:
                continue
            ins = n.get("inputs") or {}
            shown = []
            for k, v in ins.items():
                if isinstance(v, list):
                    continue
                sv = str(v)
                shown.append(f"{k}={sv[:52]}{'…' if len(sv) > 52 else ''}")
            print(f"     · node {nid} ({n.get('class_type')}): {' | '.join(shown)}")
        if a.out:
            p = Path(a.out)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  ↓ 已存档 {p}")

    print("=" * 74)
    print("全部通过 ✅" if not bad else f"有 {bad} 条不通过 ❌")
    return 0 if not bad else 2


if __name__ == "__main__":
    sys.exit(main())
