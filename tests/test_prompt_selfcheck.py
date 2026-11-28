#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_prompt_selfcheck.py — build_prompt 六段式 + 机械自检 正负向测试（单图槽范式）

正向：单图槽 episode（形象照 + 每段克隆音频切片）→ 必须 **exit 0 + 自检全过**
负向：逐个制造真实会犯的错 → 必须被 **对应那一条** 拦下（不是"随便报个错"就算过）

负向用例（每一条都对应一个真实踩过的坑）：
  ① shot.cameraEn 写运镜词        → 固定机位范式不允许设计运镜
  ② 运镜词用动词变位（zooming / tilts down）→ 必须也被拦（字面量匹配曾漏网）
  ③ 词内字母组合（company / panel / expanded）→ **不能**误报运镜
  ④ 形象照被删                    → 素材文件不存在（提交必失败）
  ⑤ images.host 留空              → 图槽 node36 为空
  ⑥ 口播文案带阿拉伯数字          → 只该 WARN，**不能** FAIL
  ⑦ 单段超上限音频                → 超 MiniMax-H3 单次生成上限（默认 20s）
  ⑧ duration 与音频真实时长不符   → **本版最关键的防线**（填错会截断尾音 / 留空档）
  ⑨ prompt 里出现 voice clone     → 本版音频是 1:1 复用，写成克隆会导致口型对不上
  ⑩ hostDescEn 漏填               → 中文渗进英文 prompt

2026-09-18 首跑实锤后新增（引号 = 字幕元凶 / 环境 = 防背景漂移）：
  ⑪ `<d>` 台词带中文引号          → 提交前**自动剥掉**（只 WARN，不阻塞）
                                    且剥离**只删引号不删字**（逐字仍等于 line）
  ⑫ 手改 JSON 绕过写入脚本        → prompt 仍带引号时 **FAIL 拦下**
  ⑬ 环境锚点                      → 没填 envDescEn 也要有通用兜底锚点（不能只有"见图"）；
                                    填了就用本期的；锚点里不许出现引号
  ⑭ write_prompts 写盘路径        → 入库前自动剥引号，存档永远干净

2026-09-19 用户实测后新增（画面一致性锁 = 防段间色彩偏移）：
  ⑮ 模板自带三条锁句              → 色彩一致 / 首末帧构图全等 / 机位距离恒定；
                                    `<Picture 1>` 参考范围列全（含 camera position 等）
  ⑯ agent 手写 prompt 漏掉锁句    → 只 WARN（不 FAIL、不误拦真提交）；模板原文不告警

自包含：临时造 clients/_tPrompt测试/（真 PNG + 真 WAV），跑完删干净。不联网、不花钱。

