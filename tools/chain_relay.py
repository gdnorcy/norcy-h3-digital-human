#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""chain_relay.py — 接力模式（单线程·尾帧接首帧）

一句话：**跑完一段，拿这段「成片里看得见的最后一帧」当下一段的首帧**，
所以段与段之间是接着走的，不是每段都从原图重新起构图。代价是**必须串行**，
n 段就是 n 次排队，不能并发。

为什么值得单独做一个模式（2026-11-14 实测，第17期「数字人教学」）：
  · 每段都从原图起步 → 段间必然跳（人物回原位、背景重新起构图）
  · 用上一段的尾帧起步 → 构图/背景视差能接住，跳变显著变小

🔴 三条硬规则（都踩过，别改回去）：

  ① **必须用「成片可见的末帧」，不是原片末帧。**
     合并时每段会按「音频真实时长 + 0.15s」裁掉尾部静音，裁点还会落到关键帧
     边界上（实测再偏 +0.04~0.19s）。第17期实测：s1 原片 15.083s、成片里只有
     14.133s —— 拿原片末帧等于把**观众没看到的 0.95 秒**当成了下一段起点，
     接缝就是这么来的。而「音频时长 + 0.15」算出来的值也不准（关键帧取整），
     所以本脚本**先合并、再量、后抽帧**，不靠算。

  ② **必须单线程**。接力是「i 段渲完才知道 i+1 段的图」，天然串行。
     并发数会被强制压到 1 —— 别指望它快，它的卖点是连续性。
     要快就别用接力（并发跑完再统一校色，但段间会跳）。

  ③ **接力会累积色彩衰减**：每代参考图都是上一代的视频帧，模型会按自己的
     曝光重画整幅，实测饱和度 33.0 → 31.2 → 28.9 → 26.4 单调下滑，亮度也降。
     所以接力模式默认在合并后跑一次 `--color`（时间窗闭环校色，按段对齐）。

用法：
  # 只算尾帧、只打印计划，不提交（先看它对不对）
  python tools/chain_relay.py --client NORCY --episode 第17期-数字人教学 --dry-run

  # 真跑：串行渲染还没出片的段 + 合并 + 校色（接缝硬切，不做淡化）
  python tools/chain_relay.py --client NORCY --episode 第17期-数字人教学 \
      --color

  # 已经全部出过片，只想重做接力链（会覆盖各段 shot.image 后重渲）
  python tools/chain_relay.py ... --force

参数：
  --from s2        从哪一段开始接力（默认 s2；s1 永远用原图）
  --only          只跑指定段（逗号分隔），不连锁
  --blend 0        合并后交叉淡化（秒）。⚠️ 不推荐：2026-11-17 用户定接缝一律硬切
  --color          合并后做时间窗校色
  --no-render      只算尾帧 + 写 shot.image，不提交渲染
  --force          已有出片的段也重渲
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import concat_by_order as CC          # noqa: E402
import h3_studio as HS                # noqa: E402
import ref_color as RC                # noqa: E402  ← 首帧色彩归一化（防逐代漂移）
from h3_common import (audio_duration, find_media_tool, load_json,  # noqa: E402
                       save_json, client_dir)


def log(msg):
    print(msg, flush=True)


def probe_dur(p):
    fp = find_media_tool("ffprobe")
    r = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(p)], capture_output=True, text=True)
    try:
        return float((r.stdout or "").strip())
    except ValueError:
        return 0.0


def extract_frame(video, t, out):
    """抽一帧；**必须退让**：容器时长与可解码末帧差几十毫秒，直接 seek 到末尾会扑空。

    2026-11-14 实锤：`-ss (可见长度-0.04)` 在 10.96s 处报 "no packets"，因为
    单段合并后的文件时长（moov）比最后一帧晚一点点。所以按 0.04 → 0.20 →
    0.40 → 末尾 0.2s（-sseof）四档依次退，取到为止。
    """
    ff = find_media_tool("ffmpeg")
    tries = [t, max(0.0, t - 0.16), max(0.0, t - 0.36)]
    for tt in tries:
        r = subprocess.run([ff, "-y", "-v", "error", "-ss", "%.3f" % max(0.0, tt), "-i", str(video),
                            "-frames:v", "1", "-q:v", "1", str(out)], capture_output=True)
        if r.returncode == 0 and Path(out).exists() and Path(out).stat().st_size > 1024:
            return out
    # 最后一招：从结尾倒着取
    r = subprocess.run([ff, "-y", "-v", "error", "-sseof", "-0.25", "-i", str(video),
                        "-frames:v", "1", "-q:v", "1", str(out)], capture_output=True)
    if r.returncode != 0 or not Path(out).exists():
        raise RuntimeError("抽尾帧失败：%s\n%s" % (video, (r.stderr or b"").decode("utf-8", "replace")[-300:]))
    return out


