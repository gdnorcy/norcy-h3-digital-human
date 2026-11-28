#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
direct_voice.py — 「成品语音模式」的前置工序（不走语音克隆）

背景（用户 2026-09-23 提）
--------------------------
本技能原本**只有一条路**：音色样本 + 文案 → 云端语音克隆 → 拿整条语音去切割。
但客户常见的另一种需求是：**自己已经念好了一段语音**（或别处生成好的），
只想要数字人对着这段音频开口型出片 —— 这时再去克隆一遍纯属浪费，
而且克隆出来的音色还不如他本人。

所以新增 `voiceMode = "direct"`：
    用户上传语音 →（没给文案就本地反听出文字）→ 直接切割 → 照旧走闸①/闸②/批量的老流程。

🔴 为什么 direct 模式**必须有文字**（不是可选项）
--------------------------------------------------
`build_prompt.self_check()` 里 `<d>[Chinese] …</d>` 是**硬 FAIL 项**，
而且要求与 `shot.line` **逐字一致**。没有文字 → 提交必被拦下。
文字来源两条：① 用户给的文案；② 本地 Paraformer 反听（本模块负责）。

🔴 为什么反听要单独一个解释器
------------------------------
funasr + torch 约 3.5 GB，绝不能塞进技能包。做法与 `norcy-digital-human` 一致：
用外部 venv 里的 python 跑 `tools/asr_transcribe.py`。
本机没有就直接走 `~/.workbuddy/binaries/python/envs/asr`（本机已装），
再没有就**自动建 venv + 装包**（用户 2026-09-23 选了「首次用到自动装」）。
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from h3_common import (  # noqa: E402
    SKILL_DIR, audio_duration, load_json, save_json, spawn_env,
)

ASR_ENV_VAR = "H3_ASR_PYTHON"                 # 显式指定解释器（排障/客户自定义时用）
# 🔴 一键关掉语音识别（`H3_ASR_OFF=1`）。两种真实用途：
#   ① 自动化测试 —— 不能让测试去下 3.5 GB 的模型；
#   ② 客户机不想装/不想等 —— 那就必须自带文案（direct 模式下没有文字提交必被拦）。
ASR_OFF_VAR = "H3_ASR_OFF"
ASR_CACHE = Path.home() / ".workbuddy" / "norcy-h3-asr.json"
ASR_INSTALL_LOG = Path.home() / ".workbuddy" / "norcy-h3-asr-install.log"
AUTO_VENV = Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "h3-asr"
PIP_MIRROR = "https://mirrors.aliyun.com/pypi/simple/"
PIP_PKGS = ["funasr", "torch", "torchaudio", "modelscope"]
PROBE_TIMEOUT = 180           # `import funasr` 冷启动要加载 torch，慢机器给足时间
ASR_TIMEOUT = 3600            # 单次转录上限（1 小时，长音频也够）


def _log(msg, cb=None):
    if cb:
        try:
            cb(msg)
        except Exception:                                      # noqa: BLE001
            pass
    try:
        print(f"[direct] {msg}", flush=True)
    except Exception:                                          # noqa: BLE001
        pass


def asr_off():
    """`H3_ASR_OFF=1` → 整条语音识别链路关掉（测试与"客户不想装"两种情况）。"""
    return str(os.environ.get(ASR_OFF_VAR) or "").strip().lower() in ("1", "true", "yes", "on")


# ==================== 找解释器 ====================
def asr_python_candidates():
    """按优先级给出候选解释器（先技能自带，再本机既有，最后系统 python）。

    顺序理由：技能自带 venv 最可控；`envs/asr` 是本机既有的 funasr 环境
    （`norcy-digital-human` 也在用它）；managed python 一定没装 funasr，
    放最后只为了在「全新机器」上能拿到一个能建 venv 的解释器。
    """
    out = []
    env = os.environ.get(ASR_ENV_VAR)
    if env:
        out.append(Path(env))
    out.append(SKILL_DIR / "venv" / "Scripts" / "python.exe")          # 技能自带（Windows）
    out.append(Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "asr"
               / "Scripts" / "python.exe")                            # 本机既有 asr venv
    for base in (Path.home() / ".workbuddy" / "binaries" / "python" / "versions",
                 Path.home() / "AppData" / "Local" / "Programs" / "Python"):
        try:
            for p in sorted(base.glob("*/python.exe"), reverse=True):
                out.append(p)
        except Exception:                                      # noqa: BLE001
            pass
    out.append(Path(sys.executable))
    seen, uniq = set(), []
    for p in out:
        k = str(p).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def _has_funasr(py, timeout=PROBE_TIMEOUT):
    """这个解释器能不能 import funasr（真探测，不看文件名）。"""
    try:
        if not Path(py).exists():
            return False
    except Exception:                                          # noqa: BLE001
        return False
    try:
        r = subprocess.run([str(py), "-c", "import funasr;print('ok')"],
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=spawn_env())
        return r.returncode == 0 and "ok" in (r.stdout or "")
    except Exception:                                          # noqa: BLE001
        return False


