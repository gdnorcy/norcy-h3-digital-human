#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
h3_studio.py — 常驻生成进程（HTTP 看板服务 + 任务队列 + 并发调度 + 轮询 + 下载 + 合并）

一句话：**素材进去、成片出来。** 客户只看一个网页，点几下；剩下的后台自己干。

设计原则
--------
**磁盘是唯一事实来源，进程只是执行者。**
客户关机、进程被杀、API key 换掉 —— 重启后从 queue.json 接着跑，不丢任务、不重复提交。

    clients/<客户>/account.json          会员 / 并发 / 到期日（问过一次就记住）
    clients/<客户>/index.json            历史期索引
    clients/<客户>/episodes/<期>/
        episode.json                     期主数据（镜头 / 文案 / 时长 / 素材 / 音频用途）
        queue.json                       任务队列（每镜每版本一条，只增不减）
        state.json                       看板投影（看板只读它）
        tasks/<key>.json                 每条的 taskspec 快照（排错用）
        videos/<镜>_<版本>.mp4           成片片段（**永不覆盖**）
        board.html                       离线快照（后台没跑时双击也能看）

错误码处置（**只有 814 / 421 自动重试**）
----------------------------------
    814  队列满 / 并发受限 → 自动降级为串行 + 横幅提醒会员可能到期（钱没花出去，可重试）
    421  TASK_QUEUE_MAXED（与 814 同义）→ 同上；2026-09-21 实测等约 90s 重提即成功
    414  欠费 / 额度不足   → **暂停整条队列**，不重试
    810  workflowId 无效   → 配置错误，立即停止
    803 / 805  参数节点错   → 配置错误，立即停止
    FAILED（无码）         → 报错到卡片，**不自动重试**（盲目重试是真花钱）

用法
----
    # 前台启动（Ctrl+C 停）
    python tools/h3_studio.py --client 启元科技

    # 后台常驻（客户机器上跑这个；重启后自动接回未完成任务）
    python tools/h3_studio.py --client 启元科技 --background

    # 只跑一轮就退出（自检 / 排错用）
    python tools/h3_studio.py --client 启元科技 --once

    # 另开端口 / 覆盖 key
    python tools/h3_studio.py --client 启元科技 --port 8790 --api-key <key>
