# -*- coding: utf-8 -*-
"""上游修复回归 —— 「客户机上打过的补丁，必须留在上游」。

背景（2026-09-24 客户机升级报告）
--------------------------------
客户那边在覆盖安装 v1.17 之前做了三方比对（纯净 v1.16 zip / 已装副本 / 新 v1.17 包），
发现**已装副本比上游包多出 6 组真修复**，而 v1.17 包里一组都没有 ——
也就是说：**版本号更新 ≠ 含旧修复，直接覆盖会静默回退**。

本套件把其中 5 组固化成断言（第 6 组「情绪旋钮 emo_text/emo_vector」属**功能扩展**
而非缺陷，另行评估）。以后谁把它们改回去，这里立刻红。

再犯的代价（每条都是客户实测过的现象）
--------------------------------------
① 素材名带中文 → 上传报 `[Errno 22]` → **整期卡死在语音阶段**（中文客户 100% 中招）
③ 纯英文行音节算 0 → 被 `make_units` **整行丢掉**，而机械自检看不出来（**静默错配**）
④ 临时文件删不掉（宿主批量删除守卫抛 `SystemExit`）→ 切片已真切完却**整体判失败**
⑤ 数据挪到 D 盘后：体检误报「还没有客户目录」、`--list` 空、**排障日志一条都捞不到**
⑥ 空目录 / 拷了一半的期目录 → 历史里冒出「📺 某期 · 0 段」**幽灵条目**

零成本：不提交、不联网、不起服务。
"""
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TOOLS))

import _env                                                              # noqa: E402
_env.rerun_if_shimmed()

SANDBOX = pathlib.Path(tempfile.mkdtemp(prefix="upfix_"))
SANDBOX.mkdir(parents=True, exist_ok=True)
_env.pin_clients_dir(SANDBOX)

import bootstrap as BS                                                   # noqa: E402
import h3_common as HC                                                   # noqa: E402
import new_episode as NE                                                 # noqa: E402
import plan_cuts as PC                                                   # noqa: E402
import split_audio as SA                                                 # noqa: E402
import submit_h3 as SUB                                                  # noqa: E402

HC.patch_stdio()

PASS = FAIL = 0


