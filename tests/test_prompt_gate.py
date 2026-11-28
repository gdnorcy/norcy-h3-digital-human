#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_prompt_gate.py — 「提示词来源闸」+「首段验证闸」回归测试

**只做本地计算，绝不联网、绝不提交任何任务**（不跑 tick()、不碰 /api/submit）。

为什么要单独一套：
用户 2026-09-17 定的流程是「agent 用 h3-prompt-writing 现写提示词，直接进 node95」。
这条链路有两个**静默失效点**，一旦复发没人会发现，只是成片悄悄变差：
  ① agent 忘了写 promptEn → 提交时静默回退模板 prompt（成片质量降级但看起来"成功"）
  ② 首段在第 1 段刚生成时就抢跑 → agent 还没来得及写 prompt，第 1 段已经烧了钱
所以两者都必须有测试钉住。

覆盖：
  ① 没写 promptEn → self_check 硬拦（FAIL）
  ② allowTemplatePrompt=true → 放行，但留 WARN
  ③ 写了 promptEn → 闸门静默通过
  ④ plan_cuts.to_episode 会把段上的 promptEn 透传进 shots（这个坑踩过）
  ⑤ write_prompts 三种 JSON 形状解析
  ⑥ write_prompts 同时写进 cuts.plan.segments 与 shots
  ⑦ write_prompts 有段没写 → 退出码 2
  ⑧ submit_first_round：首轮只入队 s1
     ★ 且**只认“真的提交出去过”的首段**（有 taskId）—— 被自检/参数闸拦下的失败任务
       （无 taskId、没花钱）不算“跑过”，否则验证闸会被静默跳过（2026-09-20 真实事故）
  ⑨ 第 1 段跑过之后 → 剩余段入队、且不重复入队 s1
  ⑩ 源码守卫：/api/confirm_cuts 里不许再出现 enqueue（防抢跑回潮）

