# -*- coding: utf-8 -*-
"""check_frames.py 回归 —— 出片后抽帧自检（防「烧进画面的字幕」/ 防「背景漂移」）

为什么必须测这个工具**本身**
--------------------------
它是全流程里**唯一**能自动发现「烧进画面的字幕」和「背景漂移」的环节。
2026-09-18 首跑，这两个问题都是**用户肉眼**发现的 —— 说明这个环节以前是空的。
工具哑了不会报错，只会安静地放行，所以必须正反打一遍：
干净的必须放行、坏的必须抓到、且**不许互相冤枉**。

合成素材怎么造（关键，改之前先看这段）
------------------------------------
用 `lavfi` 生成 640x360 / 2.4s 的纯色片，再用 `drawbox` 画「底部字幕带」：
  · 干净片：字幕带内容**静止** —— 边缘密度不随时间变，spread ≈ 1.1
  · 坏  片：字幕带内容**随时间开关** —— 模拟字幕逐句出现/消失，spread ≈ 6.0
振幅与真片坏样本同量级（真片：均值 10.1 · 波动 6.0），所以同一套阈值直接适用。
两侧都留了余量（1.1 / 6.0 vs 阈值 3.0），不会因为编码噪声翻面。

⚠️ 振幅调了三轮才够，别随手改密（每轮都实测过）：
   ① 实心大方块（间距 68px）              → spread 仅 0.3（被 96×8 降采样抹平）
   ② 细竖条 6px/8px × 30                  → spread 6.9，但**静止侧也有 2.1**
                                            （窄条招 x264 振铃，干净片余量太薄）
   ③ **宽竖条 10px/16px × 38 ↔ ×10 → spread 6.0 / 静止 1.1**  ← 现在用的
   密过头拿不到更大振幅：edgedetect 在 scale 之前跑，太密反而糊成一片灰。

背景漂移同理用「上部区域灰度」造：片子顶部亮(220) vs 形象照暗(42) → 差 +179。

背景漂移同理用「上部区域灰度」造：片子顶部亮(220) vs 形象照暗(42) → 差 +179。

零成本：不提交任务、不联网、不起服务，只调 ffmpeg 生成/读本地小文件。
⚠️ 需要 ffmpeg；找不到就整体 SKIP（不判失败）。
"""
import contextlib
import io
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
sys.path.insert(0, str(TOOLS))

from concat_by_order import ff                                    # noqa: E402
import check_frames as CF                                         # noqa: E402

PASS = FAIL = 0


def ck(cond, name, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  ← {extra}" if extra else ""))


FFMPEG = ff("ffmpeg")
SRC = (TOOLS / "check_frames.py").read_text(encoding="utf-8")
if not FFMPEG or not pathlib.Path(FFMPEG).exists():
    print("SKIP: 找不到 ffmpeg，跳过抽帧自检回归")
    sys.exit(0)

TMP = pathlib.Path(tempfile.mkdtemp(prefix="cf_"))
W, H, DUR = 640, 360, 2.4

# 形象照基准色（暗色影棚）：0x2a2a2a → 灰度 ≈ 42
BASE = "0x2a2a2a"
BASE_LUMA = 42.0
TOP_DARK = f"drawbox=x=0:y=0:w={W}:h=70:color={BASE}:t=fill"
TOP_BRIGHT = f"drawbox=x=0:y=0:w={W}:h=70:color=0xdcdcdc:t=fill"


def _comb(n, bar=10, gap=16, enable=None, y=296, h=32, x0=20):
    """底部的「竖条梳」= 模拟一行字幕的笔画。enable=None 表示全程都在（静止）。"""
    out, x = [], x0
    for _ in range(n):
        e = f":enable='{enable}'" if enable else ""
        out.append(f"drawbox=x={x}:y={y}:w={bar}:h={h}:color=white:t=fill{e}")
        x += bar + gap
    return ",".join(out)


# 静止：全程 38 根 → 每一帧都一样（实测 spread 1.11，远低于阈值 3）
BAND_STATIC = _comb(38)
# 变化：密 → 全空 → 稀（模拟字幕逐句出现/消失/换行；实测 spread 6.02）
BAND_CHANGING = _comb(38, enable="between(t,0,0.8)") + "," + _comb(10, enable="between(t,1.6,2.4)")


def _mk(name, vf):
    p = TMP / f"{name}.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi",
                    "-i", f"color=c={BASE}:s={W}x{H}:d={DUR}:r=25",
                    "-vf", vf, "-g", "5", "-pix_fmt", "yuv420p", str(p)],
                   capture_output=True)
    return p


