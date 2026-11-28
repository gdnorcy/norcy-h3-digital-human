#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""concat_by_order 回归测试：参数一致走无损快拼 / 参数不同自动转码 / 顺序正确 / 缺文件被拦

自包含：自己在临时目录造测试片，不依赖任何客户数据，可花钱 0 元。
用法：python tests/test_concat.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PY = sys.executable
SK = str(Path(__file__).resolve().parent.parent)
import shutil as _sh


def _find_bin(name):
    """ffmpeg / ffprobe：先查 PATH，再查常见安装位置，最后查技能自带 bin/"""
    p = _sh.which(name)
    if p:
        return p
    cands = [r"C:\Program Files\ffmpeg\bin", r"C:\ffmpeg\bin",
             str(Path(__file__).resolve().parent.parent / "bin" / "ffmpeg")]
    for c in cands:
        q = Path(c) / (name + (".exe" if _sh.os.name == "nt" else ""))
        if q.exists():
            return str(q)
    return name


FF = _find_bin("ffmpeg")
FP = _find_bin("ffprobe")
ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print(f"  {'[ok]  ' if cond else '[FAIL]'}{name}{(' | ' + str(extra)) if extra else ''}")


def mk(dst, color, dur, size="720x1280", fps=24, ar=48000):
    cmd = [FF, "-y", "-v", "error",
           "-f", "lavfi", "-i", f"color=c={color}:s={size}:d={dur}:r={fps}",
           "-f", "lavfi", "-i", f"sine=f=440:d={dur}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-ar", str(ar), "-ac", "2", "-shortest", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, (r.stderr or "")[:200]


def dur(p):
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(p)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except Exception:
        return -1.0


tmp = Path(tempfile.mkdtemp(prefix="h3cat_"))
try:
    a, b, c = tmp / "a.mp4", tmp / "b.mp4", tmp / "c.mp4"
    print("造 3 条参数一致的测试片（720x1280 / 24fps / 48k）…")
    for f, col, d in ((a, "red", 3), (b, "green", 2), (c, "blue", 4)):
        good, err = mk(f, col, d)
        chk(f"生成 {f.name}", good and f.exists(), err)
    print("造 1 条参数不同的（1080x1920 / 30fps / 44.1k）…")
    dd = tmp / "d.mp4"
    good, err = mk(dd, "yellow", 2, size="1080x1920", fps=30, ar=44100)
    chk("生成 d.mp4（参数不同）", good, err)

    print("\n--- ① 参数一致 → 无损快拼 ---")
    out1 = tmp / "out1.mp4"
    r = subprocess.run([PY, "tools/concat_by_order.py", "-o", str(out1), str(a), str(b), str(c)],
                       cwd=SK, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("   " + "\n   ".join((r.stdout or "").strip().splitlines()[-6:]))
    chk("退出码 0", r.returncode == 0, (r.stderr or "")[-160:])
    d1 = dur(out1)
    chk("输出时长 = 3+2+4 = 9s", abs(d1 - 9.0) < 0.35, f"{d1:.2f}s")
    chk("走的是快拼（文案）", "无损快拼" in (r.stdout or ""))

    print("\n--- ② 参数不一致 → 自动转码 ---")
    out2 = tmp / "out2.mp4"
    r = subprocess.run([PY, "tools/concat_by_order.py", "-o", str(out2), str(a), str(dd)],
                       cwd=SK, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("   " + "\n   ".join((r.stdout or "").strip().splitlines()[-6:]))
    chk("退出码 0", r.returncode == 0, (r.stderr or "")[-160:])
    d2 = dur(out2)
    chk("输出时长 = 3+2 = 5s", abs(d2 - 5.0) < 0.4, f"{d2:.2f}s")
    chk("提示走了转码", "统一转码" in (r.stdout or "") or "已统一转码" in (r.stdout or ""))

    print("\n--- ③ 顺序敏感（反序时长不同）---")
    out3 = tmp / "out3.mp4"
    r = subprocess.run([PY, "tools/concat_by_order.py", "-o", str(out3), str(c), str(b), str(a)],
                       cwd=SK, capture_output=True, text=True, encoding="utf-8", errors="replace")
    chk("反序也能拼", r.returncode == 0 and abs(dur(out3) - 9.0) < 0.35, f"{dur(out3):.2f}s")

    print("\n--- ④ 负向：不存在的文件应报错 ---")
    r = subprocess.run([PY, "tools/concat_by_order.py", "-o", str(tmp / "x.mp4"),
                        str(a), str(tmp / "nope.mp4")],
                       cwd=SK, capture_output=True, text=True, encoding="utf-8", errors="replace")
    chk("缺文件被拦", r.returncode != 0 and "不存在" in (r.stdout or "") + (r.stderr or ""),
        ((r.stdout or "") + (r.stderr or "")).strip()[:90])

    print("\n--- ⑤ 产物永不覆盖：同名自动 _v2 ---")
    SCRIPT = str(Path(SK) / "tools" / "concat_by_order.py")
    subprocess.run([PY, SCRIPT, str(a), str(b)], cwd=tmp, capture_output=True, text=True)
    subprocess.run([PY, SCRIPT, str(a), str(b)], cwd=tmp, capture_output=True, text=True)
    got = sorted(p.name for p in tmp.glob("成片_v*.mp4"))
    chk("生成 成片_v1/v2 两份", got == ["成片_v1.mp4", "成片_v2.mp4"], got)

    print("\n--- ⑥ `--episode` 的成片必须落 videos/，不许落 episode 根目录 ---")
    # 🔴 2026-09-18 实测 bug：CLI 这边是 `pick_output(base)`（= episode 根目录），
    #    而看板 `h3_studio.do_merge()` 用的是 `pick_output(base/"videos")`。两处不一致的后果：
    #    ① CLI 合并出来的成片**看板根本看不见**（看板只扫 videos/）；
    #    ② 根目录还会多堆一份和 videos/ 里**字节完全相同**的冗余（实测 md5 一致，白占 96MB×2）。
    ep = tmp / "ep"
    (ep / "videos").mkdir(parents=True, exist_ok=True)
    (ep / "episode.json").write_text(
        json.dumps({"episodeId": "第01期-测试", "client": "t", "shots": []},
                   ensure_ascii=False), encoding="utf-8")
    for nm in ("s1_v1.mp4", "s2_v1.mp4"):          # --order 就是从 videos/ 里 glob 的
        shutil.copyfile(a, ep / "videos" / nm)
    r = subprocess.run([PY, SCRIPT, "--episode", str(ep), "--order", "s1:v1", "s2:v1"],
                       cwd=SK, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print("   " + "\n   ".join((r.stdout or "").strip().splitlines()[-4:]))
    chk("退出码 0", r.returncode == 0, (r.stderr or "")[-200:])
    chk("成片落在 videos/", (ep / "videos" / "成片_v1.mp4").exists(),
        [p.name for p in (ep / "videos").glob("*.mp4")])
    chk("**没有**落在 episode 根目录", not (ep / "成片_v1.mp4").exists(),
        [p.name for p in ep.glob("*.mp4")])
    try:
        mj = json.loads((ep / "episode.json").read_text(encoding="utf-8")).get("merge") or {}
    except Exception:                                        # noqa: BLE001
        mj = {}
    chk("episode.json 记下本次顺序", mj.get("lastOrder") == ["s1:v1", "s2:v1"], mj)
    chk("episode.json 的 output 只是文件名", mj.get("output") == "成片_v1.mp4", mj.get("output"))
    chk("临时清单也别落在根目录", not list(ep.glob("*.list.txt")),
        [p.name for p in ep.glob("*.list.txt")])

finally:
    print("\n清理临时目录…")
    shutil.rmtree(tmp, ignore_errors=True)

print("=" * 60)
print("RESULT:", "ALL OK" if ok else "HAS FAILURE")
sys.exit(0 if ok else 1)