def find_asr_python(refresh=False, need=True, cb=None):
    """找到「装了 funasr 的解释器」。找不到返回 None（need=False 时不报错）。

    结果缓存到 `~/.workbuddy/norcy-h3-asr.json`（探测一次要几秒~十几秒，
    每次切割都探一遍太亏）。`refresh=True` 强制重探。
    """
    cands = [str(p) for p in asr_python_candidates()]
    if asr_off():
        return None                              # 被开关关掉了，别浪费几秒去探测
    if not refresh:
        c = load_json(ASR_CACHE, {}) or {}
        hit = c.get("python")
        if hit and Path(hit).exists() and (time.time() - float(c.get("at") or 0) < 7 * 86400):
            return Path(hit)
    for p in cands:
        if _has_funasr(p):
            try:
                save_json(ASR_CACHE, {"python": p, "at": time.time()})
            except Exception:                                  # noqa: BLE001
                pass
            return Path(p)
    if need:
        _log("没找到装了 funasr 的解释器（候选都探过了）", cb)
    return None


def _managed_python():
    """能用来建 venv 的解释器：managed 版本优先，其次当前解释器。"""
    base = Path.home() / ".workbuddy" / "binaries" / "python" / "versions"
    for p in sorted(base.glob("*/python.exe"), reverse=True):
        return p
    return Path(sys.executable)


def install_asr_python(cb=None):
    """没有现成环境时**自动装一个**（用户 2026-09-23 定：首次用到自动装）。

    装到 `~/.workbuddy/binaries/python/envs/h3-asr`（放用户目录，不塞技能包、不占 C 盘技能目录）。
    走阿里云镜像；日志落 `~/.workbuddy/norcy-h3-asr-install.log`。
    装完返回解释器路径；失败返回 None（调用方据此给出人话提示，不抛异常）。
    """
    py = _managed_python()
    vpy = AUTO_VENV / "Scripts" / "python.exe"
    lines = []
    try:
        if not vpy.exists():
            _log(f"建语音识别环境（{AUTO_VENV}）…", cb)
            r = subprocess.run([str(py), "-m", "venv", str(AUTO_VENV)],
                               capture_output=True, text=True, timeout=900,
                               encoding="utf-8", errors="replace", env=spawn_env())
            lines.append(f"$ venv {AUTO_VENV}\n{r.stdout or ''}{r.stderr or ''}")
            if not vpy.exists():
                raise RuntimeError("venv 创建失败")
        pip = str(vpy)
        _log("装依赖 funasr + torch（约 3.5 GB，走国内镜像，几分钟到十几分钟）…", cb)
        r = subprocess.run([pip, "-m", "pip", "install", "-i", PIP_MIRROR, "-U"] + PIP_PKGS,
                           capture_output=True, text=True, timeout=7200,
                           encoding="utf-8", errors="replace", env=spawn_env())
        lines.append(f"$ pip install …\n{r.stdout or ''}{r.stderr or ''}")
        if r.returncode != 0:
            raise RuntimeError(f"pip 退出码 {r.returncode}")
        if _has_funasr(vpy, timeout=PROBE_TIMEOUT):
            _log("语音识别环境就绪", cb)
            save_json(ASR_CACHE, {"python": str(vpy), "at": time.time()})
            return Path(vpy)
        raise RuntimeError("装完了但 import funasr 仍失败")
    except Exception as ex:                                    # noqa: BLE001
        lines.append(f"!! 失败：{ex}")
        try:
            ASR_INSTALL_LOG.parent.mkdir(parents=True, exist_ok=True)
            with open(ASR_INSTALL_LOG, "a", encoding="utf-8") as f:
                f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n"
                        + "\n".join(lines)[-8000:] + "\n")
        except Exception:                                      # noqa: BLE001
            pass
        _log(f"自动安装失败：{ex}（详见 {ASR_INSTALL_LOG}）", cb)
        return None