# 形象照（供 ref_luma_of 当基准；单帧 png）
# ⚠️ 名字**不能**叫 host.png 放在 TMP 根：⑪ 会造 EP=TMP/episodes/第09期-测试，
#    而 check_episode 会向上找到 ep_dir.parent.parent，正好命中 TMP → 那一组
#    「找不到形象照要降级」的用例就永远测不到。
REF_PNG = TMP / "ref_sample.png"
subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi",
                "-i", f"color=c={BASE}:s={W}x{H}:d=1", "-frames:v", "1",
                str(REF_PNG)], capture_output=True)

# ---------------------------------------------------------------- 4 条素材
#   干净        暗背景 + 静止字幕带           → 必须放行
#   有字幕      暗背景 + 变化字幕带           → 抓字幕，别冤枉背景
#   背景漂移    亮背景 + 静止字幕带           → 抓背景，别冤枉字幕
#   两条都坏    亮背景 + 变化字幕带           → 两条都要报
V_CLEAN = _mk("clean", TOP_DARK + "," + BAND_STATIC)
V_SUBS = _mk("subs", TOP_DARK + "," + BAND_CHANGING)
V_DRIFT = _mk("drift", TOP_BRIGHT + "," + BAND_STATIC)
V_BOTH = _mk("both", TOP_BRIGHT + "," + BAND_CHANGING)

if not all(p.exists() for p in (V_CLEAN, V_SUBS, V_DRIFT, V_BOTH, REF_PNG)):
    print("FAIL: 合成素材生成失败（ffmpeg 滤镜链有问题）")
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1)

REF = CF.ref_luma_of(REF_PNG)
R_CLEAN = CF.check_video(V_CLEAN, ref_luma=REF, quiet=True)
R_SUBS = CF.check_video(V_SUBS, ref_luma=REF, quiet=True)
R_DRIFT = CF.check_video(V_DRIFT, ref_luma=REF, quiet=True)
R_BOTH = CF.check_video(V_BOTH, ref_luma=REF, quiet=True)
TXT = lambda r: "；".join(r["reasons"])                              # noqa: E731

# ================================================================ ① 别再踩的坑
print("--- ① 已经踩过的坑：不许回退 ---")
ck(CF.SUB_SPREAD_WARN == 3.0, "字幕阈值 = 3.0（真片实测：坏 6 / 好 ≤1）",
   str(CF.SUB_SPREAD_WARN))
ck(CF.BG_DELTA_WARN == 35.0, "背景阈值 = 35.0（真片实测：坏 +73 / 好 ≤+29）",
   str(CF.BG_DELTA_WARN))
ck(CF.GRID == (96, 8), "降采样网格 = 96×8", str(CF.GRID))
ck(not any("scale=1:1" in l for l in SRC.splitlines()
           if ("edgedetect" in l or "crop=" in l)),
   "滤镜链里不许再出现 scale=1:1 —— 边缘稀疏时 8 位缩放在这一步就截断成 0"
   "（踩过：6 片读数全 0，白测一轮）")
ck(SRC.count("scale=1:1") == SRC.count("`scale=1:1`"),
   "该字符串只允许出现在注释/文档里当反面教材，不许出现在代码里")
ck("gray16le" not in SRC, "也不许改成 gray16le 绕（同因，无效）")
ck("upper_luma(p, None, w, h)" in SRC,
   "形象照基准必须 t=None（单帧走 image2，-ss 0 在输入前会空跑出 0 字节）")
ck("t is not None" in SRC and "_grid_mean" in SRC,
   "seek 开关做成了显式参数（而不是靠调用方传 -ss 0 蒙）")
ck("行剖面" in SRC and "弃用" in SRC,
   "已弃用的信号在注释里写明「别再加回来」（干净的 s2_v2 比值 2.09 反高于有字幕的 1.70）")
ck(CF.MIN_VALID_SEC >= 1.0, "有最短时长保护（太短的片子不采样）")