def ck(cond, name, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  ← {extra}" if extra else ""))


def src(rel):
    return (SKILL / rel).read_text(encoding="utf-8")


def code_only(rel):
    """只留代码、去掉 `#` 注释 —— 源码守卫别被自己写的注释绊倒。

    （实测踩过：修复时在注释里写「不能是 `SKILL_DIR / "clients"`」，
      然后守卫就命中了这句注释，报到像代码没改一样。）
    """
    return "\n".join(ln.split("#", 1)[0] for ln in src(rel).splitlines())


# ==================================================================== ① 中文素材名
print("--- ① 素材名含中文也能上传（P0：否则整期卡死在语音阶段）---")
a1 = SUB._ascii_upload_name("音色.mp3")
ck(a1.startswith("upload_") and a1.endswith(".mp3"),
   "中文名 → upload_<hash>.mp3（ASCII + 保留扩展名）", a1)
try:
    a1.encode("ascii")
    ck(True, "结果是纯 ASCII（能进 HTTP 头）")
except UnicodeEncodeError:
    ck(False, "结果是纯 ASCII", a1)
ck(SUB._ascii_upload_name("voice.mp3") == "voice.mp3",
   "本来就是 ASCII 的名字原样放行（不去动它）")
ck(SUB._ascii_upload_name("客户念好的.wav").endswith(".wav"),
   "扩展名跟着原文件（mime 判断靠它）")
ck(SUB._ascii_upload_name("甲.mp3", b"same-bytes") == SUB._ascii_upload_name("乙.mp3", b"same-bytes"),
   "同一份内容 → 同一个名字（平台侧可复用，不重复传）")
ck(SUB._ascii_upload_name("甲.mp3", b"aa") != SUB._ascii_upload_name("甲.mp3", b"bb"),
   "不同内容 → 不同名字（不会互相覆盖）")
_s = src("tools/submit_h3.py")
ck("_ascii_upload_name(p, file_data)" in _s,
   "★ 源码守卫：upload_image 里真的调了它（不是写了函数没人用）")
ck('filename = p.name' not in _s,
   "★ 源码守卫：不再把原始文件名直接拼进 multipart 头")

# ==================================================================== ③ 英文行不丢
print("--- ③ 纯英文行不再被丢掉 / 中英混排不再切歪 ---")
ck(HC.syllables("English, AI, and going global.") > 0,
   "纯英文句子音节数 > 0（旧版 = 0 → 整行被丢）",
   str(HC.syllables("English, AI, and going global.")))
ck(HC.syllables("OK") > 0 and HC.syllables("hello world") > 0, "短英文词也算得出音节")
# 🔴 中文口径**一个字都不能变** —— 这是本组修复的红线
ck(HC.syllables("纯中文一句话。") == 6, "★ 纯中文口径不变（6 字 = 6 音节）",
   str(HC.syllables("纯中文一句话。")))
ck(HC.syllables("长期深度使用AI的我发现一个很严重的问题。") >= 19,
   "中英混排照旧稳妥（英文额外计入，不是替换）")
_notes = []
_u = PC.make_units("English, AI, and going global.", 5.0, _notes)
ck(len(_u) == 1 and _u[0]["text"] == "English, AI, and going global.",
   "★ 纯英文句子在 make_units 里**不再消失**", str(_u))
_mixed = PC.make_units("我们做 AI 产品。English line here.", 12.0, [])
ck(all(u["syl"] > 0 for u in _mixed), "每个单元音节数都 > 0（不会再被静默跳过）")
ck(not any(u.get("hard") for u in PC.make_units("English, AI, and going global.", 5.0, [])),
   "正常长度的英文句子不再被误判成超长而硬切")
_e = PC.hard_split("English, AI, and going global. we are building products", 2)
ck(len(_e) >= 1 and all(x.strip() for x in _e), "英文硬切不产生空段", str(_e))
ck(" glob" not in _e[0] or _e[0].rstrip().endswith("global."),
   "★ 英文硬切落在词边界（不再把单词劈成 glob|al）", str(_e))
_cn = PC.hard_split("这是一句很长的中文文案需要被硬切开来看效果", 2)
ck(_cn == [s for s in _cn if s] and len(_cn) == 2,
   "纯中文硬切行为不变（仍按字符均分）", str(_cn))

# ==================================================================== ④ 清理不许失败
print("--- ④ 临时文件删不掉，不许把主流程判成失败 ---")
ck(callable(getattr(HC, "safe_unlink", None)), "h3_common.safe_unlink 存在")
ck(callable(getattr(SA, "_safe_unlink", None)), "split_audio._safe_unlink 存在")
_tmpf = SANDBOX / "_probe.txt"
_tmpf.write_text("x", encoding="utf-8")
ck(HC.safe_unlink(_tmpf) is True and not _tmpf.exists(), "safe_unlink 正常删得掉")
ck(HC.safe_unlink(SANDBOX / "根本没有这个文件.txt") is True, "文件不存在也不报错")


class _Boom:
    """模拟宿主的批量删除守卫：unlink 时抛 SystemExit（穿透一切 except Exception）。"""
    def __init__(self, real):
        self._real = real

    def __call__(self, *a, **kw):
        raise SystemExit(1)


_orig = pathlib.Path.unlink
try:
    pathlib.Path.unlink = _Boom(_orig)              # type: ignore[assignment]
    got = HC.safe_unlink(SANDBOX / "whatever.txt")
    ck(got is False, "★ 被守卫拦下（SystemExit）→ 返回 False 而不是把异常放出去")
    got2 = SA._safe_unlink(SANDBOX / "whatever.txt")
    ck(got2 is False, "★ split_audio 那份同样能吞住（切片真切完也不会被判失败）")
finally:
    pathlib.Path.unlink = _orig                      # type: ignore[assignment]
_pc = code_only("tools/plan_cuts.py")
_sa = code_only("tools/split_audio.py")
ck("Path(ana).unlink(" not in _pc, "★ 源码守卫：plan_cuts 里没有裸 unlink 了")
ck("ana.unlink(" not in _sa, "★ 源码守卫：split_audio 里没有裸 unlink 了")
ck("_safe_unlink(ana)" in _sa or "safe_unlink(ana)" in _pc,
   "★ 源码守卫：两处都是走 safe 版本删临时分析文件")

# ==================================================================== ⑤ 存储感知
print("--- ⑤ 数据挪到别的盘后，体检/列表/日志仍找得到 ---")
_cust = SANDBOX / "测试客户Z"
(_cust / "episodes" / "第01期-A").mkdir(parents=True, exist_ok=True)
# 第01期-A：有 episode.json、但 shots 还是空的（= 还没切割的合法期，必须照常列出）
(_cust / "episodes" / "第01期-A" / "episode.json").write_text(
    json.dumps({"episode": "第01期-A", "stage": "tts", "shots": []}, ensure_ascii=False),
    encoding="utf-8")
(_cust / "account.json").write_text(json.dumps({"client": "测试客户Z", "apiKey": "k"}),
                                    encoding="utf-8")
(_cust / "studio.log").write_text("hello log\n", encoding="utf-8")
ck(BS.first_client() == "测试客户Z",
   "★ bootstrap.first_client() 跟着 clients_dir() 走（体检不再误报「没有客户目录」）",
   BS.first_client())
_ok, how = BS.api_key_ok()
ck(_ok is True, "key 体检照常通过（来源可能是技能 .apikey，但**不许**因为数据挪走就报没有）", how)
_sb = code_only("tools/start_board.py")
_wp = code_only("tools/wait_port.py")
_bp = code_only("tools/bootstrap.py")
_ne = code_only("tools/new_episode.py")
# 🔴 2026-09-30 补第五处（本机实锤）：v1.18 ④ 漏了 h3_studio.first_client() ——
#    它才是 `start_board.py` 不带 --client 启动（.bat / 开机自启的默认路径）取客户名的来源。
_hs = code_only("tools/h3_studio.py")
for rel, t in (("bootstrap.py", _bp), ("start_board.py", _sb),
               ("wait_port.py", _wp), ("new_episode.py", _ne),
               ("h3_studio.py", _hs)):
    ck('SKILL_DIR / "clients"' not in t,
       f"★ 源码守卫：{rel} 里不再写死 SKILL_DIR / \"clients\"")
ck("clients_dir()" in _wp, "wait_port 用 clients_dir() 找日志（看板起不来时的第一现场证据）")
ck("clients_dir()" in _sb, "start_board 用 clients_dir() 捞日志尾巴")

# ==================================================================== ⑥ 幽灵期
print("--- ⑥ 历史里不再出现「0 段」幽灵条目 ---")
(_cust / "episodes" / "第02期-空目录").mkdir(parents=True, exist_ok=True)   # 没有 episode.json
_real = _cust / "episodes" / "第03期-真期"
_real.mkdir(parents=True, exist_ok=True)
(_real / "episode.json").write_text(json.dumps(
    {"episode": "第03期-真期", "stage": "tts", "shots": []}, ensure_ascii=False),
    encoding="utf-8")
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    NE.list_all()
_out = _buf.getvalue()
ck("第03期-真期" in _out, "有 episode.json 的期照常列出", _out.strip()[:120])
ck("第02期-空目录" not in _out, "★ 没有 episode.json 的目录被跳过（幽灵条目消失）")
ck("第01期-A" in _out, "还没切割（shots 为空）的合法期照样列出")
ck('SKILL_DIR / "clients"' not in _ne, "★ 源码守卫：list_all 也走 clients_dir()")

# ==================================================================== ⑦ 英文期不做 ASR 字级精修
# 2026-09-26（C1 第01期・英文口播 81.6s 实测）：Paraformer 是中文模型，对英文只能给出
# "按拼音近似"的字符序列，字↔时刻映射是错的 → refine_lines_by_asr() 把 **7/7 段的 line
# 全切在单词中间**（`just sixty three.` / `ly respected, and he had already…` /
# `e, life doesn't really care…`）。切点本身没问题（来自静音吸附 15/15），坏的只是文字。
# 修法：文案汉字占比 < 0.2 → 整段跳过字级精修。中文口径不许被这条守卫误伤。
print("--- ⑦ 英文口播不再被 ASR 精修切坏 line（2026-09-26）---")
_en_line1 = "Take three seconds and leave a flower for him."
_en_line2 = ("I just got some really shocking news today.\n"
             "Liu Huan, one of China's most iconic singers, passed away at just sixty three.")
_en_text = _en_line1 + "\n" + _en_line2
_en_segs = [{"id": "s1", "start": 0.0, "end": 6.0, "durationSec": 6.0,
             "line": _en_line1, "syllables": 10},
            {"id": "s2", "start": 6.0, "end": 13.63, "durationSec": 7.63,
             "line": _en_line2, "syllables": 30}]
_en_words = [{"word": "Take", "start": 0.0, "end": 0.4},
             {"word": "three", "start": 0.4, "end": 0.8},
             {"word": "seconds", "start": 0.8, "end": 1.3}]
_en_notes = []
_en_r = PC.refine_lines_by_asr({"segments": [dict(s) for s in _en_segs]},
                               _en_text, _en_words, _en_notes)
ck(any("跳过 ASR 字级精修" in n for n in _en_notes),
   "★ 英文文案 → 明确跳过字级精修并给出说明（不再静默切坏 line）", _en_notes[:1])
ck(_en_r["segments"][0]["line"] == _en_line1 and _en_r["segments"][1]["line"] == _en_line2,
   "★ line 原样保留，不会被切在单词中间")
ck(all(not s["line"].startswith(("ly ", "e, ", "just ", "ith ")) for s in _en_r["segments"]),
   "★ 不再出现「ly respected」「e, life doesn't」这类半截词开头")
_zh_notes = []
PC.refine_lines_by_asr({"segments": [{"id": "s1", "start": 0.0, "end": 3.0, "durationSec": 3.0,
                                      "line": "大家好，欢迎来到本期节目。"}]},
                       "大家好，欢迎来到本期节目。",
                       [{"word": c, "start": i * 0.3, "end": i * 0.3 + 0.25}
                        for i, c in enumerate("大家好欢迎来到本期节目")], _zh_notes)
ck(not any("跳过 ASR 字级精修" in n for n in _zh_notes),
   "★ 中文文案不受影响（照常走字级精修，口径没动）", _zh_notes[:1])
ck("跳过 ASR 字级精修" in code_only("tools/plan_cuts.py"),
   "★ 源码守卫：plan_cuts 里留着这条守卫（防被改回去 = 静默回退）")

# ==================================================================== ⑧ first_client 第五处
# 2026-09-30（本机实锤 · v1.18 ④ 的**漏网第五处**）。现象：数据目录按 Step 0 ③ 挪到
# D 盘（推荐配置）后，`start_board.py` **不带 --client** 启动（= `.bat` 启动器 / 开机自启的
# 默认路径）拿到的是空客户名 → `Studio.empty = True` → 看板起来是**首次引导页**，
# 客户一看"我的期全没了"。根因：`h3_studio.first_client()` 还写死 `SKILL_DIR / "clients"`。
print("--- ⑧ first_client() 第五处也必须跟着 clients_dir()（2026-09-30）---")
import h3_studio as HS                                                   # noqa: E402
ck(os.path.normcase(str(HC.clients_dir())) == os.path.normcase(str(SANDBOX)),
   "（前提）clients_dir() 确实指向沙箱（数据在别的盘）", str(HC.clients_dir()))
ck(HS.first_client() == "测试客户Z",
   "★ h3_studio.first_client() 跟着 clients_dir() 走 —— 数据挪盘后看板不再起成空态",
   HS.first_client())

# ==================================================================== ⑨ 安全整改守卫
# 2026-11-07：技能在别的 agent 那边过安装审核被拦，逐条整改后加这道守卫 ——
# 这几条**被改回去就是静默回退**，而且回退后本地一切照跑、只有审核才炸，最难发现。
print("--- ⑨ 安全整改：不碰宿主保护 / 不读宿主密钥 / 看板只认本机来源（2026-11-07）---")


def _prod_src(name):
    return (SKILL / "tools" / name).read_text(encoding="utf-8")


# ⑨-a 产品代码一处都不许再摘宿主的批量删除守卫变量
_bad_pop = []
for _f in sorted((SKILL / "tools").glob("*.py")):
    if ".bak" in _f.name:
        continue
    for _i, _line in enumerate(_f.read_text(encoding="utf-8").splitlines(), 1):
        _code = _line.split("#")[0]
        if "CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR" in _code and ".pop(" in _code:
            _bad_pop.append(f"{_f.name}:{_i}")
        if "CODEBUDDY_TOOL_CALL_ID" in _code and ".pop(" in _code:
            _bad_pop.append(f"{_f.name}:{_i}")
ck(not _bad_pop, "★ 产品代码不再 pop 宿主的删除守卫/工具调用变量", _bad_pop)

# ⑨-b 不许读宿主记忆文件去猜 API Key
#     ⚠️ 判「代码里还有没有这个读取动作」，不判「文档里提没提」——
#     整改说明里必须能写清为什么删掉它，否则下一个人会把坑再挖一遍。
def _reads_host_memory(src):
    return ('"MEMORY.md"' in src) or ("'MEMORY.md'" in src)


_mem_readers = [f.name for f in sorted((SKILL / "tools").glob("*.py"))
                if ".bak" not in f.name and _reads_host_memory(f.read_text(encoding="utf-8"))]
ck(not _mem_readers, "★ 没有工具再去读 ~/.workbuddy/MEMORY.md 抓 Key", _mem_readers)
ck(not _reads_host_memory(_prod_src("h3_studio.py"))
   and not _reads_host_memory(_prod_src("bootstrap.py")),
   "★ h3_studio / bootstrap 的 Key 解析链彻底不做这件事")

# ⑨-c 客户语境改为显式声明（不再靠摘环境变量伪造）
ck("def in_agent_call(force_customer=False)" in _prod_src("start_board.py"),
   "★ start_board.in_agent_call() 支持显式 force_customer")
ck("--customer" in _prod_src("start_board.py")
   and "--customer" in _prod_src("autostart.py")
   and "--customer" in _prod_src("board_keeper.py"),
   "★ 自启与保活链路都用 --customer 显式声明，而非改环境变量")

# ⑨-d 看板：只监听回环 + 来源校验 + account 白名单
_stu = _prod_src("h3_studio.py")
ck('ThreadingHTTPServer(("127.0.0.1"' in _stu, "★ 看板仍只绑 127.0.0.1（不放公网）")
ck("def _origin_ok" in _stu and "_deny_cross_site" in _stu,
   "★ 看板有 Host/Origin/Sec-Fetch-Site 校验（挡 DNS rebinding 与 CSRF）")
ck("account_public" in _stu and "ACCOUNT_PUBLIC_KEYS" in _stu,
   "★ /api/state 只吐 account 白名单字段（密钥不再随状态回传）")
ck('"account": s.account()' not in _stu,
   "★ 没有残留的整份 account 直出（含 /api/account 写接口）")

# ⑨-e 删除不再依赖「守卫被摘掉」：清理点必须扛得住 SystemExit
_hm = _prod_src("h3_common.py")
ck("def safe_unlink" in _hm and "def safe_rmtree" in _hm,
   "★ h3_common 提供 safe_unlink / safe_rmtree（吞 (Exception, SystemExit)）")
ck("safe_rmtree" in _prod_src("bootstrap.py"),
   "★ bootstrap 的临时目录清理走 safe_rmtree")
_spawn_body = _hm.split("def spawn_env")[1].split("\ndef ")[0]
ck("def spawn_env" in _hm and ".pop(" not in _spawn_body,
   "★ spawn_env() 里不再摘宿主变量，只钉 UTF-8")

# -------------------------------------------------------------------- 收尾
import shutil                                                           # noqa: E402
shutil.rmtree(SANDBOX, ignore_errors=True)
print(f"\nRESULT: {'OK' if FAIL == 0 else 'FAILED'} — {PASS} 项通过 / {FAIL} 项失败")
sys.exit(0 if FAIL == 0 else 1)
