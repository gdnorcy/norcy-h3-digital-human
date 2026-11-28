#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
new_episode.py — 客户初始化 + 期脚手架（NORCY H3 数字人口播版）

一期 = 「一张形象照 + 一段音色 + 一篇口播文案」，走四阶段：
    ① 语音克隆（IndexTTS2）→ ② 切割确认 → ③ 首段验证 → ④ 批量生成 + 合并

用法
----
    # ① 首次接一个客户（**会员信息问一次就记住**）
    python tools/new_episode.py --client NORCY --init --member plus --concurrent 2 --expire 2026-12-31

    # ② 建一期（素材自动收进 assets/，画幅默认按形象照自动判定）
    python tools/new_episode.py --client NORCY --episode 第01期-产品介绍 \\
        --host-img D:/素材/形象.png --voice D:/素材/音色.wav --text-file 口播.txt \\
        --host-desc "三十岁男性，藏青西装" \\
        --host-desc-en "a man in his early thirties wearing a navy suit jacket"

    # 需要情绪参考时（会同时把 emo_alpha 置 1，否则工作流里权重是 0 不生效）
    python tools/new_episode.py ... --emo 情绪.wav --emo-alpha 1

    # ②b 建一期「成品语音」模式（客户自己念好了 / 别处生成好的整条语音，**不走克隆**）
    #     文案可给可不给：不给就用本地语音识别反听出文字（没装识别环境会自动装一次）
    python tools/new_episode.py --client NORCY --episode 第02期-口播 \
        --voice-mode direct --voice D:/素材/我念好的.wav \
        --host-img D:/素材/形象.png

    # ③ 看现有客户与期
    python tools/new_episode.py --list

生成的目录
----------
    clients/<客户>/
      account.json         会员 / 并发 / 到期日
      index.json           历史期索引
      assets/              形象照 / 音色样本 / 情绪参考（全客户共用）
      episodes/<期>/
        episode.json      期主数据（stage / script / voice / tts / cuts / shots）
        audio/            克隆音频 + 切片
        videos/           <镜>_<版本>.mp4 + 成片_vN.mp4
        tasks/            每条提交的 taskspec 快照（排错用）
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import (  # noqa: E402
    DEFAULT_ASPECT, DEFAULT_INSTANCE, DUR_MAX, H3_WORKFLOW_ID, INSTANCE_TYPES, SKILL_DIR,
    VOICE_CLONE, VOICE_DIRECT, VOICE_MODES, client_dir, clients_dir, episode_dir,
    is_direct_voice, load_json, norm_emo_alpha, now_str, pick_aspect_from_image,
    save_json, storage_first_use_hint, storage_status,
    TTS_ENGINE_DEFAULT, TTS_ENGINES, TTS_ENGINE_META, voxcpm2_coverage,
    detect_dialect_hint,
)

TOOLS = Path(__file__).resolve().parent
ASSET_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp",
             ".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg")


def init_client(client, member=None, concurrent=1, expire=None, level="", note=""):
    root = client_dir(client)
    for d in ("assets", "episodes"):
        (root / d).mkdir(parents=True, exist_ok=True)
    acc_p = root / "account.json"
    acc = load_json(acc_p, None)
    if not isinstance(acc, dict):
        acc = {}
    acc.update({
        "client": client,
        "member": member if member is not None else acc.get("member"),
        "memberLevel": level or acc.get("memberLevel") or "",
        "maxConcurrent": max(1, int(concurrent or acc.get("maxConcurrent") or 1)),
        "expireDate": expire or acc.get("expireDate"),
        "askedAt": now_str(),
        "lastConcurrencyFail": acc.get("lastConcurrencyFail"),
        "note": note or acc.get("note") or "",
    })
    save_json(acc_p, acc)
    idx_p = root / "index.json"
    if not idx_p.exists():
        save_json(idx_p, {"client": client, "episodes": []})
    print(f"✅ 客户已初始化：{root}")
    print(f"   会员：{'是' if acc['member'] else ('否' if acc['member'] is False else '未确认')}"
          f"{' · ' + acc['memberLevel'] if acc['memberLevel'] else ''}"
          f" · 并发 {acc['maxConcurrent']}"
          f"{' · 到期 ' + str(acc['expireDate']) if acc['expireDate'] else ''}")
    print(f"   素材放这里：{root / 'assets'}  （形象图 / 音色样本）")
    return acc