# ================================================================ ② _stats 数学
print()
print("--- ② _stats：波动 = max-min，None 不计入 ---")
st = CF._stats([3.0, 9.0, 1.0, None, 5.0])
ck(st.get("n") == 4, f"None 被剔除（实得 n={st.get('n')}）")
ck(st.get("spread") == 8.0, f"spread = max-min = 8.0（实得 {st.get('spread')}）")
ck(st.get("mean") == 4.5, f"mean = 4.5（实得 {st.get('mean')}）")
ck(st.get("min") == 1.0 and st.get("max") == 9.0, "min/max 正确")
ck(CF._stats([]) == {}, "空输入返回空 dict（不炸 ZeroDivision）")
ck(CF._stats([None, None]) == {}, "全是 None 也返回空 dict")

# ================================================================ ③ 单帧图基准
print()
print("--- ③ 形象照基准：单帧图不 seek ---")
ck(REF is not None, f"ref_luma_of 读出了形象照灰度（实得 {REF}）")
ck(REF is not None and abs(REF - BASE_LUMA) < 8,
   f"读到 ≈ {BASE_LUMA:.0f}（纯色 {BASE} 的理论灰度）→ 说明真的解出了帧，不是 0",
   str(REF))
w0, h0, _ = CF._dim(REF_PNG)
ck(CF.upper_luma(REF_PNG, None, w0, h0) is not None,
   "同参数直接调 upper_luma(t=None) 也有值（基准读不出来的病根就在这）")
ck(CF.ref_luma_of(TMP / "根本没有这个文件.png") is None, "文件不存在 → 返回 None（不炸）")
ck(CF.ref_luma_of(TMP) is None, "传目录 → 返回 None（不炸）")

# ================================================================ ④ 干净片放行
print()
print("--- ④ 干净片：必须放行（不能天天狼来了）---")
ck(R_CLEAN["verdict"] == "ok", f"verdict = ok（实得 {R_CLEAN['verdict']}）", TXT(R_CLEAN))
ck(R_CLEAN["sub"]["spread"] < CF.SUB_SPREAD_WARN,
   f"静止字幕带波动 {R_CLEAN['sub']['spread']} < 阈值 {CF.SUB_SPREAD_WARN:g}",
   str(R_CLEAN["sub"]))
ck(abs(R_CLEAN["bg"]["delta"]) < CF.BG_DELTA_WARN,
   f"背景差 {R_CLEAN['bg']['delta']:+.1f} 在阈值内")
ck("没发现可疑" in TXT(R_CLEAN), "理由就写「没发现可疑」")
ck("疑似" not in TXT(R_CLEAN), "没有半个「疑似」字样")
ck(R_CLEAN["size"] == f"{W}x{H}", f"带上了分辨率 {R_CLEAN['size']}")
ck(abs(R_CLEAN["durationSec"] - DUR) < 0.15, f"带上了时长 {R_CLEAN['durationSec']}s")

# ================================================================ ⑤ 字幕要抓到
print()
print("--- ⑤ 烧入字幕：抓到，且不许冤枉背景 ---")
ck(R_SUBS["verdict"] == "suspect", f"verdict = suspect（实得 {R_SUBS['verdict']}）", TXT(R_SUBS))
ck(R_SUBS["sub"]["spread"] >= CF.SUB_SPREAD_WARN,
   f"字幕带波动 {R_SUBS['sub']['spread']} ≥ 阈值 {CF.SUB_SPREAD_WARN:g}"
   f"（点值 {' '.join(str(int(v)) for v in R_SUBS['sub']['values'] if v is not None)}）")
ck("疑似烧入字幕" in TXT(R_SUBS), "理由是「疑似烧入字幕」")
ck("请看抽帧拼图确认" in TXT(R_SUBS), "并告诉人去哪儿确认（抽帧拼图）")
ck(R_SUBS["bg"].get("suspect") is False,
   f"背景没被冤枉（差 {R_SUBS['bg']['delta']:+.1f}）")
ck("疑似背景漂移" not in TXT(R_SUBS), "理由里没有背景那一条")
# 判据是「波动」不是「均值」。真片上坏片均值更高（10.1 vs 6.0~7.6），
# 但本素材的坏片有空窗期，均值反而更低（3.9 vs 7.0）—— 方向都能反，
# 所以**只有波动能当判据**。这条断言就是把这个事实钉住。
ck(R_SUBS["sub"]["spread"] > R_CLEAN["sub"]["spread"] * 2,
   f"波动才是判据：坏 {R_SUBS['sub']['spread']} vs 干净 {R_CLEAN['sub']['spread']}"
   f"（≥2 倍才有区分度）")
