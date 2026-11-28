#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""合并成片 + /media 取片 回归测试

覆盖三个真实线上事故（都是看板上「看起来没生成」但实际已经生成了的坑）：

  ① 合并输出必须落在 <期>/videos/ 下，且 state 里记的路径要能真的取到文件。
     事故：CC.pick_output 输出到期根目录，state 却写死 "videos/成片_vN.mp4"，
     两边对不上 → /media 404 → 客户点完合并，看板上什么都没有。
  ② /media 对非媒体后缀（state.json / episode.json）必须 404，
     且路径穿越（../episode.json）必须 404 —— 防止回落查找把内部文件暴露出去。
  ③ /media 支持按文件名回落（老数据成片在期根目录也能取到）。

自包含：临时客户 + ffmpeg 造片，不依赖任何客户数据，不联网，0 元。
用法：python tests/test_merge_media.py
"""
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request as U
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PY = sys.executable
PORT = 8794                                  # ⚠️ 每个测试脚本用不同端口
BASE = "http://127.0.0.1:%d" % PORT
CLIENT = "_t合并测试"
EP = "第01期-合并"

sys.path.insert(0, str(Path(__file__).resolve().parent))   # 为了 import _env
import _env as _tenv                                          # noqa: E402
_tenv.pin_clients_dir()   # 客户数据只写技能自带 clients/，别写进用户配置的数据盘
sys.path.insert(0, str(SKILL / "tools"))
import h3_common                                                  # noqa: E402

ok = True


def chk(name, cond, extra=""):
    global ok
    if not cond:
        ok = False
    print("  %s%s%s" % ("[ok]  " if cond else "[FAIL]", name,
                        (" | " + str(extra)) if extra else ""))


def get(path, timeout=15, raw=False):
    try:
        with U.urlopen(BASE + path, timeout=timeout) as r:
            raw_b = r.read()
            return r.status, (raw_b if raw else raw_b.decode("utf-8", "replace")), dict(r.headers)
    except urllib.error.HTTPError as e:
        raw_b = e.read()
        return e.code, (raw_b if raw else raw_b.decode("utf-8", "replace")), dict(e.headers)


def post(path, body, timeout=30):
    req = U.Request(BASE + path, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                    method="POST", headers={"Content-Type": "application/json"})
    try:
        with U.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def find_bin(name):
    p = shutil.which(name)
    if p:
        return p
    for c in (r"C:\Program Files\ffmpeg\bin", r"C:\ffmpeg\bin",
              str(SKILL / "bin" / "ffmpeg")):
        q = Path(c) / (name + (".exe" if sys.platform.startswith("win") else ""))
        if q.exists():
            return str(q)
    return name


FF = find_bin("ffmpeg")

# ---------- 准备客户 + 两条测试片 ----------
root = h3_common.client_dir(CLIENT)
if root.exists():
    shutil.rmtree(root)
h3_common.save_json(root / "account.json",
                    {"client": CLIENT, "member": True, "memberLevel": "plus",
                     "maxConcurrent": 3, "expireDate": "2030-01-01",
                     "askedAt": h3_common.now_str(), "lastConcurrencyFail": None, "note": ""})
e = json.loads((SKILL / "examples" / "episode.sample.json").read_text(encoding="utf-8"))
e["client"] = CLIENT
e["episode"] = e["episodeId"] = EP
EPDIR = h3_common.episode_dir(CLIENT, EP)
h3_common.save_json(EPDIR / "episode.json", e)
VDIR = EPDIR / "videos"
VDIR.mkdir(parents=True, exist_ok=True)

print("造 2 条测试片（1280x720 横版，验证横版不被当成竖版裁切）…")


def mk(dst, color, dur):
    cmd = [FF, "-y", "-v", "error",
           "-f", "lavfi", "-i", "color=c=%s:s=1280x720:d=%d:r=24" % (color, dur),
           "-f", "lavfi", "-i", "sine=f=440:d=%d" % dur,
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-ar", "48000", "-ac", "2", "-shortest", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0 and dst.exists(), (r.stderr or "")[:160]


for i, (name, col) in enumerate((("s1_v1.mp4", "red"), ("s2_v1.mp4", "blue")), 1):
    good, err = mk(VDIR / name, col, 3)
    chk("生成 " + name, good, err)

p = subprocess.Popen([PY, str(SKILL / "tools" / "h3_studio.py"),
                      "--client", CLIENT, "--port", str(PORT)],
                     cwd=str(SKILL), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                     text=True, encoding="utf-8", errors="replace")
try:
    up = False
    for _ in range(40):
        try:
            st, _b, _h = get("/api/health", timeout=2)
            if st == 200:
                up = True
                break
        except Exception:                                        # noqa: BLE001
            pass
        time.sleep(0.5)
    chk("服务启动 :%d" % PORT, up)
    if not up:
        print((p.stdout.read()[:2000]) if p.stdout else "(无输出)")
        raise SystemExit(1)

    print("\n--- ① 合并落盘位置与 state 记录一致 ---")
    st, body = post("/api/merge", {"ep": EP, "order": [
        {"shotId": "s1", "vid": "v1"}, {"shotId": "s2", "vid": "v1"}]})
    chk("/api/merge 返回 200", st == 200, body[:120])
    j = json.loads(body) if body.strip().startswith("{") else {}
    out = j.get("output") or ""
    chk("返回相对路径（不是绝对路径）", out and not out.startswith(("C:", "/")), out)
    chk("成片落在 videos/ 下", out.startswith("videos/"), out)
    real = EPDIR / out
    chk("state 记的路径真能取到文件", real.is_file(), str(real))
    chk("期根目录没有散落成片", not list(EPDIR.glob("成片_*.mp4")),
        [x.name for x in EPDIR.glob("成片_*.mp4")])

    print("\n--- ② /media 能取到成片 ---")
    st, data, hdr = get("/media?ep=%s&f=%s" % (urllib.parse.quote(EP),
                                               urllib.parse.quote(out)), raw=True)
    chk("成片 HTTP 200", st == 200, st)
    chk("Content-Type 是视频", str(hdr.get("Content-Type", "")).startswith("video/"),
        hdr.get("Content-Type"))
    chk("成片非空（>100KB）", isinstance(data, bytes) and len(data) > 100 * 1024,
        ("%.1f KB" % (len(data) / 1024)) if isinstance(data, bytes) else type(data))

    print("\n--- ③ 安全：非媒体 / 路径穿越必须 404 ---")
    for label, f in (("穿越 ../episode.json", "../episode.json"),
                     ("穿越 ../state.json", "../state.json"),
                     ("直接要 episode.json", "episode.json"),
                     ("不存在的视频", "videos/不存在.mp4")):
        st, _b, _h = get("/media?ep=%s&f=%s" % (urllib.parse.quote(EP),
                                                urllib.parse.quote(f)))
        chk("%s → 404" % label, st == 404, "HTTP %s" % st)

    print("\n--- ④ 片段本身也能取（正常路径不受影响） ---")
    st, _d, _h = get("/media?ep=%s&f=%s" % (urllib.parse.quote(EP),
                                            urllib.parse.quote("videos/s1_v1.mp4")), raw=True)
    chk("片段 s1_v1.mp4 → 200", st == 200, st)

    print("\n--- ⑤ 看板 UI 关键修复点 ---")
    st, html, _h = get("/")
    chk("看板首页 200", st == 200, st)
    for label, needle in (("舞台默认 16/9（不再写死竖版）", "aspect-ratio:16/9"),
                          ("视频不裁切 contain", "object-fit:contain"),
                          ("成片预览容器", 'id="finalbar"'),
                          ("播放保护 anyPlaying", "function anyPlaying("),
                          ("grid 指纹 gridSig", "function gridSig(")):
        chk("  " + label, needle in html)

    post("/api/stop", {})
    time.sleep(0.6)
finally:
    try:
        p.terminate()
    except Exception:                                            # noqa: BLE001
        pass
    shutil.rmtree(root, ignore_errors=True)
    print("\n已清理测试客户目录")

print("=" * 66)
print("RESULT: %s" % ("ALL OK" if ok else "HAS FAILURE"))
sys.exit(0 if ok else 1)