def visible_len(studio, ep, shot_id, vid):
    """该段在成片里「看得见」多长 —— 用同一条裁切规则单段合并一次来量。

    do_merge 的裁点 = 音频真实时长 + TAIL_PAD(0.15)，再落关键帧边界；
    自己算会差 0.04~0.19s，所以这里直接跑一遍单段合并取真实长度。
    """
    base = studio.ep_dir(ep)
    vids = sorted([p for p in (base / "videos").glob(f"{shot_id}_{vid}.*")
                   if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")])
    if not vids:
        raise RuntimeError(f"找不到 {shot_id}_{vid} 的视频")
    tmpdir = base / "videos" / ".relay_tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    out = tmpdir / f"vis_{shot_id}_{vid}.mp4"
    limit = studio._shot_audio_sec(base, shot_id)
    CC.concat([vids[-1]], out, quiet=True, limits=[limit], stats={})
    return probe_dur(out), out


def main():
    ap = argparse.ArgumentParser(description="接力模式：尾帧接首帧（单线程）")
    ap.add_argument("--client", required=True)
    ap.add_argument("--episode", required=True)
    ap.add_argument("--from", dest="start", default="s2", help="从哪段开始接力（默认 s2）")
    ap.add_argument("--only", default="", help="只跑这些段（逗号分隔），不做连锁")
    ap.add_argument("--blend", type=float, default=0.0,
                        help="⚠️ 不推荐：合并后交叉淡化秒数。默认 0=硬切"
                             "（2026-11-17 用户定：接缝一律硬切，不做叠化）")
    ap.add_argument("--color", action="store_true", help="合并后做时间窗校色")
    ap.add_argument("--no-render", action="store_true", help="只算尾帧、不提交")
    ap.add_argument("--force", action="store_true", help="已有出片也重渲")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划")
    ap.add_argument("--vids", default="",
                    help="锁定各段用哪个版本，如 s1=v1,s2=v3；不给则以「最近一次合并记录」为准")
    ap.add_argument("--no-ref-color", action="store_true",
                    help="关掉「首帧色彩归一化」。默认**开**：取到末帧后先把它拉回原始形象图的"
                         "色温/饱和度/明暗，再当下一段首帧 —— 否则偏差会逐代累积"
                         "（2026-11-19 实测 5 段累积到 亮度 −18.7 / R/B −0.099）")
    a = ap.parse_args()

    st = HS.Studio(a.client, HS.find_api_key())
    ep = st.episode(a.episode)
    if not ep:
        sys.exit(f"❌ 找不到期：{a.episode}")
    shots = ep.get("shots") or []
    if len(shots) < 2:
        sys.exit("❌ 少于 2 段，不需要接力")
    ids = [s["id"] for s in shots]
    base = st.ep_dir(a.episode)

    # 🔴 单线程：接力天然串行
    acc_p = client_dir(a.client) / "account.json"
    acc = load_json(acc_p) or {}
    acc["maxConcurrent"] = 1
    save_json(acc_p, acc)
    log("⚠ 接力模式：并发已压到 1（串行），n 段就是 n 次排队 —— 这是模式本身的代价")

    only = [x.strip() for x in a.only.split(",") if x.strip()]
    todo = only if only else [i for i in ids if i >= a.start or i == ids[0]]
    if not only:
        idx = ids.index(a.start) if a.start in ids else 1
        todo = ids[1:] if a.start not in ids else ids[idx:]

    # 🔴 取哪一条视频作为「上一段的尾帧源」——
    #    不能用「最新出的那条」：实验版/探针版会覆盖它（第17期 s1 就有 v1/v2/v3，
    #    成片用的是 v1，最新是 v3）。以**最近一次合并记录**为准，其次 --vids，最后才回落。
    pinned = {}
    for kv in (a.vids or "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            pinned[k.strip()] = v.strip()
    merged_order = ((st.state(a.episode) or {}).get("merge") or {}).get("order") or []
    merged_vid = {it.get("shotId"): it.get("vid") for it in merged_order if it.get("shotId")}

    def latest_done(sid):
        if sid in pinned:
            return pinned[sid]
        # 🔴 2026-11-19 修（实锤：`--force` 重跑出新版本后，s3/s4/合并仍取旧的 v1）：
        #    「以最近一次合并记录为准」这条原意是**防止拿到探针版**，但 `--force` 的语义
        #    恰恰是「我要用刚跑出来的这一版」→ force 时必须忽略旧合并记录，否则重跑白跑。
        if sid in merged_vid and not a.force:
            return merged_vid[sid]
        q = st.queue(a.episode)
        ts = [t for t in q["tasks"].values() if t["shotId"] == sid and t["status"] == "done"]
        if not ts:
            return None
        # 🔴 2026-11-19 修（实锤：重跑后 s3 取到 s2@v1、合并也取了 v1）：
        #    排序只用 finishedAt 会把"刚跑完但 finishedAt 还没落盘（None）"的任务排到**最前**，
        #    于是 ts[-1] 拿到的是旧版本。→ 依次回落 submittedAt / createdAt，二者在提交时就写。
        ts.sort(key=lambda t: (t.get("finishedAt") or t.get("submittedAt")
                               or t.get("createdAt") or "", t.get("vid") or ""))
        log("  ⚠ %s 没有合并记录，回落到最新出片 %s（若成片用的是别的版本，请用 --vids 指定）"
            % (sid, ts[-1]["vid"]))
        return ts[-1]["vid"]

    log("\n计划：")
    for sid in todo:
        prev = ids[ids.index(sid) - 1] if ids.index(sid) > 0 else None
        log("  %-4s ← %s 的首帧 = %s 的成片可见末帧%s"
            % (sid, "上一段", prev or "（原图，首段不需要接力）",
               "（已有出片，会%s）" % ("重渲" if a.force else "复用") if latest_done(sid) else "（待渲染）"))

    for sid in todo:
        i = ids.index(sid)
        shot = shots[i]
        prev = ids[i - 1] if i > 0 else None
        if prev:
            pvid = latest_done(prev)
            if not pvid:
                sys.exit(f"❌ 上一段 {prev} 还没有出片，接力无从取帧 —— 先渲 {prev}")
            vlen, tmpv = visible_len(st, a.episode, prev, pvid)
            t = vlen - 0.04
            frame = base / "assets" / f"接力_{sid}首帧.jpg"
            # 🔴 2026-11-19 修：clone 模式的素材都在**客户级** assets/，期目录里通常没有 assets/，
            #    这里直接写文件会报 "No such file or directory"（ffmpeg: Error muxing a packet）。
            frame.parent.mkdir(parents=True, exist_ok=True)
            extract_frame(tmpv, t, frame)
            # 🔴 2026-11-19（张艳第01期实测）：**接力会逐代漂移** —— 因为每一代的首帧都是
            #    「上一代模型重画过的帧」，它本身已经偏了（实测 5 段累积：亮度 −5.9 → −18.7、
            #    R/B −0.034 → −0.099，越往后越暗越冷）。事后校色只能拉平段间差，回不到原素材。
            #    正解在**源头**：每代取到末帧后，先把它的色温/饱和/明暗归一化回**原始形象图**，
            #    再交给下一段当首帧。这样参考图始终在原素材色域里，误差不累积。
            if not a.no_ref_color:
                ref_img = st._host_image(a.episode)
                if ref_img:
                    tmpn = frame.with_name(frame.stem + "_norm.jpg")
                    try:
                        rr = RC.normalize_frame(str(frame), str(tmpn), ref_img, iters=6)
                        os.replace(tmpn, frame)
                        log("  色彩归一化 → 原素材基准：rgb %s → %s ｜ 饱和 %.1f → %.1f（目标 %.1f）"
                            % (rr["before"]["rgb"], rr["after"]["rgb"],
                               rr["before"]["sat"], rr["after"]["sat"], rr["ref"]["sat"]))
                    except Exception as e:
                        log("  ⚠ 色彩归一化失败（不影响接力，继续用原末帧）：%s" % e)
            log("\n%s ← 取 %s@%s 的可见末帧 %.3fs（成片可见长度 %.3fs）→ %s"
                % (sid, prev, pvid, t, vlen, frame.name))
            shot["image"] = str(frame.relative_to(base).as_posix())
            save_json(base / "episode.json", st.episode(a.episode) | {"shots": shots})
        else:
            log("\n%s 是首段，用期级形象图，不需要接力" % sid)

        if a.dry_run or a.no_render:
            continue
        if latest_done(sid) and not a.force:
            log("  %s 已有出片，跳过（要重渲加 --force）" % sid)
            continue

        added = st.enqueue(a.episode, [sid])
        log("  已入队：%s" % added)
        t0 = time.time()
        while time.time() - t0 < 40 * 60:
            st.tick()
            q = st.queue(a.episode)
            ts = [t2 for t2 in q["tasks"].values() if t2["shotId"] == sid and t2["vid"] == added[0].split("__")[1]]
            sts = [t2["status"] for t2 in ts]
            log("  [%4.1fmin] %s=%s" % ((time.time() - t0) / 60, sid, sts))
            if any(x == "done" for x in sts):
                log("  ✅ %s 完成" % sid)
                break
            if any(x == "failed" for x in sts):
                sys.exit(f"❌ {sid} 渲染失败：{[t2.get('error') for t2 in ts]}")
            time.sleep(20)
        else:
            sys.exit(f"❌ {sid} 超时")

    if a.dry_run or a.no_render:
        log("\n（--dry-run / --no-render：只写了首帧图，没有提交渲染）")
        return

    # 合并
    order = []
    for sid in ids:
        v = latest_done(sid)
        if not v:
            sys.exit(f"❌ {sid} 没有可用出片")
        order.append({"shotId": sid, "vid": v})
    log("\n合并：%s" % order)
    res = st.do_merge(a.episode, order)
    out = base / str(res)
    log("✅ 成片：%s（%.1f MB）" % (out, out.stat().st_size / 1e6))

    if a.blend > 0 or a.color:
        log("\n下一步（可选后处理）：")
        if a.color:
            log("   python tools/color_match.py \"%s\" \"%s\"" % (out, str(out).replace(".mp4", "_校色.mp4")))
        if a.blend > 0:
            log("   接缝按硬切输出。--blend %.2f 已不推荐 → 先跑 tools/seam_check.py "
                "量人像尺寸差，差得大（>15%）就重跑该段" % a.blend)


if __name__ == "__main__":
    main()