ck(R_SUBS["sub"]["mean"] < R_CLEAN["sub"]["mean"],
   f"反例实测：坏片均值 {R_SUBS['sub']['mean']} 反而**低于**干净片 "
   f"{R_CLEAN['sub']['mean']} → 均值绝不可当判据")

# ================================================================ ⑥ 背景要抓到
print()
print("--- ⑥ 背景漂移：抓到，且不许冤枉字幕 ---")
ck(R_DRIFT["verdict"] == "suspect", f"verdict = suspect（实得 {R_DRIFT['verdict']}）", TXT(R_DRIFT))
ck(R_DRIFT["bg"].get("suspect") is True,
   f"背景差 {R_DRIFT['bg']['delta']:+.1f} ≥ 阈值 ±{CF.BG_DELTA_WARN:g}")
ck("疑似背景漂移" in TXT(R_DRIFT), "理由是「疑似背景漂移」")
ck("vs 形象照" in TXT(R_DRIFT), "理由里给出了对比（vs 形象照）")
ck(R_DRIFT["sub"]["spread"] < CF.SUB_SPREAD_WARN,
   f"字幕没被冤枉（波动 {R_DRIFT['sub']['spread']}）")
ck("疑似烧入字幕" not in TXT(R_DRIFT), "理由里没有字幕那一条")
ck(R_DRIFT["bg"].get("ref") is not None and abs(R_DRIFT["bg"]["ref"] - REF) < 0.01,
   "报告里记了基准值，事后能复核")

# ================================================================ ⑦ 两条都坏
print()
print("--- ⑦ 两条同时坏：两条理由都要给（别只看第一条就走）---")
ck(R_BOTH["verdict"] == "suspect", "verdict = suspect")
ck(len(R_BOTH["reasons"]) == 2, f"给了 2 条理由（实得 {len(R_BOTH['reasons'])}）", TXT(R_BOTH))
ck("疑似烧入字幕" in TXT(R_BOTH) and "疑似背景漂移" in TXT(R_BOTH), "字幕 + 背景都在")

# ================================================================ ⑧ 异常与参数
print()
print("--- ⑧ 异常输入：报告要能解释，不是崩 ---")
_e = CF.check_video(TMP / "没有这个.mp4", quiet=True)
ck(_e["verdict"] == "error" and "视频不存在" in TXT(_e), "文件不存在 → error + 说人话")
V_TINY = TMP / "tiny.mp4"
subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi",
                "-i", f"color=c={BASE}:s={W}x{H}:d=0.5:r=25",
                "-pix_fmt", "yuv420p", str(V_TINY)], capture_output=True)
_t = CF.check_video(V_TINY, quiet=True)
ck(_t["verdict"] == "error", f"0.5s 的片子 → error（实得 {_t['verdict']}）", TXT(_t))
ck("太短" in TXT(_t), "理由说「太短」而不是硬算出一堆 0")
_ns = CF.check_video(V_CLEAN, ref_luma=None, quiet=True)
ck("bg" in _ns and "ref" not in _ns.get("bg", {}),
   "不给 --ref 时跳过背景比对（不编一个基准出来）")
ck(_ns["verdict"] == "ok", "没给基准时干净片照样放行")
_s4 = CF.check_video(V_SUBS, ref_luma=REF, samples=4, quiet=True)
ck(_s4["sub"]["n"] == 4, f"--samples 生效（实得 {_s4['sub']['n']}）")
ck(len(_s4["sub"]["values"]) == 4, "点值个数跟着 samples 走")
ck(CF.check_video(V_SUBS, ref_luma=REF, quiet=True)["sub"]["n"] == CF.SAMPLES,
   f"默认 {CF.SAMPLES} 个采样点")
ck(CF._grid_mean(V_CLEAN, None, f"scale={CF.GRID[0]}:{CF.GRID[1]}", *CF.GRID) is not None,
   "_grid_mean 在 t=None 下也能用（不 seek 的路径是通的）")