def collect_asset(src, assets_dir, client_root):
    """把外部素材收进 clients/<客户>/assets/，返回**相对客户目录**的路径。

    · 已经在客户目录里的文件不复制（直接用）
    · 同名不同内容 → 自动加序号，绝不覆盖已有素材（以免串了别人的形象）
    """
    if not src:
        return None
    p = Path(src)
    if not p.exists():
        raise SystemExit(f"❌ 素材不存在：{src}")
    root = Path(client_root)
    try:                                     # 已在客户目录里 → 直接用相对路径
        return p.resolve().relative_to(root.resolve()).as_posix()
    except Exception:                        # noqa: BLE001
        pass
    if p.suffix.lower() not in ASSET_EXT:
        raise SystemExit(f"❌ 不认的素材后缀：{p.suffix}（支持 {'/'.join(ASSET_EXT)}）")
    dst = Path(assets_dir) / p.name
    n = 1
    while dst.exists() and dst.read_bytes() != p.read_bytes():
        dst = Path(assets_dir) / f"{p.stem}_{n}{p.suffix}"
        n += 1
    if not dst.exists():
        shutil.copy2(p, dst)
    return dst.resolve().relative_to(root.resolve()).as_posix()


def _prepare_direct(ed, ep, text, allow_install=False, cb=None):
    """成品语音模式：反听（需要时）+ 切割方案 → 写回 ep（**不落盘**，由调用方决定）。

    `allow_install=False` 是**建期时的默认姿势**：建期命令不该卡十几分钟去装识别环境。
    识别环境不存在时这里会干净地失败并返回人话提示，交给看板的「▶ 开始切割」按钮
    （那条路 `allow_install=True`，会自动装）。看板侧同一套逻辑见 `h3_studio.prepare_direct`。
    """
    import direct_voice as DV
    speech = ep.get("speech") or {}
    rel = str(speech.get("file") or "")
    audio = str((Path(ed) / rel).resolve()) if rel else ""
    wd = Path(ed) / "audio"
    r = DV.prepare(audio, text=text or "", max_seg=float(ep.get("maxSegSec") or DUR_MAX),
                   work_dir=str(wd), allow_install=allow_install, cb=cb)
    t = ep.setdefault("tts", {})
    sp = ep.get("speech")
    if not isinstance(sp, dict):                 # 兼容手工改过 episode.json 的情况
        sp = ep["speech"] = {}
    if r.get("ok"):
        dur = round(float(r.get("duration") or 0), 3)
        ep["script"] = r["text"]
        ep["cuts"] = {"confirmed": False, "plan": r["plan"], "plannedAt": now_str()}
        ep["audio"] = {"mode": "full_track", "file": rel, "duration": dur}
        ep["stage"] = "cuts"
        t.update({"status": "done", "source": "upload", "kind": "user_voice",
                  "file": rel, "duration": dur, "error": None, "finishedAt": now_str()})
        sp.update({"source": "upload", "file": rel, "textSource": r.get("textSource"),
                   "text": r.get("text"), "asr": r.get("asr"),
                   "duration": dur, "preparedAt": now_str()})
    else:
        t.update({"status": "failed", "source": "upload", "kind": "user_voice",
                  "file": rel, "error": r.get("error"), "finishedAt": now_str()})
    return ep, r


