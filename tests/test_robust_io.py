#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_robust_io.py — 写盘韧性 & 「只读接口不被副作用拖垮」的守门测试。

守的是什么
----------
Windows 上杀毒软件（Defender 实时保护）/ 搜索索引服务会在文件刚创建的**极短窗口**里
锁住它 → `save_json` 的 `tmp.write_text` / `tmp.replace` 抛 `PermissionError`
（`[Errno 13]`，底层是 WinError 32 共享冲突）。**实测 5 连跑能撞上 2 次。**

真问题不是「偶发写失败」，而是**只读接口被这个副作用判成失败**：

    /api/state → rebuild_state() → 顺手 save_json(state.json) 一失败
    → 整个接口返 {"ok": false, "error": "[Errno 13] …"} → 看板拿不到状态（显示「0 镜」）

铁律：**副作用失败不得把主流程判成失败。**
（同源的另一条实例：清理临时文件失败，不得把「合并成片」判成失败。）

覆盖：
  ① save_json 前几次失败、随后成功 → 必须最终写成功
  ② save_json 一直失败            → 必须照抛（不许吞掉真错误）
  ③ rebuild_state 在 save_json 一直失败时 → 仍返回完整镜头（只读接口不被拖垮）

自包含：在 `clients/_tRobustIO_<ts>/` 下造测试客户，跑完删干净，不碰真实客户数据。
"""
import json
import shutil
import sys
import time
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env                                     # noqa: E402

_env.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
_env.rerun_if_shimmed()                         # 干净环境自愈（必须在任何文件读写之前）

import h3_common                                # noqa: E402
import h3_studio as HS                          # noqa: E402

CLIENT = "_tRobustIO_%d" % (time.time_ns() % 10**12)
EP = "第01期-写盘韧性"

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


root = h3_common.client_dir(CLIENT)
if root.exists():
    shutil.rmtree(root, ignore_errors=True)

_real_write_text = Path.write_text


def _flaky(n_fail):
    """造一个「前 n_fail 次抛 PermissionError」的 write_text 替身。"""
    state = {"n": 0}

    def _w(self, data, **kw):
        state["n"] += 1
        if state["n"] <= n_fail:
            raise PermissionError(13, "Permission denied（模拟杀毒软件瞬时锁文件）")
        return _real_write_text(self, data, **kw)

    return _w, state


try:
    # ---------------------------------------------------------------- ①
    print("\n--- ① save_json：瞬时失败 → 必须重试成功 ---")
    target = root / "retry.json"
    w, state = _flaky(2)
    Path.write_text = w
    try:
        h3_common.save_json(target, {"a": 1})
        got = json.loads(target.read_text(encoding="utf-8"))
        chk("重试后写成，内容正确", got == {"a": 1}, got)
        chk("确实退让重试了（write 被调 3 次）", state["n"] == 3, "n=%s" % state["n"])
    finally:
        Path.write_text = _real_write_text

    # ---------------------------------------------------------------- ②
    print("\n--- ② save_json：一直失败 → 必须照抛（不许吞真错误） ---")
    w2, state2 = _flaky(10 ** 9)
    Path.write_text = w2
    try:
        raised = False
        try:
            h3_common.save_json(root / "never.json", {"b": 2})
        except PermissionError:
            raised = True
        chk("一直失败时抛出 PermissionError", raised)
        chk("重试次数用满才放弃（4 次）", state2["n"] == 4, "n=%s" % state2["n"])
    finally:
        Path.write_text = _real_write_text

    # ---------------------------------------------------------------- ③
    print("\n--- ③ rebuild_state：写盘全挂，只读接口也不能被拖垮 ---")
    h3_common.save_json(
        root / "account.json",
        {"client": CLIENT, "member": True, "memberLevel": "plus", "maxConcurrent": 3,
         "expireDate": "2030-01-01", "askedAt": h3_common.now_str(),
         "lastConcurrencyFail": None, "note": ""})
    samp = json.loads((SKILL / "examples" / "episode.sample.json").read_text(encoding="utf-8"))
    samp["client"] = CLIENT
    samp["episode"] = samp["episodeId"] = EP
    h3_common.save_json(h3_common.episode_dir(CLIENT, EP) / "episode.json", samp)
    print("  造好测试客户：clients/%s/（分镜 %d 镜）" % (CLIENT, len(samp.get("shots") or [])))

    studio = HS.Studio(CLIENT, "dummy-key-not-used", current=EP, port=0)

    _orig = HS.save_json

    def _boom(*a, **k):
        raise PermissionError(13, "Permission denied（模拟杀毒软件瞬时锁文件）")

    HS.save_json = _boom
    try:
        st, err = None, None
        try:
            st = studio.rebuild_state(EP)
        except Exception as ex:                                     # noqa: BLE001
            err = repr(ex)
        chk("rebuild_state 没有抛异常", err is None, err or "")
        shots = (st or {}).get("shots") or []
        chk("仍然返回完整镜头 —— 接口没被副作用拖垮", len(shots) >= 1, "%d 镜" % len(shots))
        chk("返回体里带 heartbeat", bool((st or {}).get("heartbeat")))
        chk("返回体里带 episode 名", (st or {}).get("episode") == EP)
    finally:
        HS.save_json = _orig

    # 恢复后应当还能正常落盘（证明只是「跳过」，不是「坏了」）
    studio.rebuild_state(EP)
    chk("恢复后 state.json 能正常落盘", (h3_common.episode_dir(CLIENT, EP) / "state.json").exists())

finally:
    shutil.rmtree(root, ignore_errors=True)

print()
print("=" * 60)
print("RESULT: %s" % ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