# ================================================================ ⑨ 抽帧拼图
print()
print("--- ⑨ 抽帧拼图：可疑时给人一眼确认的东西 ---")
SH = TMP / "sheet"
sheet = CF.make_sheet(V_SUBS, SH / "s2_v1_band.jpg", samples=8)
ck(sheet is not None and pathlib.Path(sheet).exists(), "拼图落盘了")
ck(pathlib.Path(sheet).stat().st_size > 2000, "拼图不是空文件")
_i = CF.probe(pathlib.Path(sheet)) if hasattr(CF, "probe") else None
if _i:
    _sv = next((s for s in _i.get("streams") or [] if s.get("codec_type") == "video"), {})
    _sw, _sh = int(_sv.get("width") or 0), int(_sv.get("height") or 0)
    ck(_sw == 900, f"每行缩到 900 宽（实得 {_sw}）")
    # 1 列 × 8 行：行高应 = 裁带高度按 900 宽等比缩放后的值
    _band_h = max(16, int(H * CF.BAND_H_FRAC))
    _want_row = _band_h * 900 / W
    ck(abs(_sh / 8 - _want_row) <= 4,
       f"tile=1x8 竖排 8 行：总高 {_sh} / 8 = {_sh/8:.0f} ≈ 单行 {_want_row:.0f}"
       f"（一条字幕一行，从上往下扫）")
else:
    ck(False, "ffprobe 读不出拼图信息")

# ================================================================ ⑩ CLI
print()
print("--- ⑩ 命令行：退出码要能被脚本用 ---")
CFF = TOOLS / "check_frames.py"