def new_episode(client, episode, args):
    root = client_dir(client)
    if not (root / "account.json").exists():
        init_client(client, member=None, concurrent=1)
    ed = episode_dir(client, episode)
    for d in ("", "videos", "audio", "tasks"):
        (ed / d).mkdir(parents=True, exist_ok=True)
    ep_p = ed / "episode.json"
    if ep_p.exists() and not args.force:
        print(f"ℹ 该期已存在，未覆盖：{ep_p}")
        print("   要重建这一期（保留已生成的视频，只重置主数据）加 --force")
        return 0

    assets = root / "assets"
    assets.mkdir(parents=True, exist_ok=True)

    text = args.text
    if not text and args.text_file:
        text = Path(args.text_file).read_text(encoding="utf-8")
    text = (text or "").strip()

    # ---- 语音来源模式（2026-09-23 新增）----
    #   clone  用户给的是**音色样本** → 云端克隆出整条语音（默认，行为与旧版逐字一致）
    #   direct 用户给的是**成品语音**（他自己念好的整条）→ 不走克隆，直接反听/切割
    vmode = str(getattr(args, "voice_mode", "") or VOICE_CLONE).strip().lower()
    if vmode not in VOICE_MODES:
        raise SystemExit(f"❌ --voice-mode 只能是 {' / '.join(VOICE_MODES)}，给的是：{vmode}")
    direct = vmode == VOICE_DIRECT

    host = collect_asset(args.host_img, assets, root)
    if direct:
        # 成品语音是**这一期独有**的素材 → 收进期目录（不跨期复用，免得串了别人的声音）
        own = ed / "assets"
        own.mkdir(parents=True, exist_ok=True)
        speech_rel = collect_asset(args.voice, own, ed)      # 相对**期目录**
        if not speech_rel:
            raise SystemExit("❌ 成品语音模式必须用 --voice 给出「你自己念好的整条语音」"
                             "（它不是音色样本，是要直接用的那一条）")
        timbre, emo = None, None
    else:
        speech_rel = None
        timbre = collect_asset(args.voice, assets, root)
        emo = collect_asset(args.emo, assets, root) if args.emo else None

    # 画幅：默认按形象照自动判定（用户 2026-09-17 定）
    aspect = args.aspect
    if str(aspect).lower() in ("auto", ""):
        if host:
            aspect, how = pick_aspect_from_image(str(root / host))
            print(f"📐 画幅自动判定：{how}")
        else:
            aspect = DEFAULT_ASPECT
            print(f"📐 没给形象照 → 画幅回落 {aspect}")

    max_seg = float(args.max_seg or DUR_MAX)
    # direct 模式下 `tts` 不是"克隆任务"，而是"这一期的音轨从哪来"——
    # 复用同一个字段是**故意的**：replan / confirm_cuts / _abs 全都读 tts.file，
    # 换一个字段名等于把这几个地方全部改一遍（改得越多越容易漏）。
    tts0 = ({"status": None, "source": "upload", "kind": "user_voice",
             "file": speech_rel, "duration": None}
            if direct else {"status": None})
    ep = {
        "client": client, "episode": episode, "episodeId": episode,
        "createdAt": now_str(),
        "stage": "tts",                      # 四阶段状态机起点
        "voiceMode": vmode,                  # ★ clone（音色样本）/ direct（成品语音）
        # ★ 2026-10-29：语音引擎。indextts2 = 普通话 + 情绪参考（默认，老期缺字段也按它解释）；
        #   voxcpm2 = 方言 / 多语种（四川话、粤语、湖南话等）。两条流节点完全不同，别混。
        "ttsEngine": (getattr(args, "tts_engine", "") or TTS_ENGINE_DEFAULT),
        # 引擎 B 的两个可选项：只在显式给了才写，不给就不进 episode（避免"看起来改了其实没改"）
        # 方言/语种只做**记录 + 覆盖核对**，不参与参数注入：
        # 官方口径是"不用打语言标签，写对应文字的文案即可"，我们不去猜 control_instruction 的格式。
        **({"ttsDialect": getattr(args, "tts_dialect", "")}
           if getattr(args, "tts_dialect", "") else {}),
        **({"ttsLora": getattr(args, "tts_lora", "")}
           if getattr(args, "tts_lora", "") else {}),
        **({"ttsInstruction": getattr(args, "tts_instruction", "")}
           if getattr(args, "tts_instruction", "") else {}),
        **({"ttsIsolateAccent": True}
           if getattr(args, "isolate_accent", False) else {}),
        "script": text,
        "aspectRatio": aspect,
        "maxSegSec": max_seg,
        "instanceType": args.instance,
        "workflowId": H3_WORKFLOW_ID,
        "hostDesc": args.host_desc, "hostDescEn": args.host_desc_en,
        # ★ 2026-10-10：环境/背景描述（用 getattr 兜底 —— 测试里的假 args 不一定有这两项）。
        #   🔴 只写形象图上**真实可见**的元素；人物被裁掉、看不到的部位不要臆测其在做什么。
        "envDescCn": (getattr(args, "env_desc", "") or ""),
        "envDescEn": (getattr(args, "env_desc_en", "") or ""),
        "posture": args.posture or "",
        "images": {"host": host},
        # ★ 用 norm_emo_alpha 收，**禁止 int()** —— int(0.7)=0 会静默吃掉权重，情绪参考白给
        "voice": {"timbre": timbre, "emo": emo, "emoAlpha": norm_emo_alpha(args.emo_alpha)},
        # direct 模式专有：这次语音的来路与文本来源（用户给的 / 本地反听的）
        "speech": ({"source": "upload", "file": speech_rel,
                    "textSource": ("user" if text else ""), "asr": None,
                    "preparedAt": None} if direct else None),
        "audioMode": "full_track",
        # ★ 提示词来源闸：false = 必须有 agent 手写的 shot.promptEn 才允许提交
        #   （模板回退会让成片质量悄悄降级，所以默认不放行）
        #   用 getattr 兜底：测试里的假 args 对象不一定有这一项
        "allowTemplatePrompt": bool(getattr(args, "allow_template_prompt", False)),
        "audio": {"mode": "full_track", "file": None, "duration": None, "segClips": []},
        "tts": tts0,
        "cuts": {"confirmed": False, "plan": None},
        "shots": [],
        "plan": {"shotCount": 0},
    }
    save_json(ep_p, ep)
    print(f"✅ 已建期：{ep_p}")
    print(f"   形象照：{host or '⚠ 没给'}")
    if direct:
        print(f"   语音来源：**成品语音**（不走语音克隆）→ {speech_rel}")
        print(f"   文字来源：{'你给的文案（会用语音识别校对切点）' if text else '待本地反听'}")
    else:
        print(f"   音色样本：{timbre or '⚠ 没给'}"
              + (f" · 情绪参考 {emo}（权重 {ep['voice']['emoAlpha']}）" if emo else ""))
        eng = ep["ttsEngine"]
        print(f"   语音引擎：{eng}（{TTS_ENGINE_META[eng]['label']}）")
        if ep.get("ttsIsolateAccent"):
            print("   口音来源：**隔离模式**（ultimate_clone=false）—— 音色锁住、口音交给文本")
        if eng != TTS_ENGINE_DEFAULT and emo:
            print(f"   ⚠ 引擎 {eng} **没有情绪参考这一路** → 传的 --emo 会被忽略；"
                  f"要情绪参考请改用 --tts-engine indextts2")
        dia = getattr(args, "tts_dialect", "") or ""
        if dia:
            cov = voxcpm2_coverage(dia)
            mark = {"dialect": "✅", "language": "✅", "unsupported": "⚠️", "unknown": "❓"}[cov["kind"]]
            print(f"   方言核对：{mark} {cov['message']}")
            if cov["kind"] == "unsupported" and eng == TTS_ENGINE_DEFAULT:
                print(f"   ⚠ 客户要的是 {dia}，但当前引擎是 {eng}（普通话）—— "
                      f"方言稿请改用 --tts-engine voxcpm2")
        print(f"   文案：{len(text)} 字" + ("" if text else "  ⚠ 没给，语音克隆会失败"))
        # 🔴 兜底提示（只提示、绝不自动改引擎）：防「agent 忘了问 + 客户没说 + 文案是方言」→ 静默走普通话
        if text and not getattr(args, "no_dialect_hint", False):
            h = detect_dialect_hint(text)
            if h["hit"]:
                if eng == TTS_ENGINE_DEFAULT:
                    print(f"   ⚠ 方言提示：{h['message']}")
                elif not dia:
                    print(f"   ℹ 已选方言引擎，但没给 --tts-dialect —— "
                          f"{h['message'].split('。')[0]}；补上可核对官方覆盖清单")
    print(f"   画幅：{aspect} · 档位：{args.instance}")

    if direct:
        # 建期顺手把切割方案算出来：有文案 → 秒级；没文案但有识别环境 → 约 1 分钟；
        # 都没有 → 干净失败并提示走看板（那条路会自动装环境，见 _prepare_direct 的说明）
        ep, r = _prepare_direct(ed, ep, text, allow_install=False)
        save_json(ep_p, ep)
        if r.get("ok"):
            print(f"   ✂ 切割方案已就绪：{r['duration']:.2f}s → {len(r['plan']['segments'])} 段"
                  + ("（⚠ 有硬切，需人工确认）" if r["plan"].get("hardCut") else ""))
            for n in (r.get("notes") or []):
                print("      " + n)
        else:
            print(f"   ⚠ 切割方案还没算出来：{r.get('error')}")
            print("      → 在看板上点「▶ 开始切割」即可（缺识别环境时会自动装，一次性）")

    print("   下一步：拉起看板 → "
          + ("点「▶ 开始切割」→ 确认切割方案 → 首段验证 → 批量"
             if direct else "点「▶ 生成语音」→ 出切割方案 → 确认 → 首段验证 → 批量"))

    # 登记到历史索引
    idx_p = root / "index.json"
    idx = load_json(idx_p, {"client": client, "episodes": []})
    item = {"episode": episode, "createdAt": ep["createdAt"][:16],
            "shotCount": 0, "doneCount": 0, "updatedAt": now_str()}
    idx["episodes"] = [x for x in idx.get("episodes", []) if x.get("episode") != episode]
    idx["episodes"].insert(0, item)
    save_json(idx_p, idx)
    print(f"   历史索引已更新（共 {len(idx['episodes'])} 期）")
    return 0


