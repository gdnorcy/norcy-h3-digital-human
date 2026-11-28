#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
asr_transcribe.py — 把一段人声转成「字级时间戳 + 带标点全文」

用途：**成品语音模式**（`voiceMode=direct`，用户直接上传一段念好的语音，不走语音克隆）
的第一道工序 —— 没有文案时，靠它把音频反听成文字，再去切割。
没有它就没法生成 `<d>[Chinese] …</d>`（那是 H3 提交时的硬性要求）。

⚠️ 必须在**装了 funasr 的解释器**里运行（managed python 没有 funasr，启动即崩）。
   解释器怎么找 / 怎么自动装：见 `tools/direct_voice.py` 的 `find_asr_python()`。

用法
----
    <asr-python> tools/asr_transcribe.py --audio 用户语音.wav \
        --out audio/asr_words.json --text audio/asr.txt

产出
----
· `--out`   字级时间戳 `[{"word": "今", "start": 0.19, "end": 0.41}, …]`
            —— `plan_cuts.load_asr_words()` 直接吃这个格式。
· `--text`  **带标点**的全文字符流。🔴 必须是带标点的（CT-Punc 恢复出来的 `raw_text`）——
            切割是按句末标点切句的，写去标点的字符流会让整个切句逻辑失效。
· `--plain` 可选，去标点的字符流（做字幕用，一行一句话）。

🔴 中英混杂的实情（2026-09-22 第06期实测）
------------------------------------------
Paraformer-zh 对**中文**很准（CER ~4.5%），但**夹在中文里的英文词会被按拼音转写**：
「加载 B-roll 技能」→ 反听成「加载必剪肉技能」（`B`→必、`-`→剪、`roll`→肉）。
所以：
· 纯英文字符（`AI` / `B` / `roll`）能保留成英文 token，但**拼写与断词不可信**；
· 成品语音模式里，客户上传的音频如果是中英混杂，**识别稿必须让人过一眼再提交** ——
  看板「✂ 切割方案」那一步就是干这个的（每段文案可直接改）。
"""
import argparse
import json
import re
import sys

# ⚠️ Windows 中文机 stdout 默认 GBK，输出重定向到日志文件时（长任务必做）
#    print("✅ …") 会抛 UnicodeEncodeError 直接崩脚本。强制 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass


def split_units(chars):
    """把字符流合并成「模型 token 单元」：连续英文/数字算一个 unit。

    为什么要合并（2026-09-17 实锤）：Paraformer 的 timestamp 对应**模型 token**，
    而英文词是 1 个 token 却占多个字符（`AI` 占 2、`agent` 占 5）。按字符逐个硬对齐，
    每遇一个英文词，后面所有字的时间戳就往前错一位并**累积** ——
    实测末段字幕超前语音 5 秒，观感就是「字幕越来越快」。
    """
    units, i = [], 0
    while i < len(chars):
        if re.match(r"[A-Za-z0-9]", chars[i]):
            j = i
            while j < len(chars) and re.match(r"[A-Za-z0-9]", chars[j]):
                j += 1
            units.append(chars[i:j])
            i = j
        else:
            units.append([chars[i]])
            i += 1
    return units


def main():
    ap = argparse.ArgumentParser(description="Paraformer 转录（字级时间戳 + 标点恢复）")
    ap.add_argument("--audio", required=True, help="音频（wav 最稳；其它格式 funasr 也能读）")
    ap.add_argument("--out", default="words.json", help="字级时间戳输出 JSON")
    ap.add_argument("--text", help="**带标点**全文输出（切割切句要用它）")
    ap.add_argument("--plain", help="可选：去标点的字符流（做字幕用）")
    args = ap.parse_args()

    from funasr import AutoModel

    # Paraformer-zh：字级时间戳 + VAD + 标点恢复。中英混杂时英文会被按拼音转写（见文件头）。
    model = AutoModel(model="paraformer-zh", vad_model="fsmn-vad",
                      punc_model="ct-punc", disable_update=True)
    res = model.generate(input=args.audio, batch_size_s=300)
    if not res:
        print("[ERR] funasr 没有返回任何结果", file=sys.stderr)
        return 1
    r = res[0]
    raw_text = r.get("text", "") or ""
    timestamps = r.get("timestamp", []) or []          # 每 token [start_ms, end_ms]
    if not raw_text:
        print("[ERR] 识别结果为空（音频是不是没人声？）", file=sys.stderr)
        return 1

    chars = list(re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", raw_text))
    units = split_units(chars)
    n_ts = len(timestamps)
    if len(units) != n_ts:
        # 数量对不上就退化成逐字符对齐（老行为）：仍可用的近似，但会累积偏移
        print(f"[WARN] unit 数({len(units)}) != timestamp 数({n_ts})，回退为逐字符对齐")
        units = [[c] for c in chars]
    else:
        print(f"[OK] token 对齐：{len(units)} unit == {n_ts} timestamp（英文词已合并）")

    words = []
    for k, u in enumerate(units):
        if k < n_ts:
            ts = timestamps[k]
            s, e = ts if (isinstance(ts, (list, tuple)) and len(ts) >= 2) else (0, 0)
            s, e = (s or 0) / 1000.0, (e or 0) / 1000.0
            if e <= s:
                e = s + 0.08                       # 零长 token：给一个字的最小占位
        elif words:                                # 尾部多出来的字：按前一字时长顺推
            d = max(0.08, words[-1]["end"] - words[-1]["start"])
            s, e = words[-1]["end"] + 0.01, words[-1]["end"] + 0.01 + d
        else:
            s, e = 0.0, 0.1
        m = max(1, len(u))
        for x, ch in enumerate(u):
            words.append({"word": ch,
                          "start": round(s + (e - s) * x / m, 3),
                          "end": round(s + (e - s) * (x + 1) / m, 3)})

    # 时间轴归一化（2026-08-18 实锤）：Paraformer 偶发把整条时间戳**整体拉伸**
    # （实测末字 end 27.8s vs 真实 24.06s，+15.7%），会导致切割边界漂移。
    # 相对间距是对的，只需按真实音长线性缩回；没拉伸就零影响。
    try:
        import wave as _w
        with _w.open(args.audio, "rb") as wf:
            dur = wf.getnframes() / float(wf.getframerate())
        maxe = max((x["end"] for x in words), default=0)
        if dur and maxe > dur * 1.02:
            f = dur / maxe
            for x in words:
                x["start"] = round(x["start"] * f, 3)
                x["end"] = round(x["end"] * f, 3)
            print(f"[OK] 时间戳已归一化到真实音长 {dur:.3f}s（拉伸系数 {f:.4f}）")
    except Exception as ex:                                    # noqa: BLE001
        print(f"[WARN] 时间轴归一化跳过：{ex}")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(words, f, ensure_ascii=False, indent=2)
    print(f"[OK] 字级时间戳 → {args.out}（{len(words)} 字 / token {n_ts}）")

    if args.text:
        with open(args.text, "w", encoding="utf-8") as f:
            f.write(raw_text)
        print(f"[OK] 带标点全文 → {args.text}")
    if args.plain:
        with open(args.plain, "w", encoding="utf-8") as f:
            f.write("".join(chars))
        print(f"[OK] 去标点全文 → {args.plain}")

    print("识别文本（标点恢复）:", raw_text)
    if re.search(r"[A-Za-z]{2,}", raw_text):
        print("[HINT] 文本里夹了英文 —— Paraformer 会把英文词按拼音转写（B-roll → 必剪肉），"
              "请在看板的切割方案里核对后改掉")
    return 0


if __name__ == "__main__":
    sys.exit(main())