def _cli(*args):
    return subprocess.run([sys.executable, str(CFF), *[str(a) for a in args]],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", cwd=str(SKILL))


r_ok = _cli(V_CLEAN, "--ref", REF_PNG)
ck(r_ok.returncode == 0, f"干净片退出码 0（实得 {r_ok.returncode}）", (r_ok.stdout or "")[-400:])
r_bad = _cli(V_SUBS, "--ref", REF_PNG)
ck(r_bad.returncode == 1, f"可疑片退出码 1（实得 {r_bad.returncode}）")
ck("疑似烧入字幕" in (r_bad.stdout or ""), "终端把可疑结论打出来了（人看得见）")
ck("字幕带边缘密度" in (r_bad.stdout or ""), "终端给出原始读数，方便复盘")
r_np = _cli()
ck(r_np.returncode == 2, f"不给参数退出码 2（实得 {r_np.returncode}）")
JSONOUT = TMP / "rep.json"
r_js = _cli(V_SUBS, "--ref", REF_PNG, "--json", JSONOUT)
ck(JSONOUT.exists(), "--json 写报告了")
if JSONOUT.exists():
    _j = json.loads(JSONOUT.read_text(encoding="utf-8"))
    ck(_j.get("verdict") == "suspect", "报告里的 verdict 和终端一致")
    ck("sub" in _j and "bg" in _j, "报告含两块读数（字幕 / 背景）")

# ================================================================ ⑪ 整期模式
print()
print("--- ⑪ --episode：一期一次全扫，成片要排除 ---")
EP = TMP / "episodes" / "第09期-测试"
(EP / "videos").mkdir(parents=True, exist_ok=True)
shutil.copy2(REF_PNG, EP / "host.png")
shutil.copy2(V_CLEAN, EP / "videos" / "s1_v1.mp4")
shutil.copy2(V_SUBS, EP / "videos" / "s2_v1.mp4")
shutil.copy2(V_SUBS, EP / "videos" / "s2_v2.mp4")
shutil.copy2(V_CLEAN, EP / "videos" / "成片_v1.mp4")
(EP / "episode.json").write_text(json.dumps(
    {"episode": "第09期-测试", "images": {"host": "host.png"}}, ensure_ascii=False),
    encoding="utf-8")

_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    reps = CF.check_episode(EP, sheet_dir=EP / "qc", quiet=False)
print(("      " + _buf.getvalue().strip().replace("\n", "\n      "))[:1200])
ck(len(reps) == 3, f"3 个分镜版本被检查（实得 {len(reps)}）")
ck(all("成片" not in r["video"] for r in reps), "「成片_*.mp4」被排除（它是拼出来的，不是素材）")
ck(sum(1 for r in reps if r["verdict"] == "suspect") == 2, "2 条可疑（s2 的两个版本）")
ck(all(r["bg"].get("ref") is not None for r in reps),
   "整期模式自动从 episode.json 取到形象照当基准")
ck(len(list((EP / "qc").glob("*.jpg"))) == 3, "每条都导了抽帧拼图")
ck("结论：3 条里 2 条可疑" in _buf.getvalue(), "结尾给了总账（几比几）")
ck("疑似烧入字幕" in _buf.getvalue(), "可疑项在结尾逐条列出来了")
_only = CF.check_episode(EP, only_shot="s2", quiet=True)
ck(len(_only) == 2, f"--shot s2 只查 s2 的两个版本（实得 {len(_only)}）")
ck(all(r["video"].startswith("s2_") for r in _only), "过滤是按前缀来的，没串镜")
# 基准取不到时的降级
(EP / "host.png").rename(EP / "host_gone.png")
_b2 = io.StringIO()
with contextlib.redirect_stdout(_b2):
    r2 = CF.check_episode(EP, only_shot="s1", quiet=True)
ck(all(x["bg"].get("ref") is None for x in r2), "找不到形象照 → 跳过背景比对（不编基准）")
ck(all(x["verdict"] == "ok" for x in r2), "跳过背景后仍然照常判字幕")
(EP / "host_gone.png").rename(EP / "host.png")

# ================================================================ ⑫ quiet
print()
print("--- ⑫ quiet=True：后台轮询调它，绝不能往日志里灌 ---")
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    CF.check_video(V_SUBS, ref_luma=REF, quiet=True)
ck(_buf.getvalue() == "", f"quiet 模式零输出（实得 {len(_buf.getvalue())} 字符）")
_buf2 = io.StringIO()
with contextlib.redirect_stdout(_buf2):
    CF.check_video(V_SUBS, ref_luma=REF, quiet=False)
ck("字幕带边缘密度" in _buf2.getvalue(), "非 quiet 模式正常打印")

# ================================================================ ⑬ 流程接入
print()
print("--- ⑬ 接入：出片即自检、结论进看板 ---")
HSRC = (TOOLS / "h3_studio.py").read_text(encoding="utf-8")
ck("import check_frames as CF" in HSRC, "h3_studio 引了 check_frames")
ck("def qc_check" in HSRC, "有 qc_check 方法")
ck("def _host_image" in HSRC, "有 _host_image（拿形象照当背景基准）")
ck("self.qc_check(ep, task, vid)" in HSRC, "poll_one 出片后自动调它")
ck('task["qc"] = rep' in HSRC, "结论写回 task（落 queue.json，看板才拿得到）")
ck('"qc": t.get("qc")' in HSRC, "state() 把 qc 透给前端")
ck("except Exception" in HSRC[HSRC.index("def qc_check"):HSRC.index("def qc_check") + 2600],
   "自检异常被吞掉 —— 自检再烂也不许把出片流程带崩")
ck("BP.finalize_prompt" in HSRC, "提交路径也走引号剥离（字幕元凶两道闸）")
# 🔴 2026-09-21：平台侧失败**必须把真实原因扒回来** —— 第02期 s2 连败 3 次时
#    queue.json 里只有一句「平台侧失败」，盲重试白花钱；真实原因只有 v2 接口给
#    （exception_type / node_name），`/task/openapi/status` 只回一个 FAILED。
ck("SUB.fail_reason" in HSRC, "poll_one 失败分支要扒平台真实原因")
ck('task["failReason"]' in HSRC and 'task["failCode"]' in HSRC,
   "失败原因要落进 task（看板/排障能看见）")
SUBSRC = (TOOLS / "submit_h3.py").read_text(encoding="utf-8")
ck("def fail_reason" in SUBSRC and "failedReason" in SUBSRC,
   "submit_h3 提供 fail_reason()，且认 v2 的 failedReason 字段")
ck("OutOfMemoryError" not in HSRC,
   "别把具体异常名写死在 h3_studio（要通用地展示平台给的原因）")
BUI = (TOOLS / "board_ui.py").read_text(encoding="utf-8")
ck("qc bad" in BUI and "qc ok" in BUI, "看板卡片渲染自检结论（ok/bad 两态）")
ck("class=\"qcw\"" in BUI, "版本芯片上有 ⚠ 徽标")
ck("v.qc && v.qc.verdict" in BUI or "(v.qc && v.qc.verdict)" in BUI,
   "gridSig 指纹含 qc（结论变了要重画）")

shutil.rmtree(TMP, ignore_errors=True)
print()
print(f"RESULT: {'ALL OK' if FAIL == 0 else 'FAILED'} — {PASS} 项通过 / {FAIL} 项失败")
sys.exit(1 if FAIL else 0)