def list_all():
    # 🔴 走 clients_dir()（2026-09-24 修）：数据目录是**可配置**的（`set_storage.py`，
    #    客户常挪到 D 盘）。写死 `SKILL_DIR / "clients"` 的话，数据一挪走这里就打印
    #    「（还没有任何客户）」—— 客户明明有客户、有片子，看起来像包坏了。
    base = clients_dir()
    if not base.is_dir():
        print("（还没有任何客户）")
        return 0
    n = 0
    for c in sorted(base.iterdir()):
        if not c.is_dir() or c.name.startswith(("_", ".")):
            continue
        n += 1
        acc = load_json(c / "account.json", {}) or {}
        print(f"👤 {c.name}"
              f"  · 会员 {'是' if acc.get('member') else ('否' if acc.get('member') is False else '未确认')}"
              f"{' ' + str(acc.get('memberLevel')) if acc.get('memberLevel') else ''}"
              f" · 并发 {acc.get('maxConcurrent', 1)}"
              f"{' · 到期 ' + str(acc.get('expireDate')) if acc.get('expireDate') else ''}")
        eps = c / "episodes"
        if eps.is_dir():
            for e in sorted(eps.iterdir()):
                if not e.is_dir():
                    continue
                # ⑥ 幽灵期过滤（2026-09-24 修）：**只认有 episode.json 的目录**。
                #    空目录 / 拷了一半的残留目录没有主数据，列出来就是个「📺 某期 · 0 段」
                #    幽灵条目 —— 客户会以为"那一期坏了"。口径与 `Studio.episodes()` 一致。
                #    ⚠️ shots 为空但**有** episode.json 的期是**合法**的（还没切割），照样列。
                if not (e / "episode.json").exists():
                    continue
                ep = load_json(e / "episode.json", {}) or {}
                shots = ep.get("shots") or []
                st = load_json(e / "state.json", {}) or {}
                ver = [(s.get("id"), v.get("vid"), v.get("status"))
                       for s in (st.get("shots") or []) for v in (s.get("versions") or [])]
                done = sum(1 for _, _, s2 in ver if s2 == "done")
                run = sum(1 for _, _, s2 in ver if s2 in ("queued", "submitted", "running"))
                fail = sum(1 for _, _, s2 in ver if s2 in ("failed", "blocked"))
                _st = ep.get("stage") or "tts"
                stage = ("①准备语音" if (_st == "tts" and is_direct_voice(ep))
                         else {"tts": "①生成语音", "cuts": "②待确认切割",
                               "first": "③首段验证", "h3": "④批量生成",
                               "done": "✅完成"}.get(_st, _st))
                print(f"    📺 {e.name}  · {len(shots)} 段 · ✅{done} ⏳{run} ❌{fail} · {stage}")
    if n == 0:
        print("（还没有任何客户）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="客户初始化 / 期目录脚手架")
    ap.add_argument("--client", default="", help="客户名")
    ap.add_argument("--episode", default="", help="期名，如 第02期-新品发布")
    ap.add_argument("--init", action="store_true", help="初始化客户（建目录 + account.json）")
    ap.add_argument("--list", action="store_true", help="列出所有客户与期")
    ap.add_argument("--member", choices=["plus", "ultra", "no"], default=None,
                    help="会员档位：plus / ultra / no（未开通）")
    ap.add_argument("--concurrent", type=int, default=1, help="支持并发数（默认 1 = 一条一条跑）")
    ap.add_argument("--expire", default=None, help="会员到期日 YYYY-MM-DD（临期 5 天会提醒）")
    ap.add_argument("--note", default="", help="备注")
    ap.add_argument("--text", default="", help="口播文案（直接给）")
    ap.add_argument("--text-file", default="", help="口播文案文件（UTF-8）")
    ap.add_argument("--host-img", default="", help="形象照路径（会被收进 assets/）")
    ap.add_argument("--host-desc", default="", help="主播外观（中文，给 agent 看）")
    ap.add_argument("--host-desc-en", default="", help="主播外观（英文，写进 prompt）")
    # ★ 2026-10-10 新增：环境描述在**建期**就要收。之前没有这个入口，环境描述只能事后手补，
    #   一补就很容易从别的期抄 —— 第11期实锤：抄来的 `envDescCn` 里带着「悬臂支架上的黑色话筒」，
    #   而当期形象图左边缘只有书架和台灯 → 模型会凭空把话筒造进画面，反而与原图不一致。
    #   🔴 传值前必须**对着当期形象图**写（把图裁开放大逐块看），禁止复制别的期。
    ap.add_argument("--env-desc", default="",
                    help="环境描述（中文）：必须对着当期形象图写，禁止跨期复制；只写图上真实可见的元素")
    ap.add_argument("--env-desc-en", default="", help="环境描述（英文，写进 prompt）")
    ap.add_argument("--posture", default="", help="坐姿开关：seated = 形象照里主播是坐着的")
    ap.add_argument("--voice-mode", default=VOICE_CLONE, choices=list(VOICE_MODES),
                    help="语音来源：clone=用户给的是**音色样本**，云端克隆出整条语音（默认）；"
                         "direct=用户给的是**念好的整条语音**，不走克隆、直接切割")
    ap.add_argument("--voice", default="",
                    help="clone 模式：音色样本（10~20s 最佳）；direct 模式：念好的整条语音")
    ap.add_argument("--emo", default="", help="情绪参考音频（可选；仅 indextts2 引擎，给了要配 --emo-alpha 1）")
    ap.add_argument("--emo-alpha", type=float, default=0,
                    help="情绪参考权重：0=不参考 / 1=参考（默认 0）")
    ap.add_argument("--tts-engine", default=TTS_ENGINE_DEFAULT, choices=list(TTS_ENGINES),
                    help="语音克隆引擎：indextts2（默认，普通话+情绪参考）/ "
                         "voxcpm2（方言与多语种：四川话、粤语、湖南话等）")
    ap.add_argument("--no-dialect-hint", action="store_true",
                    help="关掉「文案看起来像方言」的提示（默认开；提示只打印，绝不自动改引擎）")
    ap.add_argument("--tts-dialect", default="",
                    help="[仅 voxcpm2] 客户要的方言/语种（四川话 / 粤语 / 湖南话 / 日语…）——"
                         "会当场核对官方覆盖清单，不支持的会明确告警（不拦建期）")
    ap.add_argument("--tts-lora", default="",
                    help="[仅 voxcpm2] 方言/音色 LoRA 文件名（覆盖 node61.lora_name；不给沿用工作流自带值）")
    ap.add_argument("--tts-instruction", default="",
                    help="[仅 voxcpm2] 控制指令（风格/语气提示，写入 node60.control_instruction）")
    ap.add_argument("--isolate-accent", action="store_true",
                    help="[仅 voxcpm2] 隔离模式：node60 ultimate_clone=false —— "
                         "音色锁住、口音交给文本。一个人说多种语言/方言时用，"
                         "不必为每种方言单独录音色样本；代价是语速变快、偶发吐静音")
    ap.add_argument("--max-seg", type=float, default=DUR_MAX, help=f"单段时长上限（默认 {DUR_MAX:g}s，2026-11-25 实测的 plus 可用上限）")
    ap.add_argument("--aspect", default="auto",
                    help="画幅：auto（默认，按形象照自动判定）/ 9:16 / 16:9 / 3:4 …")
    ap.add_argument("--instance", default=DEFAULT_INSTANCE, choices=list(INSTANCE_TYPES))
    ap.add_argument("--allow-template-prompt", action="store_true",
                    help="允许在【没有 agent 手写提示词】时回退内置模板（默认禁止，会拦提交）")
    ap.add_argument("--force", action="store_true", help="该期已存在时重建主数据（视频不动）")
    args = ap.parse_args()

    # 🔴 首次使用提示（2026-09-22 新增）：建客户/建期是用户第一次必然经过的入口，
    #    在这里把「数据放哪个盘」摆到 agent 面前，避免 1 GB+ 的客户数据默认堆在系统盘。
    hint = storage_first_use_hint()
    if hint:
        st = storage_status()
        print("=" * 68)
        print(hint)
        print(f"   （当前存放位置：{st['dir']}）")
        print("=" * 68)

    if args.list:
        return list_all()

    if not args.client:
        print("[ERROR] 缺 --client（或用 --list 看现有客户）", file=sys.stderr)
        return 1

    member = None if args.member is None else (args.member != "no")
    if args.init:
        init_client(args.client, member=member, concurrent=args.concurrent,
                    expire=args.expire, level="" if args.member in (None, "no") else args.member,
                    note=args.note)
        if not args.episode:
            return 0

    if args.episode:
        return new_episode(args.client, args.episode, args)

    if not args.init:
        print("[ERROR] 要做什么？--init（建客户）/ --episode X（建期）/ --list", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