"""

import argparse
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import board_ui                                                     # noqa: E402
import build_prompt as BP                                           # noqa: E402
import check_frames as CF                                           # noqa: E402
import concat_by_order as CC                                        # noqa: E402
import plan_cuts as PC                                              # noqa: E402
import submit_h3 as SUB                                             # noqa: E402
import tts_clone as TTS                                             # noqa: E402
from h3_common import (                                             # noqa: E402
    DEFAULT_INSTANCE, H3_WORKFLOW_ID, INSTANCE_TYPES, SKILL_DIR, TTS_WORKFLOW_ID,
    WORKFLOW_ID, audio_duration, audio_rms_db, client_dir, clients_dir, is_direct_voice,
    is_silent, load_json, norm_emo_alpha, now_str, patch_stdio, pick_aspect_from_image,
    safe_rmtree, safe_unlink,
    save_json, spawn_env, syllables, voice_mode,
    TTS_ENGINE_DEFAULT, TTS_ENGINE_META, tts_engine, tts_engine_meta,
    voxcpm2_coverage,
)

TICK = 10.0                       # 调度周期（秒）
HEARTBEAT_STALE = 45              # 看板判定「后台离线」的秒数
POLL_TIMEOUT_MIN = 90             # 单任务最长等待（超了标记「仍在生成」，不取消）
MAX_RETRY_814 = 2                 # 814 重排队次数上限
# 🔴 2026-09-22 实锤：814 / 421 的重排队**必须按时间退避，不能按调度轮次硬撞**。
#   原因：平台队列排开需要约 90s（09-21 第03期实测「等约 90s 重提即成功，没扣到钱」），
#   而旧实现只数次数、不等时间 —— `tick()` 每 TICK(10s) 就重提一次，
#   于是 MAX_RETRY_814=2 的两次重试在 **20~30 秒内就烧完**，必然以
#   「队列已满（TASK_QUEUE_MAXED）（已重试 N 次仍失败）」告终。
#   实测（2026-09-22 第06期 s1）：12:36:11 提交成功拿到 taskId → 12:36:41 就因为重试耗尽判 failed，
#   而平台的队列根本没来得及排开 —— 这条"唯一值得自动重试的错误"实际上等于没重试。
#   现在：第 n 次重排要等 `RETRY_BACKOFF_SEC * n` 秒（120 / 240），共约 6 分钟，够队列排开。
RETRY_BACKOFF_SEC = 120.0         # 814/421 重排队的退避基数（第 n 次等 n×120s）

# 🔴 必须在**模块导入时**就打好 stdio 补丁 —— 本文件到处都是 emoji/符号 print
#    （`▶ 后台启动`、`🎬 数字人成片台已启动`、`✅`…），在 GBK 的 stdout 上任何一行
#    都能把整个进程带走。见 h3_common.patch_stdio 的实锤事故说明。
patch_stdio()

# ==================== 四阶段状态机 ====================
#   tts   语音克隆中（IndexTTS2 一次调用拿整条语音）
#   cuts  切割方案已出，**等用户在看板上确认**（这一步是省钱闸：切错就白跑一轮 H3）
#   first 首段验证（只跑了第 1 段，满意才继续）—— 用户 2026-09-17 选定的策略
#   h3    剩余段全部生成中
#   done  全部完成
STAGES = ("tts", "cuts", "first", "h3", "done")
STAGE_LABEL = {
    "tts": "① 生成语音中", "cuts": "② 等确认切割方案",
    "first": "③ 首段验证", "h3": "④ 批量生成中", "done": "✅ 已完成",
}

BLOCKING_CODES = {"414": "欠费或额度不足", "810": "workflowId 无效",
                  "803": "参数节点不匹配", "805": "参数枚举不合法",
                  "811": "工作流不可用", "1010": "账号异常"}
RETRY_CODES = {"814": "队列已满 / 并发受限",
               # 🔴 421 TASK_QUEUE_MAXED 与 814 是同一件事（平台队列已满），
               #    2026-09-21 第03期重跑语音时实锤：首次提交返 421，
               #    等了约 90 秒重提即成功（钱没花出去，属可重试类）。
               #    以前它不在表里 → 直接落 failed，而看板的自动提交又排除了 failed
               #    （status not in (submitted/running/done/failed)）→ 从此**永不自动重试**，
               #    必须人工重置 tts 字段才能重新提交。补进来后走 814 的同一套降级重试。
               "421": "队列已满（TASK_QUEUE_MAXED）"}

# 「已移出历史」的标记文件。放在期目录里。
# 为什么不只删 index.json 里的条目？—— index 是缓存，episodes/ 是事实。
# 只删索引的话，下次索引被清空时会把这个目录又扫回历史（删了又活），
# 所以「移出历史」必须落一个盘上可见的标记；想找回来就删掉这个文件。
HIDDEN_MARK = ".hidden"
INFLIGHT = ("queued", "submitted", "running")


def log(msg, path=None):
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # 兜底双保险：正常情况下 patch_stdio() 已经把 errors 改成 replace，走不到这里。
        # 但日志行**不能**因为一个符号就把后台线程送走 —— 那正是 2026-09-18 那次
        # 「看板一闪就没」的根因，所以这里再降级一次。
        try:
            enc = getattr(sys.stdout, "encoding", None) or "utf-8"
            sys.stdout.write(line.encode(enc, "replace").decode(enc, "replace") + "\n")
            sys.stdout.flush()
        except Exception:                                       # noqa: BLE001
            pass
    if path:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")                            # 文件永远保持完整 UTF-8
        except Exception:                                       # noqa: BLE001
            pass


def find_api_key(explicit=None):
    """按优先级找 API Key。

    🔴 2026-11-07 安全整改：**删掉了「最后去 `~/.workbuddy/MEMORY.md` 里正则抓一把」
       那一档**。原因（审核提出、这里认账）：
         · 那是在读**宿主自己的记忆文件**，越界，且与应用职责无关；
         · 正则 `\\b[0-9a-f]{32}\\b` 抓的是**第一个** 32 位十六进制，可能属于
           别的账号 / 别的服务 —— 拿错 key 会表现为「提交返 taskId、查询返 SUCCESS，
           但 results 为空」的静默空跑，极难排查（作者自己的注释早就写过这点）。
       现在缺 Key 就**明说缺**，由调用方提示「找NORCY要测试 Key」，绝不自己猜。

    优先级：--api-key > 环境变量 > config.json > 技能 `.apikey`
            > 客户 `account.json` 的 apiKey。

    ⚠️ 顺序很重要（2026-09-17 实锤）：config.json 高于 `.apikey`（本机切换 key 用）。
    """
    if explicit:
        return explicit.strip()
    for k in ("H3_API_KEY", "RUNNINGHUB_API_KEY", "RH_API_KEY"):
        if os.environ.get(k):
            return os.environ[k].strip()
    cfg = SKILL_DIR / "config.json"
    if cfg.exists():
        try:
            v = (load_json(cfg) or {}).get("apiKey")
            if v:
                return str(v).strip()
        except Exception:                                       # noqa: BLE001
            pass
    own = SKILL_DIR / ".apikey"                                 # ★ 技能自带，优先
    if own.exists():
        try:
            v = own.read_text(encoding="utf-8-sig").strip()
            if v:
                return v
        except Exception:                                       # noqa: BLE001
            pass
    return ""


def vid_num(v):
    m = re.search(r"(\d+)", str(v or ""))
    return int(m.group(1)) if m else 0


def first_client():
    """clients/ 下第一个客户（供 .bat 启动器用 —— bat 里写中文客户名会有编码坑）

    🔴 2026-09-30 修（v1.18 ④ 的**漏网第五处**）：这里原来把客户根目录写死在**技能目录**下
       （即 `SKILL_DIR` 拼出的那个 clients 路径，见下方源码守卫的判据），
       而 v1.18 只把 `bootstrap` / `start_board` / `wait_port` / `new_episode` 四处改成了
       `clients_dir()`，**漏了本处**，守卫名单也没有它。后果很具体（本机实锤）：
       数据目录一旦按 Step 0 ③ 挪到 D 盘（**推荐配置**），
       `start_board.py` 不带 `--client` 启动（= `.bat` 启动器 / 开机自启的默认路径）
       就拿不到客户名 → `Studio.empty = True` → 看板起来是**首次引导页**，
       客户以为"数据丢了"，其实是找错了目录。
       → 一律走 `clients_dir()`（配置化唯一入口），并补进 `test_upstream_fixes.py` ⑤ 的守卫名单。
    """
    d = clients_dir()
    if not Path(d).is_dir():
        return ""
    for p in sorted(Path(d).iterdir()):
        if p.is_dir() and not p.name.startswith(("_", ".")):
            return p.name
    return ""


def find_ffmpeg():
    """ffmpeg 可执行文件：PATH → 技能自带 bin/ → 常见安装位置"""
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in (SKILL_DIR / "bin" / "ffmpeg" / "bin" / "ffmpeg.exe",
              SKILL_DIR / "bin" / "ffmpeg.exe",
              Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
              Path(r"C:\ffmpeg\bin\ffmpeg.exe")):
        if c.exists():
            return str(c)
    return ""


# ==================================================================== Studio
class Studio:
    def __init__(self, client, api_key, current=None, port=8787):
        self.client = client
        # ⚠️ 空态模式：clients/ 下还没有任何客户目录（客户刚拿到包的第一天就是这种状态）。
        # 以前这里直接 sys.exit(1)，结果客户双击 启动看板.bat 黑窗口一闪就没了，
        # 完全看不出发生了什么。现在改成「照样起服务，看板显示建客户引导页」，
        # 且空态下**一律不落盘**（否则会往 clients/ 根上写 account.json / studio.log）。
        self.empty = not client
        self.api_key = api_key
        self.root = client_dir(client) if client else clients_dir()
        if not self.empty:
            self.root.mkdir(parents=True, exist_ok=True)
        _eps = self.episodes() if not self.empty else []
        self.current = current or (_eps[-1] if _eps else "")   # 缺省盯最后一期
        self.port = port
        self.lock = threading.RLock()
        # 成品语音模式的前置工序（本地反听 / 自动装识别环境）要好几分钟，
        # 绝不能卡住 tick 的 10 秒调度 —— 一律丢进独立线程，这里记在跑的线程。
        self._prep_threads = {}
        self.degraded = False          # 814 命中 → 并发降到 1
        self.paused = False            # 414 命中 → 整条队列暂停
        self.started_at = now_str()
        self.log_path = None if self.empty else (self.root / "studio.log")
        self._stop = threading.Event()

    # ---------- 基础 IO ----------
    def account(self):
        if self.empty:
            return {"client": "", "member": None, "memberLevel": "", "maxConcurrent": 1,
                    "expireDate": None, "askedAt": None, "lastConcurrencyFail": None,
                    "note": ""}
        a = load_json(self.root / "account.json", None)
        if not isinstance(a, dict):
            a = {"client": self.client, "member": None, "memberLevel": "",
                 "maxConcurrent": 1, "expireDate": None, "askedAt": None,
                 "lastConcurrencyFail": None, "note": ""}
            save_json(self.root / "account.json", a)
        a.setdefault("maxConcurrent", 1)
        return a

    # 🔴 2026-11-07 安全整改：**对外只吐白名单字段**。
    #    以前 `/api/state` 把 account.json 整份 dict 原样返回 —— 而文档（SKILL.md / beginner-mode）
    #    又教人把 apiKey 写进 account.json，于是密钥会经状态接口回传到前端。
    #    即使现在引导用户只写 .apikey，也绝不允许「换个字段名就泄漏」。
    ACCOUNT_PUBLIC_KEYS = ("client", "member", "memberLevel", "maxConcurrent",
                           "expireDate", "askedAt", "lastConcurrencyFail", "note")

    def account_public(self):
        a = self.account() or {}
        return {k: a.get(k) for k in self.ACCOUNT_PUBLIC_KEYS}

    def save_account(self, a):
        if self.empty:
            return
        save_json(self.root / "account.json", a)

    def episodes(self, visible=True):
        """列出可用的期。visible=True 时跳过：
           · 带 .hidden 标记的（客户已移出历史）
           · 没有 episode.json 的（空目录 / 残留目录，不算一期）"""
        d = self.root / "episodes"
        if not d.is_dir():
            return []
        out = []
        for p in sorted(d.iterdir()):
            if not p.is_dir():
                continue
            if not (p / "episode.json").exists():
                continue
            if visible and (p / HIDDEN_MARK).exists():
                continue
            out.append(p.name)
        return out

    def is_hidden(self, ep):
        return (self.ep_dir(ep) / HIDDEN_MARK).exists()

    def hidden_episodes(self):
        """已被「移出历史」的期（视频还留在硬盘上）。
        看板只用它显示一个「另有 N 期可找回」的提示。"""
        d = self.root / "episodes"
        if not d.is_dir():
            return []
        return sorted(p.name for p in d.iterdir()
                      if p.is_dir() and (p / "episode.json").exists()
                      and (p / HIDDEN_MARK).exists())

    def ep_dir(self, ep):
        return self.root / "episodes" / ep

    def episode(self, ep):
        return load_json(self.ep_dir(ep) / "episode.json", {}) or {}

    def queue(self, ep):
        q = load_json(self.ep_dir(ep) / "queue.json", None)
        if not isinstance(q, dict):
            q = {"episode": ep, "tasks": {}}
        q.setdefault("tasks", {})
        return q

    def save_queue(self, ep, q):
        save_json(self.ep_dir(ep) / "queue.json", q)

    def save_task(self, ep, task):
        """把**单个任务**的最新状态立刻落盘（按 key 覆盖，不碰其它任务）。

        🔴 2026-09-22 实锤（代价：白白多等 5 分钟 + 差点重复扣一次渲染钱）。
        `submit_one()` / `fail()` 原先**只改内存**，靠调用方 `save_queue(q)` 收尾 ——
        这对 `tick()` 没问题（它末尾就 save），但**对"直接调 submit_one"的调用方是陷阱**：
        agent 按「免看板交付」用 Studio 驱动产线时（SKILL 明确推荐的路径之一）很容易忘记存，
        于是磁盘上任务**还停在 `queued`**。而只要还有一个存活的 `tick()` 进程（比如忘了关的看板），
        它会把这个"看着没提交过"的任务**再提交一次**。

        本次现场：12:36:11 `submit_one` 真的提交成功了（平台 taskId 2102255614771286017），
        但没落盘 → 12:36:41 被并发的 tick 重复提交 → 撞 421（**自己那个任务正占着并发额度**）
        → tick 把 3 次重试在 23 秒内烧完并写 `failed` → 一条**已经渲染成功**的任务被当成失败丢掉，
        后面 6 分钟所有重试都在撞 421（其实是自己在占额度）。

        规矩：**凡是改了任务状态，就顺手落一次**（幂等、无副作用；tick 末尾再 save 也无害）。
        """
        q = self.queue(ep)
        key = task.get("key")
        if key and key in (q.get("tasks") or {}):
            q["tasks"][key] = task
            self.save_queue(ep, q)

    def state(self, ep):
        return load_json(self.ep_dir(ep) / "state.json", {}) or {}

    def index(self):
        idx = load_json(self.root / "index.json", None)
        if not isinstance(idx, dict):
            idx = {"client": self.client, "episodes": []}
        idx.setdefault("episodes", [])
        return idx

    def save_index(self, idx):
        if self.empty:                 # 空态不落盘（否则会往 clients/ 根上写 index.json）
            return
        save_json(self.root / "index.json", idx)

    # ---------- 阶段机（语音克隆 → 切割确认 → 首段验证 → 批量） ----------
    def set_stage(self, ep, st):
        e = self.episode(ep)
        if not e:
            return
        e["stage"] = st
        save_json(self.ep_dir(ep) / "episode.json", e)

    def get_stage(self, ep):
        """当前阶段。老数据没有 stage 字段时按已有信息推断，避免升级后卡住。"""
        e = self.episode(ep)
        s = str(e.get("stage") or "")
        if s in STAGES:
            return s
        if any(t.get("shotId") for t in self.queue(ep)["tasks"].values()):
            return "h3"
        if e.get("shots"):
            return "h3"
        return "tts"

    def _abs(self, ep, v):
        """把 episode.json 里的相对路径解析成绝对路径"""
        if not v:
            return ""
        p = Path(str(v))
        if p.is_absolute():
            return str(p).replace("\\", "/")
        base = self.ep_dir(ep)
        for cand in (base / p, base.parent / p, self.root / p):
            if cand.exists():
                return str(cand.resolve()).replace("\\", "/")
        return str((base / p).resolve()).replace("\\", "/")

    def _find_asr(self, ep):
        """找该期的 ASR 字级时间戳（可选）。

        有它 → 切割时用它精修每段 line，让**文案与音频严格对应**；
        没有 → 切割走原有的比例估算（不报错）。见 plan_cuts.refine_lines_by_asr。
        """
        for name in ("asr_words.json", "asr.json"):
            p = self.ep_dir(ep) / "audio" / name
            if p.exists():
                return str(p)
        return None

    def save_ep_tts(self, ep, t):
        e = self.episode(ep)
        e["tts"] = t
        save_json(self.ep_dir(ep) / "episode.json", e)

    # ---------- 成品语音模式（voiceMode=direct）----------
    # 用户原话（2026-09-23）：「新增按用户上传语音进行朗读，就是不用走 TTS，
    # 直接开始切割用户上传的语音。所以用户提交素材的时候，你要询问一下语音的作用。」
    # 两条路的差别只有「音轨从哪来」：clone = 云端克隆；direct = 用户上传的成品语音。
    # 从「切割方案」往后（闸①/闸②/批量/合并）**完全共用同一套代码**。
    def prepare_direct(self, ep, allow_install=True, cb=None):
        """成品语音模式的前置：反听（需要时）+ 切割方案 → 落盘。

        🔴 与语音克隆最大的不同：这里**没有任何云端提交、不花钱** ——
        全是本机活儿（识别 → 切句 → 静音吸附 → DP 装箱）。

        ⚠️ 耗时不可控：给了文案是秒级；没文案要跑本地反听（约 1 分钟）；
        机器上还没装识别环境时（`allow_install=True`）会**自动装**（几分钟~十几分钟）。
        所以除了 CLI，一律走 `start_prepare_direct()`（线程）—— **别在 tick 里同步等**。
        """
        import direct_voice as DV
        with self.lock:                          # ① 只读一小段，重活放锁外
            e = self.episode(ep)
            sp = e.get("speech") if isinstance(e.get("speech"), dict) else {}
            rel = str(sp.get("file") or "")
            if not rel:
                rel = str((e.get("tts") or {}).get("file") or "")
            # 只有"文字来源=用户给的"才复用 script；反听出来的文字已经写进 script，
            # 但那种情况我们要重新反听（用户可能改了音频、或上次识别失败）
            text = str(e.get("script") or "") if str(sp.get("textSource") or "") == "user" else ""
            max_seg = float(e.get("maxSegSec") or 15)
            audio = self._abs(ep, rel)
        if not audio or not Path(audio).exists():
            raise RuntimeError(f"找不到上传的语音：{rel or '（episode.json 里没记路径）'}")

        r = DV.prepare(audio, text=text, max_seg=max_seg,
                       work_dir=str(self.ep_dir(ep) / "audio"),
                       allow_install=allow_install, cb=cb)

        with self.lock:                          # ② 写回（成败都落盘：看板要看得见）
            e2 = self.episode(ep)
            t = e2.get("tts") if isinstance(e2.get("tts"), dict) else {}
            sp2 = e2.get("speech") if isinstance(e2.get("speech"), dict) else {}
            if r.get("ok"):
                dur = round(float(r.get("duration") or 0), 3)
                e2["script"] = r["text"]
                e2["cuts"] = {"confirmed": False, "plan": r["plan"], "plannedAt": now_str()}
                e2["audio"] = {"mode": "full_track", "file": rel, "duration": dur}
                e2["audioMode"] = "full_track"
                e2["stage"] = "cuts"
                t.update({"status": "done", "source": "upload", "kind": "user_voice",
                          "file": rel, "duration": dur, "error": None, "note": "",
                          "finishedAt": now_str()})
                sp2.update({"source": "upload", "file": rel,
                            "textSource": r.get("textSource"), "text": r.get("text"),
                            "asr": r.get("asr"), "duration": dur,
                            "preparedAt": now_str()})
                log(f"  ✂ {ep} 成品语音切割方案：{dur:.2f}s → "
                    f"{len(r['plan']['segments'])} 段"
                    + ("（⚠ 有硬切，需人工确认）" if r["plan"].get("hardCut") else ""),
                    self.log_path)
            else:
                t.update({"status": "failed", "source": "upload", "kind": "user_voice",
                          "file": rel, "error": str(r.get("error") or "读取语音失败")[:300],
                          "finishedAt": now_str()})
                log(f"  ✗ {ep} 成品语音准备失败：{r.get('error')}", self.log_path)
            e2["tts"], e2["speech"] = t, sp2
            save_json(self.ep_dir(ep) / "episode.json", e2)
        return r

    def start_prepare_direct(self, ep, allow_install=True):
        """把成品语音的前置工序丢进独立线程。返回 True=已起，False=已在跑 / 状态不该起。

        为什么不直接调 `prepare_direct`：它可能要跑十几分钟（装识别环境），
        而 `tick()` 每 10 秒转一圈、还握着全局锁 —— 同步等会把整条产线冻住
        （别的期的任务轮询、看板心跳全停）。这是本技能最贵的一类错误，别改回去。
        """
        th = self._prep_threads.get(ep)
        if th and th.is_alive():
            return False
        with self.lock:
            e = self.episode(ep)
            t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
            if t.get("status") == "preparing":
                return False
            t.update({"status": "preparing", "source": "upload", "kind": "user_voice",
                      "note": "正在读取你上传的语音…", "error": None,
                      "requestedAt": now_str()})
            e["tts"] = t
            save_json(self.ep_dir(ep) / "episode.json", e)

        def worker():
            try:
                self.prepare_direct(ep, allow_install=allow_install,
                                    cb=lambda m: self._prep_note(ep, m))
            except Exception as ex:                            # noqa: BLE001
                log(f"  ✗ {ep} 成品语音准备异常：{ex}", self.log_path)
                try:
                    with self.lock:
                        e = self.episode(ep)
                        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
                        t.update({"status": "failed", "error": str(ex)[:300],
                                  "finishedAt": now_str()})
                        e["tts"] = t
                        save_json(self.ep_dir(ep) / "episode.json", e)
                except Exception:                              # noqa: BLE001
                    pass
            finally:
                try:
                    self.rebuild_state(ep)
                except Exception:                              # noqa: BLE001
                    pass

        th = threading.Thread(target=worker, daemon=True, name=f"prep-{ep}")
        self._prep_threads[ep] = th
        th.start()
        return True

    def _prep_note(self, ep, msg):
        """把进度写进 tts.note（best-effort：写不动就算了，绝不影响主流程）。"""
        try:
            with self.lock:
                e = self.episode(ep)
                t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
                if t.get("status") == "preparing":
                    t["note"] = str(msg)[:200]
                    e["tts"] = t
                    save_json(self.ep_dir(ep) / "episode.json", e)
        except Exception:                                      # noqa: BLE001
            pass

    def submit_tts(self, ep):
        """① 提交语音克隆（IndexTTS2 · 一次调用拿整条语音）。

        与镜任务不同，这一步**不进 queue.json** —— 它是流程前置，不是"可重跑的镜"。
        状态落在 episode.json 的 `tts` 字段里。
        """
        e = self.episode(ep)
        if not e:
            return False
        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
        if is_direct_voice(e):
            # 成品语音模式**没有克隆这一步**。真走到这里（老看板缓存 / 手搓请求）就是配错了，
            # 不能静默当成功 —— 落到 tts.error 上让看板看得见（否则会像"什么都没发生"）。
            # ⚠️ 已经 ready（status=done）时**只拒绝、不改状态** ——
            #    准备是成功的，别被一次误点涂成"失败"。
            if t.get("status") != "done":
                t.update({"status": "failed", "source": "upload",
                          "error": "这一期是成品语音模式（voiceMode=direct）：上传的语音直接用，"
                                   "不需要语音克隆 —— 请点「▶ 开始切割」",
                          "finishedAt": now_str()})
                self.save_ep_tts(ep, t)
            return False
        if t.get("status") in ("submitted", "running", "done"):
            return False

        script = str(e.get("script") or "").strip()
        if not script:
            t.update({"status": "failed", "error": "缺口播文案（episode.json 的 script 字段是空的）",
                      "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            return False

        voice = e.get("voice") or {}
        timbre = self._abs(ep, voice.get("timbre"))
        if not timbre or not Path(timbre).exists():
            t.update({"status": "failed", "error": f"音色样本找不到：{voice.get('timbre')}",
                      "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            return False
        emo = self._abs(ep, voice.get("emo")) if voice.get("emo") else None
        # ★ norm_emo_alpha（float）而不是 int()：本版支持 0.7/1.3 这类连续权重
        alpha = norm_emo_alpha(voice.get("emoAlpha"))

        out = self.ep_dir(ep) / "audio"
        # 🔴 2026-10-29：按引擎选流（indextts2 普通话+情绪参考 / voxcpm2 方言多语种）
        eng = tts_engine(e)
        if str(e.get("ttsLora") or "").strip():
            log(f"  ⚠ {ep} 指定了方言 LoRA（{e.get('ttsLora')}）—— 平台不校验该文件名，"
                f"写错只会静默回退，必须从平台下拉复制", self.log_path)
        dia = str(e.get("ttsDialect") or "").strip()
        if dia:
            cov = voxcpm2_coverage(dia)
            log(f"  🗣 {ep} 方言核对（{dia}）：{cov['message']}", self.log_path)
        meta = tts_engine_meta(eng)
        iso = bool(e.get("ttsIsolateAccent"))
        if iso and eng == "voxcpm2":
            log(f"  🎚 {ep} 隔离模式已开（node60 ultimate_clone=false）："
                f"音色锁住、口音交给文本；代价是语速变快 + 偶发静音", self.log_path)
        spec = TTS.build_spec(timbre, script, emo, alpha, out,
                              e.get("instanceType") or DEFAULT_INSTANCE,
                              engine=eng,
                              lora=(e.get("ttsLora") or None),
                              instruction=(e.get("ttsInstruction") or None),
                              isolate_accent=iso)
        try:
            SUB._LOG_PATH = self.log_path
            nodes = SUB.build_node_info(spec, {}, self.api_key)
        except Exception as ex:                                 # noqa: BLE001
            t.update({"status": "failed", "error": f"音色上传失败：{ex}", "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            return False

        res = SUB.create_task_raw(self.api_key, spec["workflowId"], nodes, spec["instanceType"])
        code = str(res.get("code"))
        if code == "0":
            data = res.get("data") or {}
            tid = str(data.get("taskId") if isinstance(data, dict) else data)
            t.update({"status": "submitted", "taskId": tid, "error": None,
                      "requestedAt": now_str(),
                      "expected": round(TTS.syllables(script) / float(meta.get("speed") or 4.8), 1),
                      "engine": eng, "engineLabel": meta["label"],
                      "outDir": str(out)})
            self.save_ep_tts(ep, t)
            log(f"  🎙 {ep} 语音克隆已提交 · taskId={tid} · 引擎={eng}"
                f"（文案 {len(script)} 字 / 预估 {t['expected']}s）", self.log_path)
            return True

        msg = str(res.get("msg") or res)
        if code in RETRY_CODES:
            t.update({"status": None, "note": f"第 {code} {RETRY_CODES[code]}，下一轮重试：{msg[:120]}"})
            self.degraded = True
            self.save_ep_tts(ep, t)
            log(f"  ⚠ {ep} 语音克隆遇到 {code} {RETRY_CODES[code]} → 降级串行、稍后重试",
                self.log_path)
            return False
        if code in BLOCKING_CODES:
            self.paused = True
            t.update({"status": "failed", "failCode": code,
                      "error": f"{BLOCKING_CODES[code]}（code={code}）：{msg[:200]}",
                      "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            log(f"  ⛔ {ep} 语音克隆 code={code} {BLOCKING_CODES[code]} → 暂停队列", self.log_path)
            return False
        t.update({"status": "failed", "error": f"提交失败 code={code}：{msg[:250]}",
                  "finishedAt": now_str()})
        self.save_ep_tts(ep, t)
        log(f"  ✗ {ep} 语音克隆提交失败 code={code}：{msg[:200]}", self.log_path)
        return False

    def tick_tts(self, ep):
        """轮询语音克隆 → 下载 → **自动跑切割规划** → 阶段置 cuts（等用户确认）"""
        e = self.episode(ep)
        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
        if t.get("status") not in ("submitted", "running") or not t.get("taskId"):
            return
        try:
            status = SUB.get_status(self.api_key, t["taskId"])
        except Exception as ex:                                 # noqa: BLE001
            emsg = str(ex)
            # 🔴 同上：807 说明这条克隆任务在平台上已被取消/删除，不能再无限等
            if "code=807" in emsg or "TASK_NOT_FOUND" in emsg.upper():
                nf = int(t.get("notFoundCount") or 0) + 1
                t["notFoundCount"] = nf
                if nf >= 2:
                    t.update({"status": "failed", "finishedAt": now_str(),
                              "error": "语音克隆任务在平台上已不存在（807 TASK_NOT_FOUND）"
                                       "—— 通常是在平台侧手动取消或删除了该任务，请重新生成语音"})
                    self.save_ep_tts(ep, t)
                    log(f"  ✗ {ep} 语音克隆任务已不存在（807），判为失败", self.log_path)
                    return
                t["note"] = "查询不到该任务（807 TASK_NOT_FOUND），下一轮再确认一次…"
                self.save_ep_tts(ep, t)
                return
            t["note"] = f"状态查询异常（继续等）：{emsg[:120]}"
            self.save_ep_tts(ep, t)
            return
        if status in ("RUNNING", "QUEUED", "PENDING"):
            t["status"] = "running"
            self.save_ep_tts(ep, t)
            return
        if status != "SUCCESS":
            t.update({"status": "failed", "error": f"任务状态 {status}（未产出音频）",
                      "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            log(f"  ✗ {ep} 语音克隆失败：{status}", self.log_path)
            return

        try:
            outs = SUB.get_outputs(self.api_key, t["taskId"])
        except Exception as ex:                                 # noqa: BLE001
            t["note"] = f"取产出异常（下一轮重试）：{str(ex)[:120]}"
            self.save_ep_tts(ep, t)
            return
        rank = {".flac": 0, ".wav": 1, ".m4a": 2, ".aac": 2, ".mp3": 3, ".ogg": 3}
        cand = sorted([o for o in (outs or []) if o.get("fileUrl")],
                      key=lambda o: rank.get(Path(str(o["fileUrl"]).split("?")[0]).suffix.lower(), 9))
        if not cand:
            t.update({"status": "failed", "error": "outputs 为空（没有音频产出）",
                      "finishedAt": now_str()})
            self.save_ep_tts(ep, t)
            return

        out = Path(t.get("outDir") or (self.ep_dir(ep) / "audio"))
        out.mkdir(parents=True, exist_ok=True)
        o = cand[0]
        ext = Path(str(o["fileUrl"]).split("?")[0]).suffix or ".flac"
        dst = out / f"clone{ext}"
        try:
            SUB.download(o["fileUrl"], dst)
        except Exception as ex:                                 # noqa: BLE001
            t["note"] = f"下载失败（下一轮重试）：{str(ex)[:120]}"
            self.save_ep_tts(ep, t)
            return

        real = audio_duration(str(dst))
        exp = float(t.get("expected") or 0)
        # 🔴 静音兜底（2026-11-13 实锤）：隔离模式偶发「SUCCESS + 时长正常 + 全静音」
        #    （实测 rms -85.1dBFS，重跑一次即好）。看板这条路不自动重花钱，
        #    所以**如实判失败**让用户点重跑 —— 绝不能把静音条当成功往下切段。
        if is_silent(str(dst)):
            lvl = audio_rms_db(str(dst))
            t.update({"status": "failed", "silent": True,
                      "rmsDb": round(lvl or -99, 1), "finishedAt": now_str(),
                      "error": f"这次产出是静音（rms {lvl:.1f}dBFS）—— 隔离模式已知偶发，"
                               f"点「重新生成语音」再跑一次即可（多数一次就好）"
                      if lvl is not None else "这次产出是静音 —— 请重新生成语音"})
            self.save_ep_tts(ep, t)
            log(f"  ✗ {ep} 语音克隆产出静音（rms {lvl if lvl is None else round(lvl,1)}dBFS）"
                f"→ 判失败，请重新生成", self.log_path)
            return
        t.update({"status": "done", "file": self._rel(self.ep_dir(ep), dst),
                  "duration": round(real, 3), "finishedAt": now_str(),
                  "costCoin": o.get("consumeCoin"), "costTimeSec": o.get("taskCostTime")})
        log(f"  ✓ {ep} 语音克隆完成 · {dst.name} · {real:.2f}s"
            + (f"（预估 {exp}s，比值 {real / exp:.2f}）" if exp else ""), self.log_path)
        if exp and real / exp < 0.8:
            log(f"  ⚠ 实测明显短于预估 → 可能被 max_mel_tokens 截断，请亲听确认", self.log_path)
            t["truncated"] = True
        self.save_ep_tts(ep, t)

        # ---- 自动跑切割规划（只出方案，不落盘、不提交）----
        try:
            r = PC.plan(str(dst), str(e.get("script") or ""), verbose=False,
                        asr=self._find_asr(ep))
            e2 = self.episode(ep)
            e2["cuts"] = {"confirmed": False, "plan": r, "plannedAt": now_str()}
            e2["audio"] = {"mode": "full_track", "file": self._rel(self.ep_dir(ep), dst),
                           "duration": round(real, 3)}
            e2["audioMode"] = "full_track"
            e2["stage"] = "cuts"
            save_json(self.ep_dir(ep) / "episode.json", e2)
            log(f"  ✂ {ep} 切割方案：{r['total']:.2f}s → {len(r['segments'])} 段"
                + ("（⚠ 有硬切，需人工确认）" if r["hardCut"] else ""), self.log_path)
        except Exception as ex:                                 # noqa: BLE001
            log(f"  ✗ {ep} 切割规划失败：{ex}", self.log_path)
            t["planError"] = str(ex)[:300]
            self.save_ep_tts(ep, t)

    def replan(self, ep, text=None):
        """重新规划切割（用户改了文案 / 改了段数约束后）"""
        e = self.episode(ep)
        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
        afile = self._abs(ep, t.get("file"))
        if not afile or not Path(afile).exists():
            raise RuntimeError("还没有语音产出，无法切割")
        if text:
            e["script"] = text
            save_json(self.ep_dir(ep) / "episode.json", e)
        r = PC.plan(afile, str(e.get("script") or ""), verbose=False,
                    asr=self._find_asr(ep))
        e2 = self.episode(ep)
        e2["cuts"] = {"confirmed": False, "plan": r, "plannedAt": now_str()}
        e2["stage"] = "cuts"
        save_json(self.ep_dir(ep) / "episode.json", e2)
        return r

    def set_seg_line(self, ep, seg_id, line):
        """改某一段的口播文字（看板「✎ 改文字」，2026-09-23 加）。

        为什么要有这个入口：成品语音模式的文字是**本地反听**出来的，
        同音字 / 中英混杂（B-roll → 必剪肉）一定会有错 —— 让客户在看板上当场改掉，
        比"截图发微信 → agent 改文件 → 重新切割"这条链路快得多。

        🔴 **只在确认切割之前（stage=cuts）允许改**：
        确认之后 shots 已生成、agent 也照 line 写好了 prompt，此时改 line
        会让 prompt 里的 `<d>[Chinese] …</d>` 与 line 不再逐字一致（自检硬 FAIL）。
        要改就得整轮重来 —— 走「↻ 重新切割」，别在这里偷偷改。
        """
        if self.get_stage(ep) != "cuts":
            raise RuntimeError("切割方案已经确认了 —— 要改文字请先点「↻ 重新切割」重来一轮")
        line = str(line or "").strip()
        if not line:
            raise RuntimeError("文字不能是空的")
        with self.lock:
            e = self.episode(ep)
            c = e.get("cuts") if isinstance(e.get("cuts"), dict) else {}
            plan = c.get("plan") or {}
            segs = plan.get("segments") or []
            hit = next((s for s in segs if s.get("id") == seg_id), None)
            if not hit:
                raise RuntimeError(f"切割方案里没有 {seg_id}")
            hit["line"] = line
            hit["syllables"] = syllables(line)
            # 文字变了 → 手写的提示词必然失效（`<d>` 必须与 line 逐字一致），直接清掉逼重写。
            # 不清的话，agent 会以为"已经写好了"，直到提交被自检拦下才发现。
            stale = bool(hit.pop("promptEn", None) or hit.pop("prompt", None))
            c["plan"] = plan
            e["cuts"] = c
            # script 是全文（clone 模式喂给克隆、direct 模式只是留档）——
            # 段文字改了就跟它对齐一下，别让两份文字互相打架
            e["script"] = "".join(str(s.get("line") or "") for s in segs)
            save_json(self.ep_dir(ep) / "episode.json", e)
        log(f"  ✎ {ep} {seg_id} 文字已改（{hit['syllables']} 音节）"
            + ("，原提示词已作废、需要重写" if stale else ""), self.log_path)
        return {"segId": seg_id, "syllables": hit["syllables"], "promptCleared": stale,
                "needRewritePrompt": True}

    def confirm_cuts(self, ep, segments=None):
        """② 用户确认切割方案 → 真切音频 + 生成 shots + 阶段置 first（首段验证）"""
        e = self.episode(ep)
        c = e.get("cuts") if isinstance(e.get("cuts"), dict) else {}
        plan = c.get("plan") or {}
        if segments:                       # 允许看板传回编辑过的段（改文本/合并段）
            plan = dict(plan)
            plan["segments"] = segments
        if not plan.get("segments"):
            raise RuntimeError("还没有切割方案，先跑完语音克隆")
        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
        afile = self._abs(ep, t.get("file"))
        out = self.ep_dir(ep) / "audio"
        r = PC.write_segments(afile, plan, str(out))
        e2 = PC.to_episode(r, self.episode(ep), afile)
        e2["stage"] = "first"
        e2["cuts"] = {"confirmed": True, "plan": r, "confirmedAt": now_str()}
        save_json(self.ep_dir(ep) / "episode.json", e2)
        log(f"  ✅ {ep} 切割已确认 → {len(r['segments'])} 段，进入首段验证", self.log_path)
        return r

    def continue_all(self, ep):
        """③ 首段满意 → 把剩余段全部入队"""
        e = self.episode(ep)
        done_ids = {t.get("shotId") for t in self.queue(ep)["tasks"].values()
                    if t.get("status") in ("done", "submitted", "running", "queued")}
        ids = [sh["id"] for sh in (e.get("shots") or []) if sh["id"] not in done_ids]
        if not ids:
            return []
        added = self.enqueue(ep, ids)
        self.set_stage(ep, "h3")
        log(f"  ▶ {ep} 继续生成剩余 {len(ids)} 段：{', '.join(ids)}", self.log_path)
        return added

    def submit_first_round(self, ep, instance_type=None):
        """首段验证闸的入队决策（抽成方法，便于**不起服务、不联网**地单测）

        返回 (round_name, added)：
          "first" —— 第 1 段还没**真的提交**过 → 只入队第 1 段（省钱的探针）
          "rest"  —— 第 1 段提交成功过（钱已经花了）→ 视为"满意，继续"，剩余段全入队

        判据看**队列**（不是另立状态位 —— 状态位会被重跑/重试冲散），
        但**只认"真的提交出去过"的任务**：`taskId` 有值才算花过钱。

        🔴 2026-09-20 修正（真实踩过）：以前判据是"队列里有没有 shot1 的任务"，
        于是**提交前就被自检拦下**的失败任务（没有 taskId、一分钱没花）也会被当成
        "首段已跑过" → 下一次点击直接**跳过首段验证闸、把剩余段全部入队**。
        实际事故：用户先点了一次「生成首段」，被"缺提示词"闸拦下（产生一条 failed）
        → agent 补完提示词后他再点 → 3 段一起提交，**省钱的那道闸被静默绕过**。
        """
        e = self.episode(ep)
        shots = e.get("shots") or []
        if not shots:
            raise RuntimeError("还没有 shots —— 请先确认切割方案")
        first_id = shots[0]["id"]
        started = any(t.get("shotId") == first_id and str(t.get("taskId") or "").strip()
                      for t in self.queue(ep)["tasks"].values())
        if not started:
            if instance_type:
                e["instanceType"] = instance_type
                save_json(self.ep_dir(ep) / "episode.json", e)
            self.paused = False
            return "first", self.enqueue(ep, [first_id], instance_type)
        return "rest", self.continue_all(ep)

    # ---------- 入队 ----------
    def next_vid(self, ep, shot_id):
        q = self.queue(ep)
        used = [vid_num(t.get("vid")) for t in q["tasks"].values()
                if t.get("shotId") == shot_id]
        return f"v{max(used) + 1 if used else 1}"

    def enqueue(self, ep, shot_ids, instance_type=None, mode=None):
        e = self.episode(ep)
        if not e:
            raise RuntimeError(f"找不到 {ep} 的 episode.json")
        if mode:
            e["audioMode"] = mode
            (e.setdefault("audio", {}))["mode"] = mode
            save_json(self.ep_dir(ep) / "episode.json", e)
        inst = instance_type or e.get("instanceType") or DEFAULT_INSTANCE
        if inst not in INSTANCE_TYPES:
            inst = DEFAULT_INSTANCE
        e["instanceType"] = inst
        save_json(self.ep_dir(ep) / "episode.json", e)

        q = self.queue(ep)
        added = []
        for sid in shot_ids:
            key = f"{sid}__{self.next_vid(ep, sid)}"
            q["tasks"][key] = {
                "key": key, "shotId": sid, "vid": key.split("__")[1],
                "status": "queued", "taskId": None, "instanceType": inst,
                "createdAt": now_str(), "submittedAt": None, "finishedAt": None,
                "file": None, "error": None, "costCoin": None, "costTimeSec": None,
                "retries": 0, "failCode": None, "note": "",
            }
            added.append(key)
        self.save_queue(ep, q)
        self.rebuild_state(ep)
        return added

    # ---------- 状态投影 ----------
    def rebuild_state(self, ep):
        e = self.episode(ep)
        if not e:
            # 🔴 只读路径不能有副作用：看板/接口访问了一个不存在的期时，
            #    绝不能凭空建目录、更不能写进历史索引（曾经踩过）
            return {"episode": ep, "client": self.client, "shots": [],
                    "heartbeat": now_str(), "updatedAt": now_str(),
                    "stage": "tts", "stageLabel": STAGE_LABEL["tts"],
                    "voiceMode": "clone", "speech": None,
                    "audioMode": "full_track", "instanceType": DEFAULT_INSTANCE,
                    "banners": [], "merge": {"status": "idle", "order": [],
                                             "output": None, "history": []}}
        q = self.queue(ep)
        st = self.state(ep)
        shots = []
        for sh in e.get("shots") or []:
            vers = []
            for t in q["tasks"].values():
                if t.get("shotId") != sh.get("id"):
                    continue
                prog = ""
                if t["status"] in ("submitted", "running") and t.get("submittedAt"):
                    try:
                        t0 = time.mktime(time.strptime(t["submittedAt"], "%Y-%m-%d %H:%M:%S"))
                        mins = max(0, int((time.time() - t0) // 60))
                        prog = f"已等 {mins} 分" + ("（长任务正常，最多 90 分）" if mins >= 15 else "")
                    except Exception:                           # noqa: BLE001
                        prog = "生成中"
                vers.append({
                    "vid": t["vid"], "key": t["key"], "status": t["status"],
                    "file": t.get("file"), "taskId": t.get("taskId"),
                    "instanceType": t.get("instanceType"),
                    "createdAt": t.get("createdAt"), "finishedAt": t.get("finishedAt"),
                    "costCoin": t.get("costCoin"), "costTimeSec": t.get("costTimeSec"),
                    "error": t.get("error"), "progress": prog,
                    "retries": t.get("retries", 0),
                    "qc": t.get("qc"),                    # 抽帧自检报告（防字幕/防背景漂移）
                })
            vers.sort(key=lambda x: vid_num(x["vid"]))
            prev = st.get("selectedVersion") if isinstance(st, dict) else None
            done = [v for v in vers if v["status"] == "done"]
            sel = prev if any(v["vid"] == prev for v in done) else (done[-1]["vid"] if done else None)
            shots.append({
                "id": sh.get("id"), "label": sh.get("label"), "line": sh.get("line"),
                "durationSec": sh.get("durationSec"), "syllables": sh.get("syllables"),
                  "promptSource": BP.prompt_source(e, sh),
                  # 🔴 2026-09-18：给看板「点『✍ 提示词就绪』一键复制」用。
                  #    与提交时实际送进 node 95 的文本**同源**（过 finalize_prompt 剥引号、
                  #    **不回退模板**）；没手写 prompt 时是空串 → 看板保持不可点。
                  "promptText": BP.prompt_export(e, sh),
                  "selectedVersion": sel, "versions": vers,
            })

        bans = []
        a = self.account()
        if self.paused:
            bans.append({"kind": "err", "html":
                         "<b>生成队列已暂停：账号欠费或额度不足（错误码 414）。</b><br>"
                         "充值/续费后在技能里说一句「继续生成」，队列会从断点接上，不会重复扣费。"})
        if self.degraded or a.get("lastConcurrencyFail"):
            when = a.get("lastConcurrencyFail")
            bans.append({"kind": "warn", "html":
                         "<b>并发额度不够，已自动改成一条一条跑。</b>"
                         "常见原因是会员到期或同时跑的任务太多 —— 续费后可以再开并发。"
                         + (f"<br><span class='sub'>上次：{when}</span>" if when else "")})
        exp = a.get("expireDate")
        if exp:
            try:
                import datetime as _dt
                left = (_dt.date.fromisoformat(str(exp)) - _dt.date.today()).days
                if 0 <= left <= 5:
                    bans.append({"kind": "warn", "html":
                                 f"<b>客户会员将在 {left} 天后到期（{exp}）。</b>到期后并发会受限，"
                                 f"超时任务可能提交失败。"})
            except Exception:                                   # noqa: BLE001
                pass

        stage = self.get_stage(ep)
        t = e.get("tts") if isinstance(e.get("tts"), dict) else {}
        c = e.get("cuts") if isinstance(e.get("cuts"), dict) else {}
        # 成品语音模式下阶段①不是"生成语音"而是"读取你上传的语音"，标语得跟着改，
        # 否则客户看着"正在生成语音"会以为系统偷偷用了别的音色。
        vmode = voice_mode(e)
        slabel = ("① 准备语音中" if (stage == "tts" and vmode == "direct")
                  else STAGE_LABEL.get(stage, stage))
        sp = e.get("speech") if isinstance(e.get("speech"), dict) else None
        st.update({
            "episode": ep, "client": self.client,
            "heartbeat": now_str(), "updatedAt": now_str(),
            "stage": stage, "stageLabel": slabel,
            "voiceMode": vmode,
            # 🔴 2026-10-29：语音引擎也要下发 —— 看板要能看出这一期走的是哪条克隆流
            #    （普通话/情绪参考 vs 方言），否则客户听出"方言不地道"时无从判断是不是选错了引擎
            "ttsEngine": tts_engine(e),
            "ttsEngineLabel": tts_engine_meta(tts_engine(e))["label"],
            "ttsDialect": e.get("ttsDialect") or "",
            # speech.text（全文）不下发 —— 看板要的是每段的 line，重复传一遍纯属浪费
            "speech": ({k: v for k, v in sp.items() if k != "text"} if sp else None),
            "script": e.get("script") or "",
            "aspectRatio": e.get("aspectRatio") or "",
            "hostImage": (e.get("images") or {}).get("host") or "",
            "voice": e.get("voice") or {},
            "tts": {k: v for k, v in t.items() if k != "outDir"},
            "cuts": {"confirmed": bool(c.get("confirmed")),
                     "plan": c.get("plan"), "plannedAt": c.get("plannedAt")},
            "audioMode": e.get("audioMode") or (e.get("audio") or {}).get("mode") or "full_track",
            "instanceType": e.get("instanceType") or DEFAULT_INSTANCE,
            "shots": shots, "banners": bans,
            "merge": st.get("merge") or {"status": "idle", "order": [], "output": None, "history": []},
        })
        # 🔴 2026-09-18：**落盘是缓存，不是接口成败的条件**。
        #    rebuild_state 会被**只读接口**调用：/api/state（见下方路由）和看板首页 `/`。
        #    此刻返回值 st 已经构造完毕，写盘纯属顺手缓存；一旦写失败（Windows 杀毒软件 /
        #    搜索索引服务瞬时锁住新文件 → PermissionError），**绝不能把整个只读接口判成失败**。
        #    实测症状：/api/state 返 {"ok": false, "error": "[Errno 13] Permission denied: …"}，
        #    看板拿不到状态、显示成「0 镜」。紧邻的 board.html 离线快照本来就是 best-effort，
        #    这里跟它对齐。`save_json` 自身已带短重试，这里是最后一层兜底。
        try:
            save_json(self.ep_dir(ep) / "state.json", st)
        except Exception as ex:                                 # noqa: BLE001
            log(f"! state.json 落盘失败（不影响接口返回，下次重建）：{ex}", self.log_path)
        try:
            self.touch_index(ep, st)
        except Exception as ex:                                 # noqa: BLE001
            log(f"! 索引更新失败（不影响接口返回）：{ex}", self.log_path)
        try:
            (self.ep_dir(ep) / "board.html").write_text(
                board_ui.offline_page(st, "后台进程当前没有运行"),
                encoding="utf-8")
        except Exception:                                       # noqa: BLE001
            pass
        return st

    def touch_index(self, ep, st=None):
        st = st or self.state(ep)
        idx = self.index()
        shots = st.get("shots") or []
        item = {
            "episode": ep,
            "createdAt": (self.episode(ep).get("createdAt") or "")[:16],
            "shotCount": len(shots),
            "doneCount": sum(1 for s in shots if any(v["status"] == "done" for v in s["versions"])),
            "updatedAt": now_str(),
        }
        for i, x in enumerate(idx["episodes"]):
            if x.get("episode") == ep:
                idx["episodes"][i] = item
                break
        else:
            idx["episodes"].append(item)
        idx["episodes"].sort(key=lambda x: x.get("updatedAt") or "", reverse=True)
        self.save_index(idx)

    def sync_index(self, force=False):
        """让历史索引与 episodes/ 目录对齐（幂等、便宜）。

        解决两类真实故障：
          · index.json 丢了 / 被手工改坏 / 客户直接拷了一个期目录进来 → 历史里看不到
          · 索引里残留已经不存在（或已移出历史）的期 → 点进去是空白
        非强制模式下先做一次集合比较，一致就直接返回（每个 tick 调用几乎零成本）。
        """
        vis = self.episodes()
        idx = self.index()
        if self.empty:                 # 空态：没有客户，没有历史，什么都不用对齐
            return idx
        have = [x.get("episode") for x in idx["episodes"]]
        if not force and set(have) == set(vis):
            return idx
        for e in vis:
            try:
                self.touch_index(e)
            except Exception as ex:                             # noqa: BLE001
                log(f"! 索引登记 {e} 失败（已跳过）：{ex}", self.log_path)
        idx = self.index()
        kept = [x for x in idx["episodes"] if x.get("episode") in set(vis)]
        if len(kept) != len(idx["episodes"]):
            idx["episodes"] = kept
            # 🔴 2026-09-18：sync_index 也被只读接口 /api/state 调用，落盘同样只是副作用。
            try:
                self.save_index(idx)
            except Exception as ex:                             # noqa: BLE001
                log(f"! 索引落盘失败（不影响接口返回，下次会重对齐）：{ex}", self.log_path)
        return idx

    def inflight_count(self, ep):
        """这一期还有多少条在「排队 / 生成中」（删历史前要拦一下：任务已经花钱了）"""
        q = self.queue(ep)
        return sum(1 for t in q["tasks"].values() if t.get("status") in INFLIGHT)

    # ---------- 提交 ----------
    def submit_one(self, ep, task):
        e = self.episode(ep)
        shot = next((s for s in (e.get("shots") or []) if s.get("id") == task["shotId"]), None)
        if not shot:
            self.fail(ep, task, f"episode.json 里找不到镜头 {task['shotId']}")
            return False
        mode = "full_track"          # 本版音频恒为「克隆音轨切片 → 1:1 复用」
        base = self.ep_dir(ep)

        # prompt 优先取 agent 手写（shot.promptEn，由 h3-prompt-writing 产出）；
        # 没写才回退模板 —— 回退也按单图槽构造
        raw_prompt = BP.prompt_of(e, shot, mode, 1)
        # 🔴 强制剥引号（字幕元凶，2026-09-18 实锤）：手写/模板两条路**都过这一道**。
        #    引号不发声，音频是 1:1 复用的成品音轨 → 剥掉不影响口型/时长/内容。
        prompt, nq = BP.finalize_prompt(raw_prompt)
        if nq:
            log(f"  ⚠ {task['key']} 存档提示词里有 {nq} 处引号（字幕元凶）→ 提交前已自动剥掉",
                self.log_path)
        nodes = BP.build_nodes(e, shot, mode, base)
        # 提交前机械自检（图/音缺失、槽位空、duration 与音频对不上 → 直接拦，不浪费一次提交）
        item = {"shot": shot, "prompt": prompt, "nodes": nodes, "quotesStripped": nq}
        checks = BP.self_check(e, [item], mode)
        bad = [m for lv, m in checks if lv == "FAIL"]
        if bad:
            self.fail(ep, task, "提交前自检未通过：" + "；".join(bad)[:400])
            return False
        for lv, m in checks:
            if lv == "WARN":
                log(f"  ⚠ {task['key']} {m[:160]}", self.log_path)

        spec = {
            "project": f"{self.client}-{ep}-{shot.get('id')}",
            "phase": "h3",
            "workflowId": e.get("workflowId") or H3_WORKFLOW_ID,
            "instanceType": task["instanceType"],
            "aspectRatio": e.get("aspectRatio") or "9:16",
            "durationSec": float(shot.get("durationSec") or 10),
            "prompt": prompt, "nodes": nodes,
            "outDir": str(base / "videos"),
        }
        save_json(base / "tasks" / f"{task['key']}.json", spec)

        try:
            SUB._LOG_PATH = self.log_path
            node_info = SUB.build_node_info(spec, {}, self.api_key)
        except Exception as ex:                                 # noqa: BLE001
            self.fail(ep, task, f"素材上传失败：{ex}")
            return False

        res = SUB.create_task_raw(self.api_key, spec["workflowId"], node_info, task["instanceType"])
        code = str(res.get("code"))
        if code == "0":
            data = res.get("data") or {}
            tid = data.get("taskId") if isinstance(data, dict) else data
            task["taskId"] = str(tid)
            task["status"] = "submitted"
            task["submittedAt"] = now_str()
            task["error"] = None
            task.pop("nextRetryAt", None)          # 提交成功 → 清掉退避窗口
            log(f"  ↑ 提交成功 {task['key']} → taskId={tid} ({task['instanceType']})", self.log_path)
            self.save_task(ep, task)      # ★ 立刻落盘，防"另一个 tick 以为没提交过"重复提交
            return True

        msg = str(res.get("msg") or res)
        if code in RETRY_CODES:
            task["retries"] = task.get("retries", 0) + 1
            self.degraded = True
            a = self.account()
            a["lastConcurrencyFail"] = f"{now_str()} · code={code} {msg[:120]}"
            self.save_account(a)
            if task["retries"] > MAX_RETRY_814:
                self.fail(ep, task, f"{RETRY_CODES[code]}（已重试 {task['retries']} 次仍失败）：{msg[:200]}")
            else:
                task["status"] = "queued"
                # 按时间退避重排（见 RETRY_BACKOFF_SEC 的实锤说明）：不等时间就重提 = 必然撞满重试次数
                wait = RETRY_BACKOFF_SEC * task["retries"]
                task["nextRetryAt"] = time.time() + wait
                task["note"] = f"第 {task['retries']} 次队列满，等 {int(wait)}s 后重排"
                log(f"  ⚠ {task['key']} 遇到 {code} {RETRY_CODES[code]} → 降级串行、"
                    f"{int(wait)}s 后重排（第 {task['retries']} 次）", self.log_path)
            self.save_task(ep, task)
            return False

        if code in BLOCKING_CODES:
            self.paused = True
            task["status"] = "blocked"
            task["failCode"] = code
            task["error"] = f"{BLOCKING_CODES[code]}（code={code}）：{msg[:200]}"
            log(f"  ⛔ {task['key']} code={code} {BLOCKING_CODES[code]} → 暂停整条队列", self.log_path)
            return False

        self.fail(ep, task, f"提交失败 code={code}：{msg[:250]}")
        return False

    def fail(self, ep, task, msg):
        task["status"] = "failed"
        task["error"] = msg
        task["finishedAt"] = now_str()
        log(f"  ✗ {task['key']} 失败：{msg[:200]}", self.log_path)
        self.save_task(ep, task)          # ★ 失败也要立刻落盘（否则"看着还是 queued"会被重复提交）

    # ---------- 轮询 ----------
    def _host_image(self, ep, shot=None):
        """形象照的绝对路径（抽帧自检拿它当背景灰度基准）

        ★ 2026-10-03：`shot` 给了且带 `image` 字段时**优先用它**。一支片里换机位 /
        换场景时（各镜形象照不同），灰度基准必须跟着这一镜自己的图走 —— 否则
        抽帧自检会拿别的镜的背景去比，误报「背景漂移」。不传 shot 时行为不变。
        """
        e = self.episode(ep)
        host = (str((shot or {}).get("image") or "").strip()
                or (e.get("images") or {}).get("host") or e.get("hostImage") or "")
        if not host:
            return ""
        base = self.ep_dir(ep)
        for cand in (Path(host), base / host, base.parent / host, base.parent.parent / host):
            if cand.exists():
                return str(cand)
        return ""

    def qc_check(self, ep, task, vid):
        """出片后抽帧自检（防「烧进画面的字幕」/ 防「背景漂移」）。

        `references/self-check-checklist.md` §2.5 一直把它列为**必检项**，但流程里从来
        没有这一步 —— 2026-09-18 首跑，s2_v1 的烧入字幕和 s2_v2 的背景漂移都是**用户
        先发现**的。现在每段一落盘就自检，结果写进 `queue.json` 的 `task["qc"]`，
        看板据此在卡片上打标；可疑的顺手导一张抽帧拼图供一眼确认。

        ⚠️ 自检**只是提示器**，永远不拦提交（已出的片子不该因为自检异常被丢弃）。
        """
        try:
            _e = self.episode(ep)
            _shot = next((s for s in (_e.get("shots") or [])
                          if s.get("id") == task.get("shotId")), None)
            _hp = self._host_image(ep, _shot)
            ref = CF.ref_luma_of(_hp) if _hp else None
            rep = CF.check_video(vid, ref_luma=ref, quiet=True)
        except Exception as ex:                                 # noqa: BLE001
            log(f"  ⚠ {task['key']} 抽帧自检异常（不影响出片）：{str(ex)[:140]}", self.log_path)
            return
        task["qc"] = rep
        reasons = "；".join(rep.get("reasons") or [])
        if rep.get("verdict") != "ok":
            log(f"  ⚠ {task['key']} 抽帧自检发现可疑：{reasons[:200]}", self.log_path)
            try:
                sheet = CF.make_sheet(vid, self.ep_dir(ep) / "qc" / f"{Path(vid).stem}_band.jpg")
                if sheet:
                    task["qc"]["sheet"] = f"qc/{Path(sheet).name}"
            except Exception:                                   # noqa: BLE001
                pass
        else:
            log(f"  ✓ {task['key']} 抽帧自检通过（字幕带稳定 / 背景与形象照一致）", self.log_path)

    def poll_one(self, ep, task):
        try:
            status = SUB.get_status(self.api_key, task["taskId"])
        except Exception as ex:                                 # noqa: BLE001
            emsg = str(ex)
            # 🔴 807 = APIKEY_TASK_NOT_FOUND（2026-10-21 实锤）
            #    用户在平台网页上**手动取消/删除**了任务之后，这个 taskId 就查不到了，
            #    接口回 807。以前这里一律当"临时异常，继续等" → 队列 note 会一直写
            #    「状态查询异常（继续等）：status 失败 code=807」，于是看板永远卡在
            #    running、首段验证永远不结束，客户以为看板没轮询到他的取消。
            #    现在：**连续 2 次 807 才判死**（单次网关抖动不误杀），判死后按失败落盘，
            #    理由写清楚"平台侧已不存在/被取消"，可直接点重跑。
            if "code=807" in emsg or "TASK_NOT_FOUND" in emsg.upper():
                nf = int(task.get("notFoundCount") or 0) + 1
                task["notFoundCount"] = nf
                if nf >= 2:
                    self.fail(ep, task,
                              "任务在平台上已不存在（807 TASK_NOT_FOUND）—— 通常是在平台侧"
                              "手动取消或删除了该任务；本镜记为失败，可直接点重跑")
                    return
                task["note"] = "查询不到该任务（807 TASK_NOT_FOUND），下一轮再确认一次…"
                return
            task["note"] = f"状态查询异常（继续等）：{emsg[:120]}"
            return
        if status == "SUCCESS":
            try:
                outs = SUB.get_outputs(self.api_key, task["taskId"])
            except Exception as ex:                             # noqa: BLE001
                task["note"] = f"取产出异常（下一轮重试）：{str(ex)[:120]}"
                return
            vid = None
            for o in outs or []:
                url = o.get("fileUrl")
                if not url:
                    continue
                ext = Path(str(url).split("?")[0]).suffix or ".mp4"
                dest = self.ep_dir(ep) / "videos" / f"{task['shotId']}_{task['vid']}{ext}"
                try:
                    SUB.download(url, dest)
                except Exception as ex:                         # noqa: BLE001
                    task["note"] = f"下载失败（下一轮重试）：{str(ex)[:120]}"
                    return
                vid = dest
                task["costCoin"] = o.get("consumeCoin")
                task["costTimeSec"] = o.get("taskCostTime")
                break
            if not vid:
                self.fail(ep, task, "任务成功但 outputs 为空（RH 侧没给文件）")
                return
            task["file"] = f"videos/{vid.name}"
            task["status"] = "done"
            task["finishedAt"] = now_str()
            task["error"] = None
            log(f"  ✓ {task['key']} 完成 → {vid.name} "
                f"({task.get('costTimeSec')}s / {task.get('costCoin')} 币)", self.log_path)
            self.qc_check(ep, task, vid)
            self.save_task(ep, task)      # ★ 出片即落盘（agent 直驱时调用方常忘了 save_queue）
            return
        if status in ("FAILED", "ERROR", "CANCELED"):
            # 🔴 把平台侧的**真实失败原因**扒回来落盘（2026-09-20 实锤）。
            #    以前这里只写一句"平台侧失败" —— 于是同一个 shot 被**盲重试 3 次**
            #    （白花 3 次钱），查因还得手工打接口。真实原因只有 v2 接口给
            #    （本次实测是**显存不足 OOM**，落在采样节点上）—— 具体异常名由平台给，
            #    **本文件不许写死任何异常名**（守卫测试盯着这条）。
            info: dict = {}
            try:
                info = SUB.fail_reason(self.api_key, task["taskId"]) or {}
            except Exception as ex:                             # noqa: BLE001
                info = {"queryError": str(ex)[:160]}
            code = str(info.get("errorCode") or "").strip()
            et = str(info.get("exception_type") or "").strip()
            nd = str(info.get("node_name") or "").strip()
            brief = " · ".join(x for x in ((f"code={code}" if code else ""), et,
                                           (f"node={nd}" if nd else "")) if x)
            msg = (f"任务状态 {status}（平台侧失败，不自动重试）："
                   f"{brief or info.get('errorMessage') or '平台未给出原因'}")
            task["failCode"] = code or None
            task["failReason"] = {k: info.get(k) for k in
                                  ("errorCode", "errorMessage", "exception_type", "node_name",
                                   "tracebackHead", "queryError") if info.get(k)}
            log(f"  ✗ {task['key']} 平台失败原因：{brief or info}", self.log_path)
            self.fail(ep, task, msg)
            return
        # 仍在跑
        task["status"] = "running"
        if task.get("submittedAt"):
            try:
                t0 = time.mktime(time.strptime(task["submittedAt"], "%Y-%m-%d %H:%M:%S"))
                if (time.time() - t0) > POLL_TIMEOUT_MIN * 60:
                    task["note"] = f"已超 {POLL_TIMEOUT_MIN} 分钟仍在生成（未取消，可继续等）"
            except Exception:                                   # noqa: BLE001
                pass

    # ---------- 一轮调度 ----------
    def tick(self):
        with self.lock:
            if self.empty:               # 空态：没客户就没任务，什么都不做
                return                       # 心跳由 /api/health 实时给出，不依赖 tick
            self.sync_index()                # 历史与目录对齐（集合一致时几乎零成本）
            a = self.account()
            limit = 0 if self.paused else (1 if self.degraded else max(1, int(a.get("maxConcurrent") or 1)))
            for ep in self.episodes():
                # ---- 前置阶段：语音从哪来（两条路互斥，见 h3_common.voice_mode）----
                e0 = self.episode(ep)
                t0 = e0.get("tts") if isinstance(e0.get("tts"), dict) else {}
                stage = self.get_stage(ep)
                if is_direct_voice(e0):
                    # 成品语音：没有克隆任务要提交/轮询，tick 只负责"要不要开始准备"。
                    # · 不受 `limit`（并发额度）限制 —— 本地反听不花钱、不占平台队列
                    # · failed 不自动重试：装环境 / 反听失败再自动撞一次没有意义，
                    #   交给用户点「↻ 重新读取语音」重来（看板上有按钮与错误原因）
                    if (stage == "tts" and t0.get("status") not in
                            ("preparing", "done", "failed")):
                        self.start_prepare_direct(ep)
                else:
                    if stage == "tts" and t0.get("status") not in ("submitted", "running",
                                                                  "done", "failed") and limit > 0:
                        self.submit_tts(ep)
                        e0 = self.episode(ep)
                        t0 = e0.get("tts") if isinstance(e0.get("tts"), dict) else {}
                    if t0.get("status") in ("submitted", "running"):
                        self.tick_tts(ep)

                q = self.queue(ep)
                tasks = sorted(q["tasks"].values(), key=lambda t: t.get("createdAt") or "")
                for t in tasks:
                    if t["status"] in ("submitted", "running") and t.get("taskId"):
                        self.poll_one(ep, t)
                running = sum(1 for t in tasks if t["status"] in ("submitted", "running"))
                now_ts = time.time()
                for t in tasks:
                    if running >= limit:
                        break
                    if t["status"] == "queued":
                        # 814/421 的退避窗口没到就跳过（否则每 TICK 硬撞一次，重试次数瞬间烧完）
                        if t.get("nextRetryAt") and now_ts < float(t["nextRetryAt"]):
                            continue
                        if self.submit_one(ep, t):
                            running += 1
                self.save_queue(ep, q)
                self.rebuild_state(ep)

    def loop(self):
        log(f"▶ 后台启动 · 客户={self.client} · 端口={self.port} · "
            f"key={self.api_key[:8]}****{self.api_key[-4:]}", self.log_path)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:                                   # noqa: BLE001
                log("! 调度异常（已跳过本轮）:\n" + traceback.format_exc()[:900], self.log_path)
            self._stop.wait(TICK)
        log("■ 后台已停止", self.log_path)

    def stop(self):
        self._stop.set()

    # ---------- 合并 ----------
    @staticmethod
    def _rel(base: Path, p: Path) -> str:
        """state 里存「相对于期目录」的路径。

        为什么要相对：以前这里写死 `videos/{name}`，而实际落盘位置由
        CC.pick_output 决定，两者一旦不一致，看板 /media 就会 404 ——
        表现为「合并明明成功了，看板上却什么都没有」。改成按实际位置算，
        输出到哪都不会错位。
        """
        try:
            return Path(p).resolve().relative_to(Path(base).resolve()).as_posix()
        except Exception:                                        # noqa: BLE001
            return Path(p).name

    MEDIA_EXT = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".wav", ".mp3")

    def _resolve_media(self, base: Path, f: str):
        """媒体文件回落查找：按文件名在常见位置回找一次。

        兼容老数据（成片写在期根目录、state 里却记 videos/xxx），
        避免看板出现「合并成功却播不了」。

        ⚠️ 安全线：只对**媒体后缀**回落。否则 `f=../episode.json` 这类
        路径穿越会被按文件名命中期目录里的同名文件，等于把 state /
        episode 等内部文件直接暴露出去。非媒体后缀一律返回 None。
        """
        if Path(f).suffix.lower() not in self.MEDIA_EXT:
            return None
        name = Path(f).name
        if not name:
            return None
        for cand in (base / f, base / name, base / "videos" / name):
            try:
                rp = cand.resolve()
                if rp.is_file():
                    return rp
            except Exception:                                    # noqa: BLE001
                pass
        try:
            for p in base.rglob(name):
                if p.is_file():
                    return p.resolve()
        except Exception:                                        # noqa: BLE001
            pass
        return None

    def _shot_audio_sec(self, base, sid):
        """该段「真话」到底有多长（秒）。优先读真切出来的音频切片（权威），
        读不到返回 None（调用方会回落到切割计划里的 durationSec）。"""
        if not sid:
            return None
        for name in (f"{sid}.wav", f"{sid}.flac", f"{sid}.mp3", f"{sid}.m4a"):
            p = base / "audio" / name
            if p.is_file():
                try:
                    d = audio_duration(p)
                    if d and d > 0.2:
                        return round(float(d), 3)
                except Exception:                            # noqa: BLE001
                    pass
        return None

    def do_merge(self, ep, order):
        base = self.ep_dir(ep)
        files = []
        for it in order:
            sid, vid = it.get("shotId"), it.get("vid")
            d = base / "videos"
            cands = sorted([p for p in d.glob(f"{sid}_{vid}.*")
                            if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")]) if d.is_dir() else []
            if not cands:
                cands = sorted([p for p in d.glob(f"{sid}_*.*")
                                if p.suffix.lower() in (".mp4", ".mov", ".mkv", ".webm")]) if d.is_dir() else []
            if not cands:
                raise RuntimeError(f"找不到 {sid} 的 {vid} 视频文件")
            files.append(cands[-1])
        vdir = base / "videos"
        vdir.mkdir(parents=True, exist_ok=True)
        out = CC.pick_output(vdir)
        st = self.state(ep)
        st["merge"] = {"status": "running", "order": order, "output": None,
                       "history": (st.get("merge") or {}).get("history", [])}
        save_json(base / "state.json", st)
        # ★ 尾部静音裁剪：H3 出片时视频轨被补到与「被音频 VAE 拉长过的音轨」等长，
        #   于是每段尾部固定多出 ~1.85s 纯静音（实测：11.26s 的段出片 12.958s，
        #   真话 11.075s 就讲完了）。5 段拼起来 ≈ 9s 死气。
        #   裁点 = 该段音频真实时长 + TAIL_PAD，只切静音、一个字不动。
        dmap = {s.get("id"): s.get("durationSec") for s in (st.get("shots") or [])}
        limits = [self._shot_audio_sec(base, it.get("shotId")) or dmap.get(it.get("shotId"))
                  for it in order]
        stats = {}
        try:
            res, _re = CC.concat(files, out, quiet=True, limits=limits, stats=stats)
        except SystemExit as ex:                                # CC.die 会 sys.exit
            st["merge"]["status"] = "failed"
            st["merge"]["error"] = str(ex)
            save_json(base / "state.json", st)
            raise RuntimeError(str(ex))
        st = self.state(ep)
        trims = stats.get("trim") or []
        saved = sum(r["before"] - r["after"] for r in trims if r.get("after"))
        st["merge"] = {
            "status": "done", "order": order, "output": self._rel(base, res),
            "trim": trims, "trimSavedSec": round(saved, 2) if saved else 0,
            "history": (st.get("merge") or {}).get("history", []) + [
                {"file": self._rel(base, res), "at": now_str(), "n": len(files),
                 "trimSavedSec": round(saved, 2) if saved else 0}],
        }
        save_json(base / "state.json", st)
        e = self.episode(ep)
        e["merge"] = {"lastOrder": order, "output": res.name}
        save_json(base / "episode.json", e)
        log(f"  🎬 合并完成 {res.name}（{len(files)} 条"
            + (f"，顺手裁掉 {saved:.1f}s 尾部静音" if saved > 0 else "") + "）",
            self.log_path)
        return self._rel(base, res)

    # ---------- 删期 ----------
    def delete_episode(self, ep, purge=False):
        """purge=False → 移出历史（视频留在硬盘上，落 .hidden 标记）
           purge=True  → 连目录和视频一起删，空间真的释放

        🔴 2026-11-07 安全整改：不再摘宿主的批量删除守卫变量 → 删到阈值时
           `Path.unlink()` / `rmtree` 会抛 `SystemExit(1)`。**这是用户的主动操作，
           删不掉必须如实报错**（不能像临时文件那样静默放过），但也**绝不能让它
           打死整个看板进程** —— 所以这里接住 SystemExit 转成可读的失败返回。
        """
        d = self.ep_dir(ep)
        try:
            if purge and d.is_dir():
                safe_rmtree(d)
                if d.exists():
                    return {"ok": False, "error": "目录没删干净（可能被占用，"
                            "或被宿主的批量删除守卫拦下）—— 关掉看板后手动删这个目录即可："
                            f"{d}"}
            elif d.is_dir():
                # 标记 + 清掉这几个「属于看板」的文件；episode.json 与 videos/ 一律不动
                (d / HIDDEN_MARK).write_text(now_str(), encoding="utf-8")
                for f in ("state.json", "queue.json", "board.html"):
                    safe_unlink(d / f)
        except (Exception, SystemExit) as ex:                   # noqa: BLE001
            return {"ok": False, "error": f"删除失败：{ex or '被宿主的删除守卫拦下'} —— "
                    "数据没丢，关掉看板后手动删除该目录即可"}
        idx = self.index()
        idx["episodes"] = [x for x in idx["episodes"] if x.get("episode") != ep]
        self.save_index(idx)
        return {"ok": True}

    def unhide_episode(self, ep):
        """把「移出历史」的期找回来（客户想恢复到历史列表时用）"""
        m = self.ep_dir(ep) / HIDDEN_MARK
        if m.exists():
            try:
                m.unlink()
            except (Exception, SystemExit) as ex:               # noqa: BLE001
                return {"ok": False, "error": f"恢复失败：{ex or '被宿主的删除守卫拦下'}"}
        self.touch_index(ep)
        return {"ok": True}

    def boot(self, ep=None):
        eps = self.episodes()
        ep = ep or self.current or (eps[-1] if eps else "")
        self.current = ep
        if not self.empty:
            self.sync_index(force=True)      # 全量对齐：索引丢了也能自愈
        idx = self.index()
        st = self.rebuild_state(ep) if ep else self.rebuild_state("")
        return {
            "state": st,
            "account": self.account_public(),
            "history": idx["episodes"],
            "hidden": self.hidden_episodes(),
            "currentEpisode": ep,
            # 空态：客户刚拿到包还没建档案 → 看板渲染「建客户引导页」而不是空白网格
            "setup": {"needed": self.empty, "clientsDir": str(clients_dir())},
            "config": {"defaultInstance": DEFAULT_INSTANCE, "workflowId": WORKFLOW_ID,
                       "tick": TICK, "port": self.port},
        }


# ==================================================================== HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "H3Studio/1.0"
    studio = None

    def log_message(self, *a):                                  # 静音默认访问日志
        pass

    # ---- 工具 ----
    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _text(self, s, code=200, ctype="text/html; charset=utf-8"):
        b = s.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:                                       # noqa: BLE001
            return {}

    def _q(self):
        return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # ---- 来源校验（2026-11-07 安全整改）----
    def _origin_ok(self):
        """只认**本机回环 + 本端口**的来源，挡住两类真实攻击：

        · **DNS rebinding**：外部域名解析到 127.0.0.1 后，浏览器会把请求当同源发给看板
          → 此时 `Host` 是那个外部域名，不是 127.0.0.1/localhost → 这里直接 403。
        · **CSRF**：别的网页用 `<form>`/`fetch` 朝 `http://127.0.0.1:8787/api/...` 发 POST
          （表单提交不需要 CORS 预检）→ 有 `Origin` 且不是本机就 403。

        看板是给「本机浏览器打开的那一个页面」用的，跨站来的请求一律没理由放行。
        """
        port = self.server.server_address[1]
        allow = {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}
        host = (self.headers.get("Host") or "").strip().lower()
        if host and host not in allow:
            return False
        org = (self.headers.get("Origin") or "").strip().lower()
        if org and org not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return False
        # 顺带堵掉「别的站点发起的子资源请求」（现代浏览器都会带这个头）
        if (self.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
            return False
        return True

    def _deny_cross_site(self):
        if self._origin_ok():
            return False
        self._json({"ok": False, "error": "只接受本机看板页面发来的请求"}, 403)
        return True

    # ---- GET ----
    def do_GET(self):                                           # noqa: N802
        if self._deny_cross_site():
            return
        s = self.studio
        path = urllib.parse.urlparse(self.path).path
        q = self._q()
        ep = (q.get("ep") or [""])[0]
        try:
            if path in ("/", "/index.html"):
                return self._text(board_ui.render(s.boot(ep)))
            if path == "/api/state":
                s.sync_index()                       # 只读接口也要让历史是完整的
                e = ep or s.current
                # ⚠️ 不能写成 rebuild_state(e) if e else {} —— 没有期时看板会拿到空对象，
                #    JS 一读 st.shots 就炸。rebuild_state 对空期会返回完整骨架。
                st = s.rebuild_state(e)
                idx = s.index()
                return self._json({"ok": True, "state": st, "account": s.account_public(),
                                   "history": idx["episodes"], "currentEpisode": e,
                                   "hidden": s.hidden_episodes(),
                                   "setup": {"needed": s.empty,
                                             "clientsDir": str(clients_dir())},
                                   "config": {"defaultInstance": DEFAULT_INSTANCE,
                                              "workflowId": WORKFLOW_ID, "tick": TICK,
                                              "port": s.port}})
            if path == "/api/history":
                return self._json({"ok": True, "history": s.index()["episodes"],
                                   "hidden": s.hidden_episodes()})
            if path == "/api/health":
                q2 = json.dumps({})
                cnt = {"queued": 0, "running": 0, "done": 0, "failed": 0}
                for e in s.episodes():
                    for t in s.queue(e)["tasks"].values():
                        st = t.get("status")
                        if st in cnt:
                            cnt[st] += 1
                        elif st in ("submitted",):
                            cnt["running"] += 1
                        elif st in ("blocked",):
                            cnt["failed"] += 1
                return self._json({"ok": True, "heartbeat": now_str(), "pid": os.getpid(),
                                   "paused": s.paused, "degraded": s.degraded,
                                   "counts": cnt, "client": s.client, "port": s.port})
            if path == "/media":
                f = (q.get("f") or [""])[0]
                e = ep or s.current
                base = s.ep_dir(e).resolve()
                # /media 只服务媒体文件：期目录里的 episode.json / state.json / queue.json
                # 属于内部数据（含客户名、提示词等信息），不对外提供。
                if Path(f).suffix.lower() not in Studio.MEDIA_EXT:
                    return self._json({"ok": False, "error": "文件不存在"}, 404)
                target = (base / f).resolve()
                if not str(target).startswith(str(base)) or not target.is_file():
                    target = s._resolve_media(base, f)
                if target is None or not str(target).startswith(str(base)) or not target.is_file():
                    return self._json({"ok": False, "error": "文件不存在"}, 404)
                ctype = {".mp4": "video/mp4", ".mov": "video/quicktime",
                         ".webm": "video/webm"}.get(target.suffix.lower(), "application/octet-stream")
                total = target.stat().st_size
                start, end = 0, total - 1
                rng = (self.headers.get("Range") or "").strip()
                if rng.startswith("bytes="):
                    # 支持 Range：没有它，浏览器拖动进度条就得把整个文件重新下载一遍
                    try:
                        a, _, b = rng[6:].partition("-")
                        if a.strip():
                            start = int(a.strip())
                        if b.strip():
                            end = min(int(b.strip()), total - 1)
                        if start < 0 or start >= total or end < start or end >= total:
                            start, end = 0, total - 1
                    except Exception:                            # noqa: BLE001
                        start, end = 0, total - 1
                length = max(0, end - start + 1)
                with target.open("rb") as fh:
                    fh.seek(start)
                    chunk = fh.read(length)
                code = 206 if (start > 0 or end < total - 1) else 200
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(chunk)))
                if code == 206:
                    self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(chunk)
                return
            return self._json({"ok": False, "error": "未知路径"}, 404)
        except Exception as ex:                                 # noqa: BLE001
            return self._json({"ok": False, "error": f"{ex}"}, 500)

    # ---- POST ----
    def do_POST(self):                                          # noqa: N802
        if self._deny_cross_site():
            return
        s = self.studio
        path = urllib.parse.urlparse(self.path).path
        b = self._body()
        ep = b.get("ep") or s.current
        # 空态：还没有客户档案 → 任何写操作都拒绝。
        # ⚠️ 必须挡在这里：空态下 ep 是空串，ep_dir("") 会退化成 clients/episodes/，
        #    放行的话会凭空建出 clients/episodes/ 并在里面写 episode.json（污染技能包）。
        if s.empty and path != "/api/stop":
            return self._json({"ok": False, "error": "还没有客户档案，"
                               "先在 WorkBuddy 里说一句「帮我建客户」再回来操作"}, 400)
        try:
            if path == "/api/submit":
                # 四阶段：还没语音就先跑语音；切割方案没确认就拦下（这一步不能自动跳过）
                stage = s.get_stage(ep)
                if stage == "tts":
                    if is_direct_voice(s.episode(ep)):
                        # 成品语音模式：这一步是「读取上传的语音 + 出切割方案」，
                        # 本地活儿、不花钱 —— 丢线程跑（可能要装识别环境，几分钟）
                        ok = s.start_prepare_direct(ep)
                        s.rebuild_state(ep)
                        t = s.episode(ep).get("tts") or {}
                        if t.get("status") == "failed":
                            return self._json({"ok": False, "stage": "tts",
                                               "error": t.get("error") or "读取语音失败"}, 400)
                        return self._json({"ok": True, "stage": "tts", "submitted": ok,
                                           "direct": True,
                                           "hint": "正在读取你上传的语音并生成切割方案 —— "
                                                   "好了这里会出现「切割方案」给你确认"})
                    ok = s.submit_tts(ep)
                    e = s.episode(ep)
                    t = e.get("tts") or {}
                    if t.get("status") == "failed":
                        return self._json({"ok": False, "stage": "tts",
                                           "error": t.get("error") or "语音克隆提交失败"}, 400)
                    s.rebuild_state(ep)
                    return self._json({"ok": True, "stage": "tts",
                                       "submitted": ok, "hint": "语音克隆已提交，"
                                       "生成完会出**切割方案**让你确认"})
                if stage == "cuts":
                    p = (s.episode(ep).get("cuts") or {}).get("plan") or {}
                    n = len(p.get("segments") or [])
                    return self._json({"ok": False, "stage": "cuts",
                                       "error": f"切割方案（{n} 段）还没确认 —— "
                                       f"请先在看板上过一眼再点「确认并开始生成」"}, 409)
                if stage == "first":
                    # 首段验证闸：第 1 段没跑过 → 只跑第 1 段；跑过 → 继续剩余。
                    # 决策逻辑抽在 submit_first_round()，好让测试能脱离服务、不联网地验它。
                    try:
                        rnd, added = s.submit_first_round(ep, b.get("instanceType"))
                    except Exception as ex:                     # noqa: BLE001
                        return self._json({"ok": False, "stage": "first",
                                           "error": str(ex)}, 409)
                    s.rebuild_state(ep)
                    if rnd == "first":
                        fid = ((s.episode(ep).get("shots") or [{}])[0]).get("id")
                        return self._json({"ok": True, "stage": "first", "round": "first",
                                           "added": added,
                                           "hint": f"只跑了第 1 段（{fid}）—— "
                                                   f"看了满意再点「▶ 继续生成剩余」"})
                    return self._json({"ok": True, "stage": "h3", "round": "rest",
                                       "added": added,
                                       "hint": "首段已跑过 —— 已把剩余段全部入队"})
                e = s.episode(ep)
                ids = [sh["id"] for sh in (e.get("shots") or [])
                       if not any(t.get("shotId") == sh["id"] for t in s.queue(ep)["tasks"].values())]
                if b.get("instanceType"):
                    e["instanceType"] = b["instanceType"]
                    save_json(s.ep_dir(ep) / "episode.json", e)
                s.paused = False
                added = s.enqueue(ep, ids, b.get("instanceType"))
                return self._json({"ok": True, "stage": "h3", "added": added})
            if path == "/api/confirm_cuts":
                # ② 切割方案确认闸 —— 切错就白跑一轮 H3，所以这里必须人点一下
                segs = b.get("segments")
                try:
                    r = s.confirm_cuts(ep, segs)
                except Exception as ex:                         # noqa: BLE001
                    return self._json({"ok": False, "error": str(ex)}, 400)
                if b.get("instanceType"):
                    e = s.episode(ep)
                    e["instanceType"] = b["instanceType"]
                    save_json(s.ep_dir(ep) / "episode.json", e)
                # ⚠ 这里**故意不入队**。
                # 曾经的写法是"确认后立刻只跑第 1 段"，但那会和 agent 写提示词的时机
                # 抢跑：shots 是 confirm 这一刻才生成的，agent 还没来得及把
                # promptEn 写进去，第 1 段就被提交了 → 静默用模板 prompt。
                # 现在改成：确认 → 阶段置 first（shots 落盘）→ agent 写 promptEn
                # → 用户/agent 再点「生成首段」。
                s.rebuild_state(ep)
                n = len(s.episode(ep).get("shots") or [])
                return self._json({"ok": True, "stage": "first", "shots": n,
                                   "added": [],
                                   "needPrompts": True,
                                   "hint": f"切割已确认，共 {n} 段。agent 写好提示词后"
                                           f"点「▶ 生成首段」只跑第 1 段"})
            if path == "/api/setline":
                # 看板「✎ 改文字」：成品语音模式的文字是本地反听出来的，必有同音字/中英
                # 混杂的错，让客户当场改比来回截图快得多。只在确认切割之前允许（见 set_seg_line）。
                try:
                    r = s.set_seg_line(ep, b.get("segId"), b.get("line"))
                except Exception as ex:                         # noqa: BLE001
                    return self._json({"ok": False, "error": str(ex)}, 400)
                s.rebuild_state(ep)
                return self._json({"ok": True, **r})
            if path == "/api/replan":
                try:
                    r = s.replan(ep, b.get("script"))
                except Exception as ex:                         # noqa: BLE001
                    return self._json({"ok": False, "error": str(ex)}, 400)
                s.rebuild_state(ep)
                return self._json({"ok": True, "segments": len(r["segments"]), "plan": r})
            if path == "/api/continue":
                added = s.continue_all(ep)
                s.rebuild_state(ep)
                return self._json({"ok": True, "added": added})
            if path == "/api/rerun":
                sid = b.get("shotId")
                if not sid:
                    return self._json({"ok": False, "error": "缺 shotId"}, 400)
                added = s.enqueue(ep, [sid], b.get("instanceType"))
                return self._json({"ok": True, "added": added})
            if path == "/api/merge":
                order = b.get("order") or []
                if not order:
                    return self._json({"ok": False, "error": "没有选中任何片段"}, 400)
                out = s.do_merge(ep, order)
                # 把「顺手裁掉多少尾部静音」带回前端 —— 客户得看得见发生了什么
                mg = (s.state(ep).get("merge") or {})
                saved = mg.get("trimSavedSec") or 0
                return self._json({"ok": True, "output": out, "trimSavedSec": saved,
                                   "trimmed": len([r for r in (mg.get("trim") or [])
                                                   if r.get("after")])})
            if path == "/api/mode":
                # 本版音频恒为「音轨切片 → 1:1 复用」，不存在参考音色分支
                m = b.get("audioMode")
                if m and m != "full_track":
                    return self._json({"ok": False, "error":
                                       "本版音频恒为 1:1 复用（音轨切片），"
                                       "不支持 voice_clone —— 声音直接来自音轨本身"
                                       "（音色克隆出来的 或 用户上传的成品语音）"}, 400)
                return self._json({"ok": True, "audioMode": "full_track"})
            if path == "/api/instance":
                i = b.get("instanceType")
                if i not in INSTANCE_TYPES:
                    return self._json({"ok": False, "error": f"instanceType 只能是 {INSTANCE_TYPES}"}, 400)
                e = s.episode(ep)
                e["instanceType"] = i
                save_json(s.ep_dir(ep) / "episode.json", e)
                a = s.account()
                a["memberLevel"] = i
                s.save_account(a)
                s.rebuild_state(ep)
                return self._json({"ok": True})
            if path == "/api/account":
                a = s.account()
                # 🔴 2026-11-07：只接受白名单字段写入（以前是 `a.update(b)` 全量吞，
                #    往这里 POST 一个 apiKey 就会把它落盘到 account.json 并被状态接口回吐）。
                #    Key 只走 .apikey / config.json，**从不经过看板**。
                a.update({k: v for k, v in b.items()
                          if k in s.ACCOUNT_PUBLIC_KEYS})
                a["askedAt"] = now_str()
                s.save_account(a)
                return self._json({"ok": True, "account": s.account_public()})
            if path == "/api/delete":
                if not ep:
                    return self._json({"ok": False, "error": "缺 ep"}, 400)
                # 拦一下：这一期还有任务在排队/生成中时不许删。
                # 任务已经提交出去了（钱已经花了），删掉就会变成一个下载不回来的孤儿。
                n = s.inflight_count(ep)
                if n and not b.get("force"):
                    return self._json({"ok": False, "inflight": n, "error":
                                       f"这一期还有 {n} 条在排队/生成中，先等它们跑完再删"
                                       f"（任务已经提交出去了，删了就白花钱）"}, 409)
                r = s.delete_episode(ep, purge=bool(b.get("purge")))
                if not r.get("ok"):
                    return self._json({"ok": False, "error": r.get("error") or "删除失败"}, 500)
                if s.current == ep:
                    # ⚠️ 只能从「还在历史里的期」里挑 —— 不能回落到 s.episodes()（按目录扫），
                    # 非 purge 删除时目录还在，会把刚删掉的期又选回来，看上去像「删了没反应」。
                    left = [x.get("episode") for x in s.index()["episodes"]]
                    s.current = (left[-1] if left else "")
                return self._json({"ok": True, "purge": bool(b.get("purge"))})
            if path == "/api/unhide":
                if not ep:
                    return self._json({"ok": False, "error": "缺 ep"}, 400)
                r = s.unhide_episode(ep)
                if not r.get("ok"):
                    return self._json({"ok": False, "error": r.get("error") or "恢复失败"}, 500)
                return self._json({"ok": True})
            if path == "/api/stop":
                s.stop()
                # 必须关掉 HTTP 服务本体，否则进程还挂在 serve_forever 里
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return self._json({"ok": True, "stopping": True})
            return self._json({"ok": False, "error": "未知接口"}, 404)
        except Exception as ex:                                 # noqa: BLE001
            return self._json({"ok": False, "error": f"{ex}"}, 500)


# ==================================================================== 启动
def port_ready(port, host="127.0.0.1", timeout=0.6):
    with socket.socket() as sk:
        sk.settimeout(timeout)
        return sk.connect_ex((host, port)) == 0


def main():
    ap = argparse.ArgumentParser(description="H3 通用版常驻生成进程")
    ap.add_argument("--client", default="", help="客户名（缺省取 config.json，再缺省取 clients/ 下第一个）")
    ap.add_argument("--episode", default="", help="默认打开的期（缺省取最后一期）")
    ap.add_argument("--port", type=int, default=8787, help="看板端口（默认 8787）")
    ap.add_argument("--api-key", default="", help="覆盖 API Key（缺省按环境变量/config.json/MEMORY.md 顺序找）")
    ap.add_argument("--once", action="store_true", help="只跑一轮调度就退出（自检/排错）")
    ap.add_argument("--no-server", action="store_true", help="只跑调度，不起 HTTP 服务")
    ap.add_argument("--background", action="store_true", help="后台常驻（无控制台窗口）")
    args = ap.parse_args()

    client = (args.client
              or str((load_json(SKILL_DIR / "config.json", {}) or {}).get("client") or "")
              or first_client())
    # ⚠️ 没客户时**不再退出**。以前这里直接 return 1，客户第一次双击 启动看板.bat
    #    会「黑窗口一闪就没」，完全不知道发生了什么。现在照样把服务和看板拉起来，
    #    看板显示建客户引导页（Studio.empty=True → 全程不落盘）。
    if not client:
        print("[提示] 还没有客户档案 —— 看板会打开引导页。", file=sys.stderr)
        print("       建客户：python tools/new_episode.py --client <客户名> --init",
              file=sys.stderr)

    key = find_api_key(args.api_key)
    s = Studio(client, key, current=args.episode, port=args.port)

    if args.once:
        n0 = {}
        for ep in s.episodes():
            for t in s.queue(ep)["tasks"].values():
                n0[t["status"]] = n0.get(t["status"], 0) + 1
        print(f"客户目录 : {s.root}")
        print(f"期数     : {len(s.episodes())} 期 → {s.episodes()}")
        print(f"任务统计 : {n0 or '（无任务）'}")
        print(f"API Key  : {(key[:8] + '****' + key[-4:]) if key else '❌ 没找到 —— 找NORCY要测试 Key（拿到先充 10 元）'}")
        print("-" * 70)
        s.tick()
        n1 = {}
        for ep in s.episodes():
            for t in s.queue(ep)["tasks"].values():
                n1[t["status"]] = n1.get(t["status"], 0) + 1
        print("-" * 70)
        print(f"一轮后   : {n1 or '（无任务）'}")
        for ep in s.episodes():
            st = s.state(ep)
            for sh in st.get("shots") or []:
                for v in sh["versions"]:
                    print(f"   {ep} · {sh['label']} · {v['vid']} · {v['status']}"
                          + (f" · {v['error'][:70]}" if v.get("error") else "")
                          + (f" · {v['progress']}" if v.get("progress") else ""))
        return 0

    if args.background:
        if port_ready(args.port):
            print(f"[SKIP] 端口 {args.port} 已有服务在跑 —— 看板应该已经能打开了。")
            return 0
        pid = os.fork() if hasattr(os, "fork") else None
        if pid is None:
            # Windows：脱离控制台重启自己
            import subprocess
            # ⚠️ 不要用 [c for c in cmd if c] 去空值 —— client 为空时会把空串吃掉，
            #    参数整体错位（"--client" 抢走 "--port" 的值），子进程 argparse 直接退出，
            #    表现是「说拉起来了但端口根本没监听」。所以这里按条件拼。
            cmd = [sys.executable, str(Path(__file__).resolve()), "--port", str(args.port)]
            if client:
                cmd += ["--client", client]
            if args.no_server:
                cmd += ["--no-server"]
            if args.api_key:
                cmd += ["--api-key", args.api_key]
            log_path = (s.root / "studio.log") if client else None
            # CREATE_BREAKAWAY_FROM_JOB（0x01000000）：父进程处在 Job Object 里时
            # （Agent 终端 / 计划任务 / 某些 IDE），子进程不加这个标志会随作业一起被回收。
            # ⚠️ 但它**救不了「宿主本来就回收整棵树」那种情况**：v1.3 实测，本机 Agent 的
            #    Bash 工具里即使加了 breakaway，子进程仍在「工具调用结束」时被杀
            #    （调用内盯 35s 一直存活 → 下一次调用 10061 拒绝连接，日志无任何异常）。
            #    本机可用姿势见 SKILL.md「后台进程起不来怎么查」。
            # 另：子进程日志不再丢进 DEVNULL（静默死亡无从查起），落到 <客户>/studio.log。
            flags = 0x00000008 | 0x00000200 | 0x01000000
            try:
                logf = open(log_path, "a", encoding="utf-8") if log_path else subprocess.DEVNULL
            except OSError:
                logf = subprocess.DEVNULL
            kw = dict(close_fds=True, stdout=logf, stderr=subprocess.STDOUT,
                      stdin=subprocess.DEVNULL,
                      # 🔴 必传 env：DETACHED 子进程没有控制台，Python 会退回 locale 编码
                      #    （zh-CN = GBK），`▶`/`🎬` 直接 UnicodeEncodeError 把进程打死。
                      #    `.bat` 里的 chcp 65001 管不到它。详见 h3_common.spawn_env。
                      env=spawn_env())
            try:
                subprocess.Popen(cmd, creationflags=flags, **kw)
            except OSError:
                # 宿主不允许 breakaway（极少见）→ 退回普通 detach
                subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200, **kw)
            print(f"[OK] 后台进程已拉起 · 看板 http://127.0.0.1:{args.port}")
            if log_path:
                print(f"     子进程日志：{log_path}")
            return 0

    t = threading.Thread(target=s.loop, daemon=True)
    t.start()

    if args.no_server:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            s.stop()
        return 0

    Handler.studio = s
    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{args.port}"
    # ⚠️ 每行都要 flush=True：后台是被 .bat 拉起的 detached 进程，stdout 落到 studio.log 走的是
    #    **块缓冲**。不 flush 的话，进程一被 kill（或刚起来就去查日志）这几行就永远不落盘 ——
    #    排障时表现为「日志里啥都没有」，非常误导。2026-09-18 编码事故排查时踩到过。
    for line in (
        "=" * 74,
        "  🎬 数字人成片台已启动",
        f"     客户：{s.client}    目录：{s.root}",
        f"     看板：{url}",
        f"     API Key：{(key[:8] + '****' + key[-4:]) if key else '❌ 没找到 —— 在这里说「我要测试 Key」，我先给你一个NORCY的测试 Key（先充 10 元再跑）'}",
        f"     后台每 {TICK:g}s 扫一次队列；关掉这个窗口服务就停了（客户机建议用 启动看板.bat）",
        "=" * 74,
    ):
        print(line, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        s.stop()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
