#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_history_delete.py — 历史记录删除 / 索引自愈 回归测试（H3 通用版）

覆盖：
  ① 未访问过 GET / 时直接查 /api/state → 历史也必须是完整的（原 bug：只索引被访问的那一期）
  ② 非 purge 删除 = 移出历史：目录与视频仍在硬盘上，落 .hidden 标记
  ③ 删的就是当前期 → currentEpisode 不回落成刚删的期（原 bug）
  ④ 删光所有期后索引不会「复活」已移出的期（原 bug：boot 会把目录扫回来）
  ⑤ 手工删掉 index.json → 历史自愈回来（且已移出的期仍然不出现）
  ⑥ 期里有任务在排队/生成中 → 删除被 409 拦下（避免花钱的任务变孤儿）
  ⑦ purge 删除 = 连目录和视频一起删
  ⑧ 删空后 /api/state 与看板 HTML 都不炸
  ⑨ /api/unhide 能把移出历史的期找回来

用法：python tests/test_history_delete.py
"""

import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
CLIENT = "_t删除测试"
PORT = 8791

sys.path.insert(0, str(Path(__file__).resolve().parent))   # 为了 import _env
import _env as _tenv                                          # noqa: E402
_tenv.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
sys.path.insert(0, str(SKILL / "tools"))
import h3_common  # noqa: E402

R = []


def chk(name, cond, extra=""):
    R.append((name, bool(cond), extra))
    print(("  ✅ " if cond else "  ❌ ") + name + (("  | " + str(extra)) if extra else ""))


def api(path, body=None, method=None):
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method or ("POST" if data else "GET"))
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:                                       # noqa: BLE001
            return {"ok": False, "http": e.code}


def get_raw(path):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=10) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:                                       # noqa: BLE001
        return "_ERR_%s" % e


def hist():
    return [x.get("episode") for x in api("/api/history").get("history", [])]


def make_episode(ep, with_task=False):
    e = {"client": CLIENT, "episode": ep, "episodeId": ep,
         "createdAt": h3_common.now_str(), "audioMode": "voice_clone",
         "aspectRatio": "9:16", "instanceType": "plus",
         "workflowId": h3_common.WORKFLOW_ID, "hostDesc": "测试", "hostDescEn": "test",
         "audio": {"mode": "voice_clone", "file": "assets/v.wav", "duration": None, "segClips": []},
         "images": {"host": "assets/h.png",
                    "scenes": [{"name": "办公室", "file": "assets/s.png", "en": "an office"}]},
         "shots": [{"id": "s1", "no": 1, "label": "镜1", "line": "测试一下。", "syllables": 4,
                    "durationSec": 3.0, "speed": 1.33, "scene": "办公室",
                    "camera": "固定机位", "motion": "简单手势", "position": "画面中央"}]}
    d = h3_common.episode_dir(CLIENT, ep)
    h3_common.save_json(d / "episode.json", e)
    (d / "videos").mkdir(parents=True, exist_ok=True)
    (d / "videos" / "s1_v1.mp4").write_bytes(b"FAKEMP4" * 100)
    if with_task:
        # 造一条「在途」任务：status=submitted 但 taskId 为空。
        # 这样调度的 tick 既不会重新提交（只有 queued 才提交），也不会去轮询（要 taskId），
        # 状态能稳定停住 —— 否则造 queued 会被 tick 立刻消费掉（首版测试就踩了这个）。
        h3_common.save_json(d / "queue.json", {"episode": ep, "tasks": {
            "s1_v1": {"key": "s1_v1", "shotId": "s1", "vid": "v1", "status": "submitted",
                      "createdAt": h3_common.now_str(),
                      "submittedAt": h3_common.now_str(),
                      "taskId": None, "file": None, "error": None, "retries": 0,
                      "instanceType": "plus", "mode": "voice_clone"}}})
    return d


def main():
    root = h3_common.client_dir(CLIENT)
    if root.exists():
        shutil.rmtree(root)
    h3_common.save_json(root / "account.json",
                        {"client": CLIENT, "member": True, "memberLevel": "plus",
                         "maxConcurrent": 1, "expireDate": "2030-01-01",
                         "askedAt": h3_common.now_str(), "lastConcurrencyFail": None, "note": ""})
    epA, epB, epC = "第01期-测试", "第02期-测试", "第03期-带任务"
    dA, dB, dC = make_episode(epA), make_episode(epB), make_episode(epC, with_task=True)
    print("准备：%s / %s / %s（各有 videos/s1_v1.mp4；第03期带一条在途任务）" % (epA, epB, epC))

    proc = subprocess.Popen([PY, str(SKILL / "tools" / "h3_studio.py"),
                             "--client", CLIENT, "--port", str(PORT)],
                            cwd=str(SKILL), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    try:
        ok = False
        for _ in range(60):
            if api("/api/state").get("ok"):
                ok = True
                break
            time.sleep(0.4)
        chk("后台拉起来且 /api/state 可达 :%d" % PORT, ok)
        if not ok:
            print(proc.stdout.read()[:3000])
            return 1

        # ---- ① 没访问过 GET / 也要有完整历史（原 bug）----
        b = api("/api/state")
        chk("① 未访问 GET / 时历史也是完整的（3 期）", set(hist()) == {epA, epB, epC}, hist())
        chk("① currentEpisode 落在最后一期", b.get("currentEpisode") == epC, b.get("currentEpisode"))

        # ---- ⑥ 有任务在跑 → 删除被拦 ----
        r = api("/api/delete", {"ep": epC})
        chk("⑥ 有排队任务时期删除被 409 拦下", r.get("ok") is False and r.get("inflight") == 1, r)
        chk("⑥ 拦截后目录还在、索引未被改", dC.is_dir() and epC in hist())
        r = api("/api/delete", {"ep": epC, "force": True})
        chk("⑥ force 可以强行越过拦截", r.get("ok") is True, r)
        # 复原第03期为「可见」以便后面测试
        (dC / ".hidden").unlink(missing_ok=True)
        api("/api/unhide", {"ep": epC})
        chk("⑨ /api/unhide 能找回移出历史的期", epC in hist(), hist())
        chk("⑨ 找回后 hidden 列表里没有了", epC not in (api("/api/state").get("hidden") or []),
            api("/api/state").get("hidden"))

        # ---- ② / ③ 非 purge 删除当前期 ----
        r = api("/api/delete", {"ep": epC})
        chk("② 非 purge 删除返回 ok", r.get("ok") is True, r)
        chk("② 目录与视频仍在硬盘上", dC.is_dir() and (dC / "videos" / "s1_v1.mp4").exists())
        chk("② 落了 .hidden 标记", (dC / ".hidden").exists())
        chk("② 历史里没有了", epC not in hist(), hist())
        chk("② 接口把「可找回」的期报出来了", epC in (api("/api/state").get("hidden") or []),
            api("/api/state").get("hidden"))
        b = api("/api/state")
        chk("③ currentEpisode 没回落成已删的期", b.get("currentEpisode") != epC,
            "current=%r" % b.get("currentEpisode"))
        chk("③ currentEpisode 切到了还在历史的期", b.get("currentEpisode") in (epA, epB),
            "current=%r" % b.get("currentEpisode"))
        chk("③ 看板 state.episode 同步跟上", b.get("state", {}).get("episode") == b.get("currentEpisode"))

        # ---- ④ 删光历史，已移出的期不许复活 ----
        for e in list(hist()):
            api("/api/delete", {"ep": e, "force": True})
        chk("④ 历史已清空", hist() == [], hist())
        api("/api/state")
        time.sleep(11)                                  # 跨过一个 tick，看同步逻辑会不会把目录扫回来
        chk("④ 跨一个 tick 后已移出的期没有复活", hist() == [], hist())
        chk("④ 但目录仍在硬盘上（数据没丢）", dA.is_dir() and dB.is_dir() and dC.is_dir())

        # ---- ⑤ index.json 被删 → 自愈（且已移出的期仍不出现）----
        (root / "index.json").unlink(missing_ok=True)
        b = api("/api/state")
        chk("⑤ index.json 删除后历史为空（符合「索引即事实」）", hist() == [], hist())
        (dA / ".hidden").unlink(missing_ok=True)        # 手工把第01期恢复可见
        (dB / ".hidden").unlink(missing_ok=True)
        api("/api/state")
        h = hist()
        chk("⑤ 恢复可见的两期被自动登记回历史", set(h) == {epA, epB}, h)
        chk("⑤ 仍带 .hidden 的第03期没有混进来", epC not in h, h)

        # ---- ⑧ 空期不炸 ----
        for e in list(hist()):
            api("/api/delete", {"ep": e, "force": True})
        b = api("/api/state")
        chk("⑧ 删空后 history 为空、currentEpisode 为空",
            b.get("history") == [] and (b.get("currentEpisode") or "") == "",
            {"hist": b.get("history"), "cur": b.get("currentEpisode")})
        chk("⑧ 删空后 state 仍是完整骨架（有 shots 键）", "shots" in b.get("state", {}),
            list(b.get("state", {}).keys())[:8])
        chk("⑧ 删空后看板 HTML 仍能渲染", len(get_raw("/")) > 5000, "len=%d" % len(get_raw("/")))

        # ---- ⑦ purge 真删盘 ----
        dA2 = make_episode("第04期-彻底删")
        api("/api/state")
        r = api("/api/delete", {"ep": "第04期-彻底删", "purge": True})
        chk("⑦ purge 返回 ok", r.get("ok") is True, r)
        chk("⑦ 目录整体消失", not dA2.exists())
        chk("⑦ 视频文件一起没了", not (dA2 / "videos" / "s1_v1.mp4").exists())

        rc = api("/api/stop", {})
        chk("⑩ /api/stop 返回 stopping", rc.get("ok") is True, rc)
    finally:
        try:
            proc.wait(timeout=15)
        except Exception:                                       # noqa: BLE001
            proc.kill()
        if root.exists():
            shutil.rmtree(root)
        print("已清理测试客户目录")

    print("\n" + "=" * 66)
    bad = [x for x in R if not x[1]]
    print("共 %d 项 · ✅ %d · ❌ %d" % (len(R), len(R) - len(bad), len(bad)))
    for n, _, e in bad:
        print("   ❌ " + n + ("  | " + str(e) if e else ""))
    print("ALL OK" if not bad else "HAS FAILURES")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
