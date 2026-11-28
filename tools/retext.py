#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""retext.py —— **整篇文案改了怎么重跑**（agent 侧唯一正确姿势）。

【为什么需要它（2026-09-30 NORCY第10期实战沉淀）】
客户把口播文案整篇换掉时，光改 `episode.json` 的 `script` 是**跑不动的**，而且失败得很隐蔽：
  · `Studio.submit_tts()` 第一件事就是 `if t["status"] in ("submitted","running","done"): return False`
    —— 上一版跑完的 `status="done"` 还在，**这一句直接静默返回 False**，
    界面表现是「点了生成语音，什么都没发生」；
  · 旧切片 `audio/s1.wav…` 不会自己消失 —— 新方案要是从 2 段变 3 段，
    残留的旧 `s2.wav` 会和新切片**混在一起**，勾选合并时容易拉错；
  · 旧 `prompt_s1.txt` / `prompts_final.json` 也是同一批过期产物
    （`<d>` 必须与 line 逐字一致 → 留着必然错配）；
  · 🔴 最隐蔽的是旧 `asr.txt` / `asr_words.json`：它们记的是上一版文案的识别结果，
    而切割会拿它去"精修"新文案的段 line → 段文字**错位 / 重复 / 截断**。
    2026-10-02 脱口秀第01期实锤（4 段里 s3 与 s4 内容互相重复、s4 还带半句尾巴）；
  · `cuts` / `shots` 不清，看板会继续展示上一版的切割方案，客户以为"文案没生效"。

所以重跑 = **归档旧产物 → 重置四处状态 → stage 退回 `tts`**，再提交语音克隆。
本脚本把这一串固化下来，省得每个 agent 现场手搓（第10期就是这么搓出来的）。

【用法】
    # 只重置（改完自己在看板上点「▶ 生成语音」）
    python tools/retext.py --client NORCY --episode "第10期-这条视频全是AI做的" \
        --text-file new_script.txt

    # 重置 + 立刻提交语音克隆 + 轮询到「切割方案」（TTS 只要几毛钱，不进渲染）
    python tools/retext.py --client NORCY --episode "第10期-…" --text "现在的AI有多牛逼？…" --submit

    # 也可以直接指向期目录 / episode.json
    python tools/retext.py --episode "D:/NORCY数字人/clients/NORCY/episodes/第10期-…/episode.json" --text "…"

【它**不**做的事】
  · 不提交任何 H3 渲染任务（镜任务一律留给看板上的「▶ 生成首段」）；
  · 不改音色 / 情绪参考 / 画幅 / 形象照 —— 那些不是"改文案"的范围；
  · 不删除任何东西：旧产物一律 `move` 进 `audio/_旧文案_<时间戳>/`，随时能翻回去。
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import h3_common as C          # noqa: E402


def resolve_ep_dir(a):
    """--episode 可以是：期目录 / episode.json / 客户目录下的期名"""
    if a.episode:
        p = Path(a.episode)
        if p.is_file() and p.name == "episode.json":
            return p.parent
        if p.is_dir():
            return p
        if a.client:
            d = Path(C.episode_dir(a.client, a.episode))
            if d.is_dir():
                return d
        # 期名当成纯名字，用 --client 拼
        if a.client:
            return Path(C.episode_dir(a.client, a.episode))
        raise SystemExit(f"找不到期目录：{a.episode}")
    if a.client:
        raise SystemExit("--client 必须配 --episode（期名）")
    raise SystemExit("请给 --episode（期目录 / episode.json）或 --client + --episode")