用法：python tests/test_prompt_gate.py
"""

import json
import shutil
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))   # 为了 import _env
import _env as _tenv                                          # noqa: E402
_tenv.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
sys.path.insert(0, str(SKILL / "tools"))

import build_prompt as BP          # noqa: E402
import h3_common as HC             # noqa: E402
import h3_studio as HS             # noqa: E402
import plan_cuts as PC             # noqa: E402
import write_prompts as WP         # noqa: E402

CLIENT = "_tGate测试"
EP = "第01期-闸门测试"

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


# ---------------- ① ~ ③ prompt 来源闸 ----------------
def t_gate():
    print("\n① 提示词来源闸（build_prompt.self_check）")
    ep = {
        "client": CLIENT, "episode": EP, "stage": "first",
        "aspectRatio": "9:16 (Portrait Widescreen)",
        "images": {"host": "assets/host.png"},
        "shots": [{"id": "s1", "label": "镜1", "line": "大家好，欢迎来到我的频道。",
                   "durationSec": 4.2, "syllables": 12, "audioFile": "audio/s1.wav"}],
    }
    sh = ep["shots"][0]
    base = Path(SKILL / "clients" / CLIENT / "episodes" / EP)
    nodes = BP.build_nodes(ep, sh, "full_track", base)

    def run(e, shot):
        it = [{"shot": shot, "prompt": BP.prompt_of(e, shot, "full_track", 1),
               "nodes": nodes}]
        return BP.self_check(e, it, "full_track")

    # ① 没写 promptEn → 必须 FAIL
    msgs = run(ep, sh)
    fails = [m for lv, m in msgs if lv == "FAIL" and "缺 agent 手写提示词" in m]
    chk("没写 promptEn → FAIL 硬拦", bool(fails), fails[:1])

    # ② 显式允许模板回退 → 不再 FAIL，但要留 WARN
    ep2 = dict(ep, allowTemplatePrompt=True)
    msgs2 = run(ep2, sh)
    fails2 = [m for lv, m in msgs2 if lv == "FAIL" and "缺 agent 手写提示词" in m]
    warns2 = [m for lv, m in msgs2 if lv == "WARN" and "模板回退" in m]
    chk("allowTemplatePrompt=true → 不拦", not fails2)
    chk("allowTemplatePrompt=true → 留 WARN", bool(warns2), warns2[:1])

    # ③ 写了 promptEn → 闸门静默通过（不产生相关 FAIL/WARN）
    ep3 = json.loads(json.dumps(ep))
    sh3 = ep3["shots"][0]
    sh3["promptEn"] = BP.build_prompt(ep3, sh3, "full_track", 1)
    msgs3 = run(ep3, sh3)
    noise = [m for lv, m in msgs3 if "手写提示词" in m or "模板回退" in m]
    chk("写了 promptEn → 闸门静默通过", not noise, noise[:1])
    chk("prompt_source 认得出来",
        BP.prompt_source(ep3, sh3).startswith("agent 手写"),
        BP.prompt_source(ep3, sh3))
    chk("prompt_source 认出模板回退",
        "模板回退" in BP.prompt_source(ep, sh), BP.prompt_source(ep, sh))


# ---------------- ④ 透传 ----------------
def t_carry():
    print("\n② plan_cuts.to_episode 透传 promptEn")
    r = {
        "total": 10.0, "hardCut": False, "oversize": False,
        "segments": [
            {"id": "s1", "line": "甲。", "durationSec": 4.0, "syllables": 3,
             "file": "audio/s1.wav", "start": 0.0, "end": 4.0, "promptEn": "P1"},
            {"id": "s2", "line": "乙。", "durationSec": 6.0, "syllables": 3,
             "file": "audio/s2.wav", "start": 4.0, "end": 10.0},
        ],
    }
    ep = PC.to_episode(r, {"client": CLIENT}, "audio/all.wav")
    chk("s1 的 promptEn 透传进 shots", ep["shots"][0].get("promptEn") == "P1",
        ep["shots"][0].get("promptEn"))
    chk("没写的段不产生空键", "promptEn" not in ep["shots"][1])
    chk("透传后 prompt_of 直接取用",
        BP.prompt_of(ep, ep["shots"][0], "full_track", 1) == "P1")
    chk("audioMode 恒为 full_track", ep["audioMode"] == "full_track")
    chk("segClips 2 条", len(ep["audio"]["segClips"]) == 2)


# ---------------- ⑤ ~ ⑦ write_prompts ----------------
def t_writer():
    print("\n③ write_prompts 解析 / 写入 / 缺段告警")
    chk("形状 A {id:prompt}", WP.normalize({"s1": " A ", "s2": "B"}) == {"s1": "A", "s2": "B"})
    chk("形状 B [{id,promptEn}]",
        WP.normalize([{"id": "s1", "promptEn": "A"}]) == {"s1": "A"})
    chk("形状 C {prompts:[…]}",
        WP.normalize({"prompts": [{"id": "s1", "prompt": "A"}]}) == {"s1": "A"})
    chk("别名 text / content",
        WP.normalize({"s1": {"text": "X"}, "s2": {"content": "Y"}}) == {"s1": "X", "s2": "Y"})

    root = HC.clients_dir() / CLIENT / "episodes" / EP
    root.mkdir(parents=True, exist_ok=True)
    ep_p = root / "episode.json"
    ep = {
        "client": CLIENT, "episode": EP, "stage": "cuts",
        "cuts": {"confirmed": False, "plan": {"segments": [
            {"id": "s1", "line": "甲。", "durationSec": 4.0, "syllables": 3, "start": 0.0, "end": 4.0},
            {"id": "s2", "line": "乙。", "durationSec": 6.0, "syllables": 3, "start": 4.0, "end": 10.0},
            {"id": "s3", "line": "丙。", "durationSec": 5.0, "syllables": 3, "start": 10.0, "end": 15.0},
        ]}},
        "shots": [],
    }
    ep_p.write_text(json.dumps(ep, ensure_ascii=False, indent=2), encoding="utf-8")

    # 只写 2 段 → 退出码 2（逼 agent 补全）
    rc = WP.write(ep_p, {"s1": "P1", "s2": "P2"}, require_all=True)
    chk("有段没写 → 退出码 2", rc == 2, rc)
    d = json.loads(ep_p.read_text(encoding="utf-8"))
    segs = d["cuts"]["plan"]["segments"]
    chk("s1 写进 cuts.plan.segments", segs[0].get("promptEn") == "P1")
    chk("s2 写进 cuts.plan.segments", segs[1].get("promptEn") == "P2")
    chk("s3 保持没写", "promptEn" not in segs[2])

    # 写全 + 同时有 shots → 两边都要更新
    d["shots"] = [{"id": "s1", "line": "甲。"}, {"id": "s2", "line": "乙。"},
                  {"id": "s3", "line": "丙。"}]
    ep_p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    rc = WP.write(ep_p, {"s1": "Q1", "s2": "Q2", "s3": "Q3"})
    chk("写全 → 退出码 0", rc == 0, rc)
    d = json.loads(ep_p.read_text(encoding="utf-8"))
    chk("shots 也同步更新",
        [s.get("promptEn") for s in d["shots"]] == ["Q1", "Q2", "Q3"],
        [s.get("promptEn") for s in d["shots"]])
    chk("segments 与 shots 一致",
        [s.get("promptEn") for s in d["cuts"]["plan"]["segments"]] == ["Q1", "Q2", "Q3"])
    chk("dry-run 不落盘", WP.write(ep_p, {"s1": "Z"}, require_all=False, dry_run=True) == 0
        and json.loads(ep_p.read_text(encoding="utf-8"))["shots"][0]["promptEn"] == "Q1")


# ---------------- ⑧ ~ ⑨ 首段验证闸 ----------------
def t_first_round():
    print("\n④ 首段验证闸（Studio.submit_first_round）")
    root = HC.clients_dir() / CLIENT / "episodes" / EP
    (root / "audio").mkdir(parents=True, exist_ok=True)
    ep = {
        "client": CLIENT, "episode": EP, "stage": "first",
        "aspectRatio": "9:16 (Portrait Widescreen)",
        "instanceType": "plus", "allowTemplatePrompt": False,
        "images": {"host": "assets/host.png"},
        "audioMode": "full_track",
        "audio": {"mode": "full_track", "file": "audio/all.wav", "duration": 15.0,
                  "segClips": [{"segment": f"s{i}", "file": f"audio/s{i}.wav",
                                "start": 0.0, "end": 5.0, "duration": 5.0} for i in (1, 2, 3)]},
        "shots": [{"id": f"s{i}", "label": f"镜{i}", "line": f"第{i}句。",
                   "durationSec": 5.0, "syllables": 6, "audioFile": f"audio/s{i}.wav",
                   "promptEn": f"PROMPT_{i}"} for i in (1, 2, 3)],
    }
    (root / "episode.json").write_text(json.dumps(ep, ensure_ascii=False, indent=2),
                                       encoding="utf-8")

    st = HS.Studio(CLIENT, "dummy-key-not-used", current=EP, port=0)
    st.save_queue(EP, {"tasks": {}, "updatedAt": HC.now_str()})

    rnd, added = st.submit_first_round(EP)
    chk("首轮 round=first", rnd == "first", rnd)
    chk("首轮只入队 s1", [a.split("__")[0] for a in added] == ["s1"], added)
    chk("首轮任务状态是 queued",
        st.queue(EP)["tasks"][added[0]]["status"] == "queued")

    # ★ 2026-09-20 实锤（真实事故）：**提交前就被自检拦下**的首段任务
    #   （没有 taskId、一分钱没花）不许被当成“首段已跑过” ——
    #   否则下一次点击会**跳过首段验证闸、把剩余段全部入队**。
    #   事故经过：用户先点一次「▶ 生成首段」被“缺提示词”闸拦下（产生一条 failed）
    #   → agent 补完提示词他再点 → s1 重跑 + s2/s3 全部入队。
    q0 = st.queue(EP)
    q0["tasks"][added[0]]["status"] = "failed"
    q0["tasks"][added[0]]["error"] = ("提交前自检未通过：[s1] "
                                      "缺 agent 手写提示词（shot.promptEn）")
    st.save_queue(EP, q0)
    rnd_f, added_f = st.submit_first_round(EP)
    chk("首段被自检拦下（无 taskId）→ 仍判 round=first"
        "（验证闸不许被跳过）",
        rnd_f == "first" and [a.split("__")[0] for a in added_f] == ["s1"], (rnd_f, added_f))

    # 模拟第 1 段**真的提交过并出片**（真提交出去的任务必然带 taskId）
    first_key = added_f[0]
    q = st.queue(EP)
    q["tasks"][first_key]["status"] = "done"
    q["tasks"][first_key]["taskId"] = "2101625273027088386"
    q["tasks"][first_key]["file"] = "videos/s1_v2.mp4"
    st.save_queue(EP, q)

    rnd2, added2 = st.submit_first_round(EP)
    chk("复点 round=rest（留 taskId = 真花过钱）", rnd2 == "rest", rnd2)
    chk("剩余 s2/s3 入队",
        sorted(a.split("__")[0] for a in added2) == ["s2", "s3"], added2)
    chk("不重复入队 s1", not any(a.startswith("s1__") for a in added2))
    rnd3, added3 = st.submit_first_round(EP)
    chk("全部入队后再点 → 空 added", added3 == [], added3)

    # 没有 shots 时必须是可读的报错，而不是 IndexError
    (root / "episode.json").write_text(
        json.dumps(dict(ep, shots=[], stage="cuts"), ensure_ascii=False), encoding="utf-8")
    try:
        st.submit_first_round(EP)
        chk("无 shots → 抛可读错误", False, "没抛")
    except RuntimeError as ex:
        chk("无 shots → 抛可读错误", "确认切割方案" in str(ex), str(ex))
    except Exception as ex:                                  # noqa: BLE001
        chk("无 shots → 抛可读错误", False, f"{type(ex).__name__}: {ex}")


# ---------------- ⑩ 源码守卫 ----------------
def t_source_guard():
    print("\n⑤ 源码守卫（防抢跑 / 防看板回退）")
    src = (SKILL / "tools" / "h3_studio.py").read_text(encoding="utf-8")
    i = src.find('if path == "/api/confirm_cuts":')
    chk("找得到 /api/confirm_cuts 分支", i > 0)
    if i > 0:
        block = src[i:i + 2200]
        # 分支结束标志：下一个 /api/ 路由
        j = block.find('if path == "/api/replan"', 10)
        if j > 0:
            block = block[:j]
        chk("确认切割分支里**不再**入队（防抢跑）", "enqueue(" not in block,
            block[block.find("enqueue(") - 60:][:120] if "enqueue(" in block else "")
        chk("确认切割分支提示 needPrompts", "needPrompts" in block)
    chk("有 submit_first_round 方法", "def submit_first_round" in src)

    board = (SKILL / "tools" / "board_ui.py").read_text(encoding="utf-8")
    chk("看板有 firstState()", "function firstState" in board)
    chk("看板有「▶ 生成首段」按钮文案", "▶ 生成首段" in board)
    chk("看板显示提示词就绪度", "promptReady" in board)
    chk("看板不再有旧文案『✅ 确认切割，先跑第 1 段』",
        "确认切割，先跑第 1 段" not in board)


def main():
    root = HC.clients_dir() / CLIENT
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    try:
        t_gate()
        t_carry()
        t_writer()
        t_first_round()
        t_source_guard()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("\n" + ("ALL OK —— 提示词来源闸 + 首段验证闸全部通过" if ok else "❌ 有失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