用法：python tests/test_prompt_selfcheck.py
"""
import array
import copy
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import wave
import zlib
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
BUILD = SKILL / "tools" / "build_prompt.py"
CLIENT = "_tPrompt测试"
EP = "第01期-测试"

sys.path.insert(0, str(Path(__file__).resolve().parent))   # 为了 import _env
import _env as _tenv                                          # noqa: E402
_tenv.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
sys.path.insert(0, str(SKILL / "tools"))
import h3_common  # noqa: E402

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


def write_png(path, w=900, h=1200, rgb=(200, 200, 200)):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw))
                     + chunk(b"IEND", b""))


def write_wav(path, seconds, rate=16000, silent=False):
    """默认写**有声** wav —— 静音 wav 在时长校验上没差别，但更像真实产物"""
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(rate * seconds)
    a = array.array("h", [0] * n if silent
                    else [int(8000 * math.sin(k * 0.37)) for k in range(n)])
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(a.tobytes())


def setup():
    root = h3_common.client_dir(CLIENT)
    if root.exists():
        shutil.rmtree(root)
    d = h3_common.episode_dir(CLIENT, EP)
    assets, audio = root / "assets", d / "audio"
    for p in (assets, audio, d / "videos", d / "tasks"):
        p.mkdir(parents=True, exist_ok=True)
    write_png(assets / "host.png")
    lines = ["大家好，欢迎来到本期节目。", "今天我们来聊一个很实用的话题。",
             "好，本期就到这里，我们下期再见。"]
    durs = [5.0, 6.5, 4.5]
    shots, clips = [], []
    for i, (ln, du) in enumerate(zip(lines, durs), 1):
        f = audio / f"s{i}.wav"
        write_wav(f, du)
        shots.append({"id": f"s{i}", "label": f"镜{i}", "line": ln,
                      "durationSec": round(du, 3), "syllables": h3_common.syllables(ln),
                      "audioFile": str(f.as_posix())})
        clips.append({"segment": f"s{i}", "file": str(f.as_posix()),
                      "start": 0, "end": du, "duration": round(du, 3)})
    e = {
        "client": CLIENT, "episode": EP, "episodeId": EP,
        "stage": "h3",
        "script": "".join(lines),
        "aspectRatio": h3_common.pick_aspect_from_image(str(assets / "host.png"))[0],
        "instanceType": "plus",
        "workflowId": h3_common.H3_WORKFLOW_ID,
        "hostDesc": "三十岁出头的男性，短发，藏青西装",
        "hostDescEn": "a man in his early thirties with neat short black hair, "
                      "wearing a navy suit jacket",
        # ★ 2026-10-05：`build_prompt()` 现在按 `promptLang` 分派，**默认中文**。
        #   本套件从头到尾测的是**英文模板（官方 Ref2VA 口径）**，所以显式声明 en ——
        #   不写这一行，下面所有「模板自带 XX 句」的断言都会因为拿到中文稿而假失败。
        #   中文路径由本文件末段的「中文模板」一组单独覆盖。
        "promptLang": "en",
        "images": {"host": "assets/host.png"},
        "voice": {"timbre": "assets/voice.wav", "emo": None, "emoAlpha": 0},
        "audioMode": "full_track",
        "audio": {"mode": "full_track", "file": str((audio / "clone.wav").as_posix()),
                  "duration": sum(durs), "segClips": clips},
        "tts": {"status": "done"},
        "cuts": {"confirmed": True},
        # ★ 本套件专门测**内置模板生成器**（promptEn 是空的），所以必须显式开启模板回退；
        #   否则会被「提示词来源闸」拦下（那是 test_prompt_gate.py 的职责）。
        "allowTemplatePrompt": True,
        "shots": shots,
    }
    return root, d, e


def run(e, d, quiet=True):
    ep_path = d / "episode.json"
    h3_common.save_json(ep_path, e)
    cmd = [PY, str(BUILD), str(ep_path), "--dry-run"]
    if quiet:
        cmd.append("--quiet")
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


root, EPDIR, base = setup()
print("测试客户：clients/%s/  （%d 段 + 真 PNG / 真 WAV 占位素材）"
      % (CLIENT, len(base["shots"])))

try:
    # ---------------- 正向 ----------------
    print("\n--- 正向：单图槽 episode 必须全过 ---")
    rc, out = run(base, EPDIR, quiet=False)      # 不带 --quiet 才能看到节点绑定与画幅
    chk("退出码 0", rc == 0, "rc=%d" % rc)
    chk("自检全过", "自检全过" in out, out.strip().splitlines()[-1][:90] if out else "")
    chk("图槽 node 36（形象照）已绑定", "[ 36] image" in out, "见节点绑定输出")
    chk("音频槽 node 34（本段音轨）已绑定", "[ 34] audio" in out, "")
    n_shots = len(base["shots"])
    chk("每段只绑 2 个素材槽（单图槽范式）",
        out.count("] image") == n_shots and out.count("] audio") == n_shots,
        "image×%d audio×%d（%d 段）" % (out.count("] image"), out.count("] audio"), n_shots))
    chk("dry-run 不写盘", not (EPDIR / "prompts.json").exists())
    chk("画幅是枚举全值", base["aspectRatio"] in h3_common.ASPECT_ENUM, base["aspectRatio"])
    chk("prompt 无 <Picture 2>（单图槽范式）", "<Picture 2>" not in out, "")

    # ---------------- 负向 ----------------
    print("\n--- 负向：每条错都必须被对应防线拦下 ---")

    def neg(name, mutate, expect_kw, expect_fail=True):
        e = copy.deepcopy(base)
        mutate(e)
        rc, out = run(e, EPDIR)
        hit = expect_kw in out
        good = (rc == 1 and hit) if expect_fail else (rc == 0 and hit)
        chk(name, good, "rc=%d 命中%s=%s" % (rc, expect_kw, hit))

    neg("① 机位写运镜词 → 被拦",
        lambda e: e["shots"][0].__setitem__("cameraEn", "The camera slowly pans around him."),
        "运镜词")

    neg("② 运镜词变位（zooming / tilts down）→ 被拦",
        lambda e: e["shots"][0].__setitem__(
            "cameraEn", "The camera is zooming in while it tilts down slowly."),
        "运镜词")

    neg("③ 词内字母不误伤（company / panel / expanded）→ 不该报错",
        lambda e: e["shots"][0].__setitem__(
            "cameraEn", "The camera is locked off on a fixed tripod and held completely steady. "
                        "The company expanded into a new office; a wall panel is part of the room."),
        "自检全过", expect_fail=False)

    neg("④ 形象照不存在 → 素材检查被拦",
        lambda e: e["images"].__setitem__("host", "assets/没有这张图.png"),
        "素材文件不存在")

    neg("⑤ images.host 留空 → 图槽 node36 必满被拦",
        lambda e: e["images"].__setitem__("host", ""),
        "图槽 node36")

    neg("⑥ 口播带阿拉伯数字 → 只 WARN 不 FAIL",
        lambda e: e["shots"][0].__setitem__("line", "我们今年服务了98万客户。"),
        "阿拉伯数字", expect_fail=False)

    # ⑦ 超上限：音频本身就够长（本版时长由音频决定，所以要把音频也造长）
    def long_audio(e):
        f = Path(e["shots"][0]["audioFile"])
        write_wav(f, 24.0)
        e["shots"][0]["durationSec"] = 24.0
    neg("⑦ 单段音频 24s → 超模型上限被拦", long_audio, "超单次生成上限")

    # ⑧ ★ 本版最关键的防线
    neg("⑧ duration 比音频真实时长多 3s → 被拦",
        lambda e: e["shots"][0].__setitem__("durationSec", 8.0),
        "与音频真实时长")

    neg("⑧b duration 比音频真实时长短 2s → 也要被拦",
        lambda e: e["shots"][0].__setitem__("durationSec", 3.0),
        "与音频真实时长")

    # ⑨ prompt 里出现 voice clone（agent 手写时可能写错）
    def clone_prompt(e):
        sys.path.insert(0, str(SKILL / "tools"))
        import build_prompt as BP
        p = BP.build_prompt(e, e["shots"][0], "full_track", 1)
        e["shots"][0]["promptEn"] = p.replace("fully_copy", "a voice clone of <Audio 1>")
    neg("⑨ prompt 写成 voice clone → 被拦（本版是 1:1 复用）", clone_prompt, "voice clone")

    def no_en_desc(e):
        e["hostDescEn"] = ""
        e["hostDesc"] = "一个穿藏青色西装的男人"
    neg("⑩ hostDescEn 漏填 → 中文渗入英文 prompt 被拦", no_en_desc, "混入中文")

    # ---------------- 引号（字幕元凶）· 2026-09-18 实跑实锤新增 ----------------
    # 实锤：6 个成片里唯一出现「烧进画面的字幕」的那一镜（s2_v1），其 <d> 台词恰好是
    # 唯一带中文引号的 —— 画面里的字幕就是 <d> 原文按标点切块渲染的。
    # ⇒ 结论：引号一律剥掉（含 <d> 内部）；当天"<d> 豁免"的放宽已收回。
    print("\n--- 引号：字幕元凶（剥掉 + 防手改绕过）---")
    import build_prompt as BP                                          # noqa: E402

    Q_LINE = "它说，做\u201c我和 AI 到底谁是牛马？\u201d 然后把脚本写出来让我看"
    # ⚠️ 负向用例 ⑦ 把 s1.wav 覆写成 18s 了（同目录复用），这里必须还原成 5s，
    #    否则 duration 硬校验会报"与音频真实时长不符" —— 那是 ⑦ 的账，不是引号的账。
    write_wav(Path(base["shots"][0]["audioFile"]), 5.0)
    e = copy.deepcopy(base)
    e["shots"][0]["line"] = Q_LINE
    raw_p = BP.build_prompt(e, e["shots"][0], "full_track", 1)
    clean_p, nq = BP.finalize_prompt(raw_p)
    chk("⑪ 测试素材本身确实带引号（先证明测的是真事）",
        nq > 0 and bool(BP.find_quotes(raw_p)), "存档里 %d 处引号" % nq)
    chk("⑪b finalize 后 prompt 里一个引号都不剩",
        not BP.find_quotes(clean_p), "find_quotes=%r" % (BP.find_quotes(clean_p),))

    def d_block(txt):
        m = __import__("re").search(r"<d>\[Chinese\]\s*(.*?)</d>", txt, __import__("re").S)
        return m.group(1).strip() if m else ""

    chk("⑪c 剥离只删引号、**不删字**（<d> 文案逐字仍等于 line）",
        BP.norm_verbatim(d_block(clean_p)) == BP.norm_verbatim(Q_LINE),
        "剥后 <d> = %r" % d_block(clean_p)[:60])

    nodes_t = BP.build_nodes(e, e["shots"][0], "full_track", EPDIR)
    warn_only = BP.self_check(e, [{"shot": e["shots"][0], "prompt": clean_p,
                                   "nodes": nodes_t, "quotesStripped": nq}], "full_track")
    chk("⑪d 存档带引号但已自动剥 → 只 WARN、不 FAIL（不阻塞提交）",
        not any(l == "FAIL" for l, _ in warn_only)
        and any(l == "WARN" and "引号" in m for l, m in warn_only),
        "levels=%s · FAIL=%s" % ([l for l, _ in warn_only],
                                 [m[:120] for l, m in warn_only if l == "FAIL"]))

    bypass = BP.self_check(e, [{"shot": e["shots"][0], "prompt": raw_p,
                                "nodes": nodes_t}], "full_track")
    chk("⑫ 手改 JSON 绕过写入脚本（prompt 仍带引号）→ **FAIL 拦下**",
        any(l == "FAIL" and "引号" in m for l, m in bypass),
        [m for l, m in bypass if l == "FAIL"][:1])

    # ---------------- 环境锚点：防背景漂移 · 同日实锤新增 ----------------
    # 实锤：同镜重跑两次、提交参数逐字节相同，背景却从暗色影棚漂成明亮白房间
    #       （上部背景灰度 130 vs 形象照 57）。根因是模板里环境只有"见图"这种纯指代。
    print("\n--- 环境锚点：防背景漂移 ---")
    p_default = BP.build_prompt(base, base["shots"][0], "full_track", 1)
    chk("⑬ 没填 envDescEn → 用通用兜底锚点（**不能只有'见图'**）",
        "stays exactly as pictured" in p_default,
        "见 <Subject 2> 行")
    e2 = copy.deepcopy(base)
    e2["envDescEn"] = ("a dark home-office studio with charcoal-black shelving on both sides, "
                       "warm filament lamps and a fully lit neon sign above the host.")
    p_custom = BP.build_prompt(e2, e2["shots"][0], "full_track", 1)
    chk("⑬b 填了 envDescEn → 用本期的写实描述",
        "charcoal-black shelving" in p_custom, "")
    chk("⑬c 锚点不许出现招牌上的文字（会引入引号 → 又踩字幕雷）",
        not BP.find_quotes(p_custom), "find_quotes=%r" % (BP.find_quotes(p_custom),))

    # ---------------- 画面一致性锁：防段间色彩偏移 · 2026-09-19 用户实测新增 ----------------
    # 实锤：多段各自生成后拼成一条，**段与段之间色彩对不上**（色温/饱和度/肤色整体偏移）。
    #       用户把提示词改成「参考范围列全 + 首末帧构图全等 + Maintain consistent image color.」
    #       之后连跑 ~10 条视频，色彩偏移有效解决。
    print("\n--- 画面一致性锁：防段间色彩偏移 ---")
    p_lock = BP.build_prompt(base, base["shots"][0], "full_track", 1)
    chk("⑮ 模板自带「色彩一致」句（段间色彩偏移的正面靶心）",
        "Maintain consistent image color." in p_lock, "见 summary")
    chk("⑮b 模板自带「首帧→末帧构图全等」句",
        "identical to <Picture 1> from the first frame to the last frame" in p_lock, "")
    chk("⑮c 模板自带「机位距离恒定」句",
        "distance between the camera and S1 remains constant" in p_lock, "")
    chk("⑮d <Picture 1> 的参考范围列全（含 camera position / camera angle / subject scale）",
        all(k in p_lock for k in ("strict visual reference", "camera position", "camera angle",
                                  "subject scale")), "")
    chk("⑮e 三条锁句都是正向陈述，没引入运镜词 / 引号",
        not BP.CAM_MOVE_RE.search(p_lock) and not BP.find_quotes(p_lock),
        "cam_move=%r" % ([m.group(0) for m in BP.CAM_MOVE_RE.finditer(p_lock.lower())][:3],))

    # 负向：agent 手写的 prompt 漏掉这三条 → WARN（不 FAIL，不误拦真提交）
    p_no_lock = re.sub(r"The visual composition remains identical to <Picture 1> from the first "
                       r"frame to the last frame\.\s*", "", p_lock)
    p_no_lock = p_no_lock.replace("Maintain consistent image color. ", "")
    p_no_lock = re.sub(r"The distance between the camera and S1 remains constant for the entire "
                       r"clip\.\s*", "", p_no_lock)
    nodes_l = BP.build_nodes(base, base["shots"][0], "full_track", EPDIR)
    msgs_l = BP.self_check(base, [{"shot": base["shots"][0], "prompt": p_no_lock,
                                   "nodes": nodes_l}], "full_track")
    warns_l = [m for lv, m in msgs_l if lv == "WARN" and "画面一致性锁" in m]
    chk("⑯ 漏掉三条锁句 → WARN 提示（且**不 FAIL**）",
        bool(warns_l) and not [m for lv, m in msgs_l if lv == "FAIL"],
        warns_l[:1] or [m[:120] for lv, m in msgs_l if lv == "FAIL"][:1])
    msgs_ok = BP.self_check(base, [{"shot": base["shots"][0], "prompt": p_lock,
                                    "nodes": nodes_l}], "full_track")
    chk("⑯b 模板原文跑自检 → 没有「缺锁」告警",
        not [m for lv, m in msgs_ok if lv == "WARN" and "画面一致性锁" in m],
        [m[:100] for lv, m in msgs_ok if lv == "WARN"][:2])

    # ---- 第 4 条锁：官方 Static Shot（2026-09-26 新增，治"缓慢推拉"）----
    # 实锤：C1 第01期 s2 用老措辞 `locked off … held completely steady`（两句都在！）
    #       照样推了 x1.000→x1.400（+27~33%）；官方词表里"镜头不动"的定义词是 `Static Shot`。
    # ⚠️ 2026-09-28：原断言还要求 "the camera position and the lens remain still" —— 那半句
    #    已随 STATIC_CAM_EN 瘦身删掉（它只是 `Static Shot` 的同义复述，属于"堆叠"）。现在只守
    #    **官方定义词本身**在不在。
    chk("⑯c 模板自带官方 `Static Shot` 句（镜头不动的官方定义词）",
        "holds a Static Shot" in p_lock, "见 detailed_description 的 STATIC_CAM_EN")
    chk("⑯d 模板的机位标准句**不再含 `medium shot`**（中景是景别名，与'照原图景别'打架）",
        "medium shot" not in p_lock, "STATIC_CAM_EN 已改")
    p_noss = re.sub(r"static shot", "STEADY CAMERA", p_lock, flags=re.I)
    nodes_ss = BP.build_nodes(base, base["shots"][0], "full_track", EPDIR)
    msgs_ss = BP.self_check(base, [{"shot": base["shots"][0], "prompt": p_noss,
                                    "nodes": nodes_ss}], "full_track")
    chk("⑯e 抹掉 Static Shot → WARN 点名（且**不 FAIL**，只提示不误拦）",
        any(lv == "WARN" and "Static Shot" in m for lv, m in msgs_ss)
        and not [m for lv, m in msgs_ss if lv == "FAIL"],
        [m[:150] for lv, m in msgs_ss if lv == "WARN"][:1])
    _bp_src = (SKILL / "tools" / "build_prompt.py").read_text(encoding="utf-8")
    # ⚠️ 2026-09-28：原守卫守的是 `STATIC_SHOT_LOCK_EN` —— 该常量已按用户要求**撤销**
    #    （它把 `Static Shot` 又复述了一遍 = 堆叠）。改守新常量 `GEO_ANCHOR_EN`。
    chk("⑯f 源码守卫：GEO_ANCHOR_EN 在（防改回「复述式静止句」）",
        "GEO_ANCHOR_EN" in _bp_src and "same scale and position in the frame" in _bp_src, "")

    # ---------------- 🔴 2026-09-28 用户实锤「堆叠稀释权重」→ 三条防回潮守卫 ----------------
    # 用户原话：「现在的提示词堆叠了太多固定镜头的词，稀释了权重，导致镜头还是在运动」。
    # 旧模板实跑量化：全篇"静止"类表述 **19 处**（静止同义词 15 + 首末帧锚 4），
    # 其中 detailed_description 的机位句 35 词里塞了 6 个同义词；同时还有
    # `presents with small, natural hand gestures` **主动要求主体做手势**（= 镜头漂移真凶）。
    # 改后：静止类 9 处、手势词 0、几何锚点 3 —— 下面三条钉死，防以后又堆回去。
    chk("⑯g 模板**不再主动要求手势**（手势 = 主体运动 = 镜头漂移的真凶）",
        "hand gesture" not in p_lock.lower(),
        "MOTION_EN 已改为「照形象照锁姿势」；要手势须 shot.motionEn 显式给")
    p_low = p_lock.lower()
    chk("⑯h 静止词密度有上限（`locked off` / `fixed tripod` 各 ≤1 次）—— 防「堆叠」回潮",
        p_low.count("locked off") <= 1 and p_low.count("fixed tripod") <= 1,
        "实测 locked off×%d / fixed tripod×%d" % (p_low.count("locked off"),
                                                  p_low.count("fixed tripod")))
    chk("⑯i 模板不再硬编码景别（`chest upward`）—— 与「景别照原图」打架，且会催出缓慢推近",
        "chest upward" not in p_low, "POSITION_EN 已改为 `framed as in <Picture 1>`")

    # ---------------- 逐字容器的语言标签 · 2026-09-26 修（英文口播） ----------------
    # 事故：第 9 条把 `<d>[Chinese]` **写死**了 → 纯英文口播（官方 ref-en §4.4 明示用
    # `<d>[English]`）被判成「缺逐字口播容器」→ **硬 FAIL、根本提交不出去**；
    # 而改成 `[Chinese]` 又与文案语种不符。修法：两种标签都认 + 新增「语种相符」WARN。
    print("\n--- 逐字容器的语言标签：中文 [Chinese] / 英文 [English] ---")
    EN_LINE = "Take three seconds and leave a flower for him."
    e_en = copy.deepcopy(base)
    e_en["shots"][0]["line"] = EN_LINE
    p_en = BP.build_prompt(e_en, e_en["shots"][0], "full_track", 1)
    p_en = p_en.replace("<d>[Chinese] %s</d>" % EN_LINE, "<d>[English] %s</d>" % EN_LINE)
    chk("⑰ 测试素材确实换成了英文容器（先证明测的是真事）",
        "<d>[English]" in p_en, "见 detailed_description")
    nodes_e = BP.build_nodes(e_en, e_en["shots"][0], "full_track", EPDIR)
    msgs_en = BP.self_check(e_en, [{"shot": e_en["shots"][0], "prompt": p_en,
                                    "nodes": nodes_e}], "full_track")
    chk("⑰b 英文口播用 <d>[English] → 不再被误判成缺容器（0 FAIL）",
        not [m for lv, m in msgs_en if lv == "FAIL"],
        [m[:130] for lv, m in msgs_en if lv == "FAIL"][:1])
    chk("⑰c 标签与英文文案语种一致 → 不报「语种不符」",
        not [m for lv, m in msgs_en if lv == "WARN" and "语种不符" in m],
        [m[:110] for lv, m in msgs_en if lv == "WARN"][:2])

    # 负向 a：标签与文案语种对不上 → 只 WARN（音轨是 1:1 复用的成品，标签错的代价是
    #         模型对"说什么话"的理解被误导，不该拦提交）
    msgs_mm = BP.self_check(e_en, [{"shot": e_en["shots"][0],
                                    "prompt": p_en.replace("<d>[English]", "<d>[Chinese]"),
                                    "nodes": nodes_e}], "full_track")
    chk("⑰d 英文文案配 [Chinese] 标签 → WARN 提示语种不符",
        any(lv == "WARN" and "语种不符" in m for lv, m in msgs_mm),
        [m[:110] for lv, m in msgs_mm if lv == "WARN"][:2])

    # 负向 b：容器被整个删掉 → 仍然硬 FAIL（本次修的是"认哪种标签"，不是"可以不要容器"）
    msgs_nod = BP.self_check(e_en, [{"shot": e_en["shots"][0],
                                     "prompt": re.sub(r"<d>\[(?:Chinese|English|Japanese)\].*?</d>", "",
                                                      p_en, flags=re.S),
                                     "nodes": nodes_e}], "full_track")
    chk("⑰e 容器被整个删掉 → 仍然硬 FAIL（防线没被修松）",
        any(lv == "FAIL" and "逐字口播容器" in m for lv, m in msgs_nod),
        [m[:120] for lv, m in msgs_nod if lv == "FAIL"][:1])

    # ---------------- 日语 [Japanese]（2026-09-29 实锤新增） ----------------
    # 事故（客户「日语杀虫喷雾」第 01 期）：白名单只有 Chinese/English →
    # **日语台词被第 9 条硬 FAIL、根本提交不出去**；且语种判定若只查汉字，
    # 会把日语误判成中文、给出误导性 WARN。所以这里三件事都要钉住：
    # ① 日语能过闸；② 不误报「语种不符」；③ 防线没被修松（⑰e 已覆盖全局删除）。
    print("\n--- 逐字容器的语言标签：日语 [Japanese]（2026-09-29 新增）---")
    JA_LINE = "噴霧した箇所に膜ができ、虫が通るだけで効きます。"
    e_ja = copy.deepcopy(base)
    e_ja["shots"][0]["line"] = JA_LINE
    p_ja = BP.build_prompt(e_ja, e_ja["shots"][0], "full_track", 1)
    p_ja = p_ja.replace("<d>[Chinese] %s</d>" % JA_LINE, "<d>[Japanese] %s</d>" % JA_LINE)
    chk("⑰f 测试素材确实换成了日语容器（先证明测的是真事）",
        "<d>[Japanese]" in p_ja, "见 detailed_description")
    nodes_ja = BP.build_nodes(e_ja, e_ja["shots"][0], "full_track", EPDIR)
    msgs_ja = BP.self_check(e_ja, [{"shot": e_ja["shots"][0], "prompt": p_ja,
                                    "nodes": nodes_ja}], "full_track")
    chk("⑰g 日语文案用 <d>[Japanese] → 不再被误判成缺容器（0 FAIL）",
        not [m for lv, m in msgs_ja if lv == "FAIL"],
        [m[:130] for lv, m in msgs_ja if lv == "FAIL"][:1])
    chk("⑰h 语种判定假名优先于汉字 → 日语不会被告警「语种不符」",
        not [m for lv, m in msgs_ja if lv == "WARN" and "语种不符" in m],
        [m[:110] for lv, m in msgs_ja if lv == "WARN"][:2])
    chk("⑰i 日语台「语速偏低」WARN 属已知误报（假名不计数），不是缺陷",
        not any(lv == "FAIL" for lv, m in msgs_ja),
        "真实语速按 mora 算 7–12 mora/s；见 SKILL.md 铁律 9.6")

    # ---------------- 写盘路径：write_prompts 自动剥引号 ----------------
    print("\n--- 写盘路径：write_prompts.py 入库前自动剥引号 ---")
    h3_common.save_json(EPDIR / "episode.json", base)
    import tempfile                                                # noqa: E402
    tmp_pj = Path(tempfile.gettempdir()) / "_tpq_prompts.json"
    tmp_pj.write_text(json.dumps(
        {"s1": "<d>[Chinese] %s</d>" % Q_LINE,
         "s2": BP.build_prompt(base, base["shots"][1], "full_track", 2),
         "s3": BP.build_prompt(base, base["shots"][2], "full_track", 3)},
        ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([PY, str(SKILL / "tools" / "write_prompts.py"),
                        "--episode", str(EPDIR / "episode.json"), "--prompts", str(tmp_pj)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    stored = h3_common.load_json(EPDIR / "episode.json")
    s1_stored = (stored.get("shots") or [{}])[0].get("promptEn") or ""
    chk("⑭ write_prompts 打印了「自动剥掉引号」",
        "自动剥掉引号" in (r.stdout or ""), (r.stdout or "").strip().splitlines()[-3:-1])
    chk("⑭b 落盘的 promptEn 里一个引号都没有",
        not BP.find_quotes(s1_stored), "find_quotes=%r" % (BP.find_quotes(s1_stored),))
    chk("⑭c 落盘的 promptEn 文案**逐字没丢**（只少引号）",
        BP.norm_verbatim(d_block(s1_stored)) == BP.norm_verbatim(Q_LINE), "")
    tmp_pj.unlink(missing_ok=True)

    # ============================================================ ⑱ 中文模板（默认路径）
    # 2026-10-05 用户定「尽量用中文提示词」→ `build_prompt()` 默认走中文模板。
    # 这一组盯住：默认确实是中文、六段式与官方口径的三处补齐（<d> 标签 / 音效三层 / N/A）、
    # 中文稿不会被英文专属的检查误伤，以及**声明 promptLang=en 时能切回英文**。
    print()
    print("--- ⑱ 中文模板（默认路径 · 官方口径对齐）---")
    e_cn = copy.deepcopy(base)
    e_cn.pop("promptLang", None)                      # 不声明 = 走默认
    chk("⑱ 不声明 promptLang 时默认走中文", BP.prompt_lang(e_cn) == "zh",
        BP.prompt_lang(e_cn))
    p_cn = BP.build_prompt(e_cn, e_cn["shots"][0], "full_track", 1)
    chk("⑱b 默认模板产出的确实是中文稿", BP.is_cn_prompt(p_cn))
    chk("⑱c 六段式在中文稿里齐全且按序",
        [p_cn.find(x + ":") for x in ("subject_definitions", "summary", "retention_analysis",
                                      "detailed_description", "overall_soundscape",
                                      "non_diegetic_music")] == sorted(
            p_cn.find(x + ":") for x in ("subject_definitions", "summary", "retention_analysis",
                                         "detailed_description", "overall_soundscape",
                                         "non_diegetic_music")))
    chk("⑱d <d> 用官方语言标签 [Chinese]（不是自造的 [中文]）", "<d>[Chinese]" in p_cn)
    chk("⑱e 没有画外音乐时写 N/A（官方 base-en §4.7）", p_cn.rstrip().endswith("N/A"),
        p_cn.rstrip()[-30:])
    chk("⑱f overall_soundscape 写到官方三层（环境 / 动作 / 人声）",
        all(x in p_cn for x in ("底噪", "动作声", "人声")))
    chk("⑱g 中文稿全篇零引号（引号 = 烧入字幕元凶）", not BP.find_quotes(p_cn),
        BP.find_quotes(p_cn))
    chk("⑱h 没填 envDescCn 时不回落英文环境描述（不中英混排）",
        "dark home-office" not in p_cn and "charcoal" not in p_cn)
    nodes_cn = BP.build_nodes(e_cn, e_cn["shots"][0], "full_track", EPDIR)
    msgs_cn = BP.self_check(e_cn, [{"shot": e_cn["shots"][0], "prompt": p_cn,
                                    "nodes": nodes_cn}], "full_track")
    chk("⑱i 中文模板跑自检 0 FAIL",
        not [lv for lv, _ in msgs_cn if lv == "FAIL"],
        [m[:130] for lv, m in msgs_cn if lv == "FAIL"][:1])
    chk("⑱j 中文稿不会被「英文 prompt 混入中文」误伤",
        not any("混入中文" in m for _, m in msgs_cn),
        [m[:110] for _, m in msgs_cn if "混入中文" in m][:1])
    chk("⑱k 中文稿不再被判「缺机位静止声明」（中文等价说法要认）",
        not any("缺机位静止声明" in m for _, m in msgs_cn),
        [m[:110] for _, m in msgs_cn if "缺机位静止声明" in m][:1])
    chk("⑱l 声明 promptLang=en 时切回英文模板",
        not BP.is_cn_prompt(BP.build_prompt(base, base["shots"][0], "full_track", 1)))
    # 负向：把**所有**中文静止说法逐词换掉 → 必须被拦（防止「中文分支把闸放松了」）
    # ⚠️ 踩过的坑：只删 detailed_description 那一句不够 ——
    #    ① 摘要里的「固定机位口播」本身满足静止声明；
    #    ② retention_analysis 的「机位保持静态镜头」也满足（与英文设计一致，
    #       英文那条 `Static Shot` 同样挂在 retention 行）。
    #    必须逐词清零才构得成"缺声明"。
    bad_cn = p_cn
    for _w in BP.CN_STATIC_WORDS:
        bad_cn = bad_cn.replace(_w, "顺滑跟随")
    chk("⑱m 负向用例确实把静止说法清空了（先证明测的是真事）",
        not any(w in bad_cn for w in BP.CN_STATIC_WORDS))
    msgs_bad = BP.self_check(e_cn, [{"shot": e_cn["shots"][0], "prompt": bad_cn,
                                     "nodes": nodes_cn}], "full_track")
    chk("⑱n 中文稿抽掉全部静止说法 → 硬 FAIL（中文分支没放松闸）",
        any(lv == "FAIL" and "静止声明" in m for lv, m in msgs_bad),
        [m[:130] for lv, m in msgs_bad if lv == "FAIL"][:1])
    # ⑱o 🔴 中文模板**自带**的画面一致性三连不许被误报缺失（2026-10-05 实锤的假告警）
    #   根因：中文模板写「**摄影机**到 S1 的距离在全片保持恒定」，而中文判据正则只认
    #   机位/镜头/相机 → 每一份中文稿都误报「缺机位距离恒定」。WARN 不拦提交，
    #   但假告警会让人学会忽略这条，真丢锁时就没人看得见了。
    chk("⑱o 中文模板不误报「缺机位距离恒定」（摄影机…距离…恒定要认）",
        not any("机位距离恒定" in m for _, m in msgs_cn),
        [m[:130] for _, m in msgs_cn if "机位距离恒定" in m][:1])
    # 反向：真把距离锁抽掉 → 必须仍然报出来（证明 ⑱o 不是把闸关掉换来的）
    bad_lock = p_cn.replace("摄影机到 S1 的距离在全片保持恒定。", "画面看着舒服。")
    msgs_lock = BP.self_check(e_cn, [{"shot": e_cn["shots"][0], "prompt": bad_lock,
                                      "nodes": nodes_cn}], "full_track")
    chk("⑱p 真抽掉距离锁 → 仍然报「机位距离恒定」（⑱o 没把闸关掉）",
        any("机位距离恒定" in m for _, m in msgs_lock),
        [m[:130] for _, m in msgs_lock if "机位距离恒定" in m][:1])

    # ---- ⑲ v1.33：镜头与景别**不再单独描述**（2026-10-14 用户手改稿定稿）----
    #   守的是什么：旧稿把「近景，正面平视机位，与原图同景别 …，景别既不收紧也不放宽」写死
    #   = 在参考图之外**另立一套景别**，模型把它当"要达成的目标"而在整条片子里慢慢靠过去。
    #   v1.32 ⑧ 量到的那条 **+35.7% 前推**，根因就是 `shotCn` 的「固定中景」比参考图更紧。
    #   ⚠️ 判据要**避开模板自带的固定句**（`CN_LEAN_SHOT` 本身含「机位」「景别」，
    #      `CN_LEAN_LIPS` 结尾也有「构图与景别」）—— 否则这条守卫必然假失败。
    print()
    print("--- ⑲ v1.33 镜头/景别口径（不单独描述，只指向 <Picture 1>）---")
    chk("⑲ 影调首句固定写「机位和景别保持与<Picture 1>一致」", BP.CN_LEAN_SHOT in p_cn)
    _style_line = next((l for l in p_cn.splitlines() if l.startswith("目标视频采用")), "")
    _bad_style = [w for w in BP.CN_SHOT_BAN_WORDS
                  if w in _style_line.replace(BP.CN_LEAN_SHOT, "")]
    chk("⑲b 影调首句（去掉固定指向句后）不含景别名/机位词", not _bad_style, _bad_style[:5])
    # 🔴 v1.35：`[Shot 1]` 首句前面换成了「双端锁定」锚（以 <Picture 1> 为首帧与尾帧…），
    #    所以判据不再硬编码旧前缀，而是判「结构 = 前缀常量 + 固定短语 景别不变」。
    chk("⑲c [Shot 1] 的景别呼应固定写「景别不变」",
        (BP.CN_SHOT_DUAL_PREFIX + BP.CN_LEAN_SHOT_BRIEF + "，") in p_cn and "景别不变，" in p_cn)
    chk("⑲d 旧缺省「固定中近景」与「景别既不收紧也不放宽」都不见了",
        "固定中近景" not in p_cn and "景别既不收紧也不放宽" not in p_cn)
    # 行为守卫①：shotCn 缺省时首句不留空逗号 / 断句
    chk("⑲e shotCn 缺省时首句无空逗号且仍以「，构图稳定。」收尾",
        "，，" not in p_cn and "，构图稳定。" in p_cn)
    # 行为守卫②：给了「构图补充」→ 紧接在固定句之后（逐字）
    e_sc = copy.deepcopy(e_cn)
    e_sc["shotCn"] = "双肩抵到画面左右两侧、双手位于画面底部"
    p_sc = BP.build_prompt(e_sc, e_sc["shots"][0], "full_track", 1)
    _sc_line = next((l for l in p_sc.splitlines() if l.startswith("目标视频采用")), "")
    chk("⑲f shotCn 作为「构图补充」接在固定句之后（逐字）",
        (BP.CN_LEAN_SHOT + "，" + e_sc["shotCn"]) in p_sc, _sc_line[:130])
    # 行为守卫③：`shot_brief` **不再**取 shotCn 的首分句 —— 旧写法会把它又变回景别名
    chk("⑲g [Shot 1] 的景别呼应不随 shotCn 变（仍「景别不变」）",
        (BP.CN_SHOT_DUAL_PREFIX + "景别不变，" in p_sc)
        and "景别不变，双肩抵到" not in p_sc)
    # 行为守卫④：旧式 shotCn（带景别）必须被点出来；且**只 WARN 不 FAIL**（历史期不挡重跑）
    e_old = copy.deepcopy(e_cn)
    e_old["shotCn"] = "固定中景，正面平视机位"
    p_old = BP.build_prompt(e_old, e_old["shots"][0], "full_track", 1)
    w_old = BP.self_check(e_old, [{"shot": e_old["shots"][0], "prompt": p_old,
                                   "nodes": nodes_cn}], "full_track")
    chk("⑲h 旧式 shotCn（带景别）→ WARN 点出来，且不因此 FAIL",
        any(lv == "WARN" and "shotCn" in m for lv, m in w_old)
        and not any(lv == "FAIL" and "shotCn" in m for lv, m in w_old),
        [m[:120] for lv, m in w_old if "shotCn" in m][:1])
    # ⑲i/j `summary` 的秒数取一位小数（手改稿「10.8 秒」，不是「10.751 秒」）
    e_dur = copy.deepcopy(e_cn)
    _sh_d = dict(e_dur["shots"][0])
    _sh_d["durationSec"] = 10.751
    p_dur = BP.build_prompt(e_dur, _sh_d, "full_track", 1)
    chk("⑲i summary 的秒数取一位小数（10.751 → 10.8）",
        "目标视频为 10.8 秒单镜口播" in p_dur,
        [l for l in p_dur.splitlines() if "单镜口播" in l][:1])
    chk("⑲j 整数秒不留 .0（5.0 → 5）",
        "目标视频为 5 秒单镜口播" in
        BP.build_prompt(e_dur, {"durationSec": 5.0, "line": "大家好。"}, "full_track", 1))
    # ⑲k 源码守卫：旧缺省不许回来（**只扫非注释行** —— 注释里提旧值是给后人看的，
    #    把它也算进来就会守出一条只能靠"不许写注释"来满足的假规则）
    _src = (SKILL / "tools" / "build_prompt.py").read_text(encoding="utf-8")
    _code = "\n".join(l for l in _src.splitlines() if not l.lstrip().startswith("#"))
    chk("⑲k 源码里不再有旧缺省「固定中近景，正面平视机位」（非注释行）",
        "固定中近景，正面平视机位" not in _code,
        [l.strip()[:90] for l in _code.splitlines() if "固定中近景" in l][:2])
    chk("⑲l styleCn 缺省 = 固定镜头真人口播风格（v1.33 定稿用词）",
        BP.CN_LEAN_STYLE == "固定镜头真人口播风格", BP.CN_LEAN_STYLE)
    chk("⑲m `shotCn` 的降级在 docstring 里写明（只当构图补充）",
        "构图补充" in BP.build_prompt_cn_lean.__doc__)

    # ⑳ 2026-10-29 用户指正：**每段独立渲染**，不许出现「与上一镜衔接 / 延续上一镜」。
    #    旧版 idx>1 的空缺省正是这句（废指令：模型看不到上一镜），已改成指向 <Picture 1>。
    _e20 = copy.deepcopy(e_cn)
    _sh20 = {"line": "第二段的台词在这里。", "durationSec": 8.0}
    _idx_hits = []
    for _i in (1, 2, 3):
        _pt = BP.build_prompt(_e20, dict(_sh20), "full_track", _i)
        if ("上一镜" in _pt) or ("前一镜" in _pt):
            _idx_hits.append(_i)
    chk("⑳a 第 1/2/3 段的缺省稿都不含「上一镜」", not _idx_hits, _idx_hits)
    _p2 = BP.build_prompt(_e20, dict(_sh20), "full_track", 2)
    chk("⑳b 第 2 段开场改成指向 <Picture 1>",
        "第一个画面就是 <Picture 1> 本身" in _p2,
        [l for l in _p2.splitlines() if "第一个画面" in l][:1])

    _code20 = "\n".join(l for l in (SKILL / "tools" / "build_prompt.py")
                        .read_text(encoding="utf-8").splitlines()
                        if not l.lstrip().startswith("#"))
    chk("⑳c 源码里不再生成「与上一镜结尾自然衔接」（非注释行）",
        "与上一镜结尾自然衔接" not in _code20)

    def _sc20(_txt, _tag="s2"):
        _it = {"shot": {"id": _tag, "promptEn": _txt, "durationSec": 8.0}, "prompt": _txt,
               "nodes": [{"nodeId": "34", "fieldName": "audio", "fieldValue": "a.wav"},
                         {"nodeId": "36", "fieldName": "image", "fieldValue": "h.jpg"}]}
        _ep = copy.deepcopy(e_cn)
        _ep["allowTemplatePrompt"] = True
        return [r for r in BP.self_check(_ep, [_it], "lean") if "跨段引用" in r[1]]

    chk("⑳d 手写稿写「与上一镜衔接」会被 WARN 抓到",
        bool(_sc20("本镜开场时他的表情与上一镜结尾自然衔接。")))
    chk("⑳e 正常句（指向 <Picture 1>）不误报",
        not _sc20("本镜第一个画面就是 <Picture 1> 本身，表情与 <Picture 1> 一致。"))
    chk("⑳f 官方 `<scenetrans>` 跨切口标记不误报（那是音频标记，合法）",
        not _sc20("台词跨切口：<scenetrans>carries over from the previous shot</scenetrans> 后半句。"))
finally:
    if root.exists():
        shutil.rmtree(root)
    print("\n已清理测试客户目录")

print("\n" + "=" * 66)
print("RESULT: " + ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