def ensure_asr_python(allow_install=True, cb=None):
    """找到 → 直接用；找不到 → 按开关自动装。返回 (解释器 or None, 说明)"""
    py = find_asr_python(need=False, cb=cb)
    if py:
        return py, ""
    if not allow_install:
        return None, ("这台电脑还没有语音识别环境。要么先把文案发给我"
                      "（有文案就不需要反听），要么让助手装一次识别环境。")
    _log("本机没有语音识别环境，开始自动安装（一次性，之后一直能用）…", cb)
    py = install_asr_python(cb=cb)
    if py:
        return py, ""
    return None, ("自动安装语音识别环境失败 —— 详见 "
                  f"{ASR_INSTALL_LOG}。**不影响**：把文案一起发过来就能直接切割。")


# ==================== 跑转录 ====================
def run_asr(py, audio, out_words, out_text, plain=None, cb=None, timeout=ASR_TIMEOUT):
    """在外层解释器里跑 asr_transcribe.py。返回 (ok, 日志尾巴)。"""
    script = Path(__file__).resolve().parent / "asr_transcribe.py"
    cmd = [str(py), str(script), "--audio", str(audio),
           "--out", str(out_words), "--text", str(out_text)]
    if plain:
        cmd += ["--plain", str(plain)]
    _log(f"开始反听（{Path(audio).name}）…", cb)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=spawn_env())
    except subprocess.TimeoutExpired:
        return False, f"反听超时（>{timeout}s）"
    tail = ((r.stdout or "") + (r.stderr or ""))[-1500:]
    if r.returncode != 0 or not Path(out_words).exists():
        return False, f"反听失败（退出码 {r.returncode}）：{tail}"
    return True, tail