def main():
    ap = argparse.ArgumentParser(description="整篇改文案 → 重跑语音克隆（重置 + 可选提交）")
    ap.add_argument("--client", help="客户名（配合 --episode 传期名时用）")
    ap.add_argument("--episode", help="期目录 / episode.json 路径 / 期名")
    ap.add_argument("--text", help="新文案（直接给字面量）")
    ap.add_argument("--text-file", help="新文案文件（UTF-8）")
    ap.add_argument("--submit", action="store_true",
                    help="重置后立刻提交语音克隆并轮询到「切割方案」")
    ap.add_argument("--keep-prompts", action="store_true",
                    help="保留 prompt_*.txt（默认归档 —— 文案变了它们必然失效）")
    a = ap.parse_args()

    if not a.text and not a.text_file:
        raise SystemExit("改文案必须给 --text 或 --text-file（不然重置了个寂寞）")
    text = (Path(a.text_file).read_text(encoding="utf-8").strip() if a.text_file
            else a.text.strip())
    if not text:
        raise SystemExit("新文案是空的")

    ep_dir = resolve_ep_dir(a)
    epp = ep_dir / "episode.json"
    if not epp.exists():
        raise SystemExit(f"这个目录里没有 episode.json：{ep_dir}")
    e = C.load_json(epp) or {}
    # clients/<客户>/episodes/<期>
    client = ep_dir.parent.parent.name if ep_dir.parent.name == "episodes" else (a.client or "")
    ep = e.get("episode") or ep_dir.name
    print(f"客户 {client} · 期 {ep}\n目录 {ep_dir}")

    # ---------------- ① 归档旧产物 ----------------
    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak = ep_dir / "audio" / f"_旧文案_{stamp}"
    moved = []
    audio_dir = ep_dir / "audio"
    if audio_dir.is_dir():
        for f in sorted(audio_dir.iterdir()):
            if f.is_dir():
                continue
            if f.suffix.lower() in (".wav", ".flac", ".mp3", ".m4a", ".aac", ".ogg"):
                bak.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(bak / f.name))
                moved.append(f.name)
    # `asr.txt` / `asr_words.json` 也必须清：它们记的是**上一版文案**的识别结果，
    # 而切割（plan_cuts.refine_lines_by_asr）会拿它去"精修"新文案 →
    # 出来的段 line 会错位、重复、被截断（2026-10-02 脱口秀第01期实锤：
    # 4 段里 s3/s4 互相重复，s4 还带半句尾巴）。
    # 症状隐蔽：音频切点是对的（按静音走的），只有文字错，看板看着像"文案没生效"。
    for name in ("asr.txt", "asr_words.json", "asr.json", "asr_raw.json"):
        f = audio_dir / name
        if f.is_file():
            bak.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(bak / f.name))
            moved.append(f.name)

    if not a.keep_prompts:
        for pat in ("prompt_s*.txt", "prompts_final.json", "prompts_draft.json"):
            for f in sorted(ep_dir.glob(pat)):
                bak.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(bak / f.name))
                moved.append(f.name)
    print(f"归档 {len(moved)} 个旧产物 → {bak.relative_to(ep_dir)}")
    for m in moved:
        print("   ·", m)

    # ---------------- ② 重置四处状态 ----------------
    old = e.get("tts") if isinstance(e.get("tts"), dict) else {}
    old_script = str(e.get("script") or "")
    e["script"] = text
    e["tts"] = {"status": None, "taskId": None, "error": None,
                "outDir": old.get("outDir") or str(audio_dir),
                "resetAt": C.now_str(),
                "resetFrom": old.get("taskId") or ""}
    e["cuts"] = {}
    e["shots"] = []
    e["plan"] = {"shotCount": 0}
    e["stage"] = "tts"
    C.save_json(epp, e)
    print(f"script {len(old_script)} → {len(text)} 字 · 已清 cuts/shots · stage → tts")
    if e.get("voiceMode") == "direct":
        print("⚠ 这一期是**成品语音模式**（voiceMode=direct）：文案变了得**重新准备语音**，"
              "不是重跑克隆 —— 看板上点「▶ 开始切割」读一遍新语音即可。")

    if not a.submit:
        print("\n下一步：看板上点「▶ 生成语音」（clone 模式），或加 --submit 让脚本直接跑完。")
        return 0

    # ---------------- ③ 提交 TTS 并轮询到切割方案 ----------------
    import h3_studio as HS
    key = HS.find_api_key()
    if not key:
        raise SystemExit("没找到 API Key")
    st = HS.Studio(client=client or HS.first_client(), api_key=key, current=ep, port=8788)
    if not st.submit_tts(ep):
        t = (st.episode(ep) or {}).get("tts") or {}
        raise SystemExit(f"提交语音克隆失败：{t.get('error') or '（状态没推到 submitted，看板看原因）'}")
    print("已提交语音克隆，开始轮询…")
    deadline = time.time() + 900
    last = None
    while time.time() < deadline:
        st.tick()
        e2 = st.episode(ep) or {}
        t = e2.get("tts") or {}
        cur = (e2.get("stage"), t.get("status"), t.get("duration"))
        if cur != last:
            print(" ", time.strftime("%H:%M:%S"), "stage=", e2.get("stage"),
                  "tts=", t.get("status"), "dur=", t.get("duration"))
            last = cur
        if t.get("status") == "failed":
            raise SystemExit(f"语音克隆失败：{t.get('error')}")
        if t.get("status") == "done" and e2.get("stage") == "cuts":
            break
        time.sleep(8)
    plan = ((st.episode(ep) or {}).get("cuts") or {}).get("plan") or {}
    print(f"\n切割方案：{plan.get('total')}s → {len(plan.get('segments') or [])} 段")
    for s in (plan.get("segments") or []):
        print(f"   {s['id']} {s['durationSec']}s | {s['line']}")
    print("\n下一步：逐段写提示词（v1.21 范式）→ check_prompt.py 过闸 → "
          "写进 cuts.plan.segments[].promptEn → 客户点「✅ 确认切割方案」")
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