# ==================== 成品语音模式的主入口 ====================
def prepare(audio, text="", max_seg=15, work_dir=None, allow_install=True, cb=None):
    """算好「成品语音」这一步的全部结果（**只算，不落盘**）。

    参数
    ----
    audio     用户上传的语音（整条）
    text      用户给的文案；空 → 走本地反听
    work_dir  中间产物目录（一般是 <期目录>/audio）；给了才会写 asr_words.json / asr.txt

    返回 dict：
        {"ok": bool, "text": str, "textSource": "user"|"asr", "plan": {...},
         "asr": {...} | None, "duration": float, "notes": [...], "error": str|None}
    """
    import plan_cuts as PC

    notes = []
    audio = str(audio)
    if not Path(audio).exists():
        return {"ok": False, "error": f"音频不存在：{audio}"}
    dur = audio_duration(audio)
    text = (text or "").strip()
    text_source = "user" if text else "asr"
    asr_info, words_path = None, None

    # ---- ① 拿文字：用户给了就用；没给就反听 ----
    if not text:
        if asr_off():
            return {"ok": False, "duration": dur, "error":
                    "语音识别被关掉了（H3_ASR_OFF=1）—— 成品语音模式**必须**有文字："
                    "把文案一起发过来，或在环境里去掉这个开关（提示词里的 <d> 块是必填项）"}
        py, why = ensure_asr_python(allow_install=allow_install, cb=cb)
        if not py:
            return {"ok": False, "error": why or "拿不到语音识别环境", "duration": dur}
        wd = Path(work_dir) if work_dir else Path(audio).parent
        wd.mkdir(parents=True, exist_ok=True)
        words_path = wd / "asr_words.json"
        txt_path = wd / "asr.txt"
        ok, tail = run_asr(py, audio, words_path, txt_path, cb=cb)
        if not ok:
            return {"ok": False, "error": tail, "duration": dur}
        try:
            text = txt_path.read_text(encoding="utf-8").strip()
        except Exception as ex:                                # noqa: BLE001
            return {"ok": False, "error": f"读不出反听文本：{ex}", "duration": dur}
        if not text:
            return {"ok": False, "error": "反听出来是空的（音频里没有人声？）", "duration": dur}
        asr_info = {"python": str(py), "words": str(words_path),
                    "textFile": str(txt_path), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        notes.append(f"🎧 已用本地语音识别反听出全文（{len(text)} 字）—— "
                     f"**请核对每段文字**，同音字与中英混杂处最容易出错")
        if re.search(r"[A-Za-z]{2,}", text):
            notes.append("⚠ 识别文本里夹着英文 —— 中文识别模型会把英文按拼音转写"
                         "（B-roll → 必剪肉），务必逐段核对后再提交")
    else:
        # 用户自带文案：顺手用 ASR 精修（有环境才做，**不为了这个去装环境**）
        py = find_asr_python(need=False, cb=cb)
        if py:
            wd = Path(work_dir) if work_dir else Path(audio).parent
            wd.mkdir(parents=True, exist_ok=True)
            cand = wd / "asr_words.json"
            ok, tail = run_asr(py, audio, cand, wd / "asr.txt", cb=cb)
            if ok:
                words_path = cand
                notes.append("🎯 已用语音识别校对切割边界（文案按你给的那份为准）")
            else:
                notes.append(f"ℹ 语音识别校对跳过（不影响切割）：{tail[:120]}")
        else:
            notes.append("ℹ 语音识别已按开关关掉（H3_ASR_OFF=1）→ 按文案与音频时长比例切割"
                         "（与克隆模式同一套算法，正常可用）"
                         if asr_off() else
                         "ℹ 这台电脑没有语音识别环境 → 按文案与音频时长比例切割"
                         "（与克隆模式同一套算法，正常可用）")

    # ---- ② 切割 ----
    try:
        plan = PC.plan(audio, text, max_seg=max_seg, verbose=False,
                       asr=(str(words_path) if words_path else None))
    except SystemExit as ex:                                   # plan_cuts 用 SystemExit 报错
        return {"ok": False, "error": str(ex), "duration": dur, "text": text,
                "textSource": text_source}
    except Exception as ex:                                    # noqa: BLE001
        return {"ok": False, "error": f"切割失败：{ex}", "duration": dur,
                "text": text, "textSource": text_source}
    plan["notes"] = list(plan.get("notes") or []) + notes
    return {"ok": True, "text": text, "textSource": text_source, "plan": plan,
            "asr": asr_info, "duration": dur, "notes": notes, "error": None}


def main():
    import argparse
    ap = argparse.ArgumentParser(description="成品语音模式前置：反听（可选）+ 切割方案")
    ap.add_argument("--audio", required=True, help="用户上传的整条语音")
    ap.add_argument("--text-file", default="", help="用户给的文案（给了就不反听）")
    ap.add_argument("--work-dir", default="", help="中间产物目录（默认与音频同级）")
    ap.add_argument("--no-install", action="store_true", help="不允许自动装识别环境")
    ap.add_argument("--check-env", action="store_true", help="只看识别环境在不在，不干活")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()

    if a.check_env:
        py = find_asr_python(need=False)
        print(f"{'✅' if py else '❌'} 语音识别环境：{py or '未安装（首次用到会自动装）'}")
        return 0 if py else 1

    text = Path(a.text_file).read_text(encoding="utf-8") if a.text_file else ""
    r = prepare(a.audio, text, work_dir=(a.work_dir or None),
                allow_install=not a.no_install)
    if a.json:
        print(json.dumps({k: v for k, v in r.items() if k != "plan"}, ensure_ascii=False, indent=2))
        if r.get("plan"):
            print(json.dumps(r["plan"], ensure_ascii=False, indent=2))
    else:
        if not r["ok"]:
            print(f"❌ {r['error']}")
            return 1
        print(f"✅ 成品语音就绪 · {r['duration']:.2f}s · 文字来源={r['textSource']}")
        for n in r["notes"]:
            print("   " + n)
        print()
        print(plan_render(r["plan"]))
    return 0 if r["ok"] else 1


def plan_render(plan):
    import plan_cuts as PC
    return PC.render(plan)


if __name__ == "__main__":
    sys.exit(main())
