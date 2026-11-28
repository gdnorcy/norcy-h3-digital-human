# -*- coding: utf-8 -*-
"""成品语音模式（`voiceMode=direct`）回归 —— 2026-09-23 用户新需求：

    「我想新增按用户上传语音进行朗读，就是不用走 TTS，直接开始切割用户上传的语音。
      所以用户提交给你素材的时候，你要询问一下，语音的作用。」

这条路的本质：**音轨不是克隆出来的，是客户自己念好的那一条**。
所以本套件盯的不是"新功能能跑"，而是三条**边界**：
  · clone（老路）**一个字节都没变** —— 升级不能让既有客户的行为漂移；
  · direct 模式下**绝不能**去提交语音克隆（那会白花钱、还会把客户的音色换成克隆音）；
  · 切割之后的所有环节（文字改动 → 提示词作废 → 闸门）逻辑与 clone **完全共用**。

零成本：不提交任务、不联网、不起服务、**不下载识别模型**（全程 `H3_ASR_OFF=1`）。
"""
import contextlib
import io
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from types import SimpleNamespace

TESTS = pathlib.Path(__file__).resolve().parent
SKILL = TESTS.parent
TOOLS = SKILL / "tools"
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TOOLS))

import _env                                                              # noqa: E402
_env.rerun_if_shimmed()

SANDBOX = pathlib.Path(tempfile.mkdtemp(prefix="voicedirect_"))
_env.pin_clients_dir(SANDBOX)
# 🔴 测试绝不允许去装/加载语音识别环境（funasr + torch ≈ 3.5 GB）：
#    给了文案时走"按比例切割"这条老算法，与本套件要验的东西无关。
os.environ["H3_ASR_OFF"] = "1"

import h3_common as HC                                                   # noqa: E402
import h3_studio as HS                                                   # noqa: E402
import new_episode as NE                                                 # noqa: E402
import board_ui as BU                                                    # noqa: E402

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


CLIENT = "_tDIRECT测试"
WAV = SANDBOX / "客户念好的语音.wav"


def make_wav(path, talk=6.0, gap=1.0, times=4, sr=16000):
    """造一段「说话 + 停顿」交替的音频（有停顿才好验切割）。"""
    def tone(dur):
        n = int(sr * dur)
        return b"".join(struct.pack("<h", int(0.28 * 32767 * math.sin(2 * math.pi * 220 * i / sr)))
                        for i in range(n))
    parts = []
    for _ in range(times):
        parts.append(tone(talk))
        parts.append(b"\x00" * (int(sr * gap) * 2))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(parts))
    return path


def build(vmode, text, tag, wav=None):
    """建一期（stdout 收走，别把套件输出搅乱）。返回 (rc, episode_dict)。"""
    args = SimpleNamespace(
        force=True, text=text, text_file="", host_img="",
        voice_mode=vmode, voice=str(wav or WAV), emo="",
        aspect="auto", max_seg=15.0, instance="plus",
        host_desc="测试主播", host_desc_en="a man in his thirties",
        posture="", emo_alpha=0, allow_template_prompt=False)
    epname = f"第01期-{tag}"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = NE.new_episode(CLIENT, epname, args)
    p = HC.episode_dir(CLIENT, epname) / "episode.json"
    ep = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return rc, ep


TEXT = ("这是第一句口播文案。第二句也在这里。"
        "第三句继续说点什么。第四句收尾。")

make_wav(WAV)

# ================================================================== ① 建期
print("--- ① 建期：direct 模式落盘字段 + 直接出切割方案 ---")
rc, EP_D = build("direct", TEXT, "成品语音")
ck(rc == 0 and EP_D, "建期成功", f"rc={rc}")
ck(EP_D.get("voiceMode") == "direct", "voiceMode 落盘为 direct",
   str(EP_D.get("voiceMode")))
sp = EP_D.get("speech") or {}
ck(isinstance(sp, dict) and sp.get("file") == "assets/客户念好的语音.wav",
   "上传的语音收进**期目录** assets/（相对路径记对）", str(sp.get("file")))
ck(sp.get("textSource") == "user", "文字来源记为 user（客户自己给了文案）",
   str(sp.get("textSource")))
t0 = EP_D.get("tts") or {}
ck(t0.get("kind") == "user_voice", "tts 标成 user_voice（不是克隆任务）", str(t0))
ck(t0.get("status") == "done", "语音已就绪（status=done）", str(t0.get("status")))
ck(str(t0.get("file") or "").endswith(".wav") and t0.get("duration"),
   "tts.file 指向那段上传的语音 + 记了真实时长", str(t0.get("file")))
segs = ((EP_D.get("cuts") or {}).get("plan") or {}).get("segments") or []
ck(len(segs) >= 2, f"建期就出了切割方案（{len(segs)} 段）")
ck(EP_D.get("stage") == "cuts", "阶段直接进 cuts（跳过语音克隆）", str(EP_D.get("stage")))
ck(all(s.get("line") for s in segs), "每段都带口播文字（提交时 <d> 要用）")
ck(not (EP_D.get("voice") or {}).get("timbre"),
   "★ 没有把客户的成品语音当音色样本（voice.timbre 应为空）",
   str((EP_D.get("voice") or {}).get("timbre")))

# ================================================================== ② clone 零回归
print("--- ② clone 模式（老路）零回归 ---")
rc2, EP_C = build("clone", TEXT, "克隆")
ck(rc2 == 0, "clone 建期成功", f"rc={rc2}")
ck(EP_C.get("voiceMode") == "clone", "voiceMode 落盘为 clone", str(EP_C.get("voiceMode")))
ck(EP_C.get("speech") is None, "clone 期没有 speech 段（不引入无用字段）",
   str(EP_C.get("speech")))
ck(EP_C.get("stage") == "tts", "clone 期仍从 tts 阶段起步（等克隆）",
   str(EP_C.get("stage")))
ck((EP_C.get("tts") or {}).get("status") is None, "clone 期 tts 还没提交（status=None）")
ck(((EP_C.get("cuts") or {}).get("plan") or {}) == {}, "clone 期不会预先算切割方案")
ck(str((EP_C.get("voice") or {}).get("timbre") or "").endswith(".wav"),
   "clone 期音色样本照旧收进客户 assets/",
   str((EP_C.get("voice") or {}).get("timbre")))

# ================================================================== ③ 向后兼容
print("--- ③ 老数据（没有 voiceMode 字段）按 clone 解释 ---")
ck(HC.voice_mode({}) == "clone", "缺字段 → clone")
ck(HC.voice_mode({"voiceMode": None}) == "clone", "字段为 None → clone")
ck(HC.voice_mode({"voiceMode": "DIRECT"}) == "direct", "大小写不敏感")
ck(HC.voice_mode({"voiceMode": "瞎写的"}) == "clone", "认不出的值 → clone（不炸）")
ck(HC.is_direct_voice({"voiceMode": "direct"}) and not HC.is_direct_voice({}),
   "is_direct_voice 跟着 voice_mode 走")
_skill_md = (SKILL / "SKILL.md").read_text(encoding="utf-8")
ck("voiceMode" in _skill_md, "SKILL.md 里写明了这个字段（升级客户看得懂）")

# ================================================================== ④ 绝不提交克隆
print("--- ④ direct 模式不许走语音克隆（白花钱 + 换掉客户原声）---")
# ⚠️ 这里的 api_key 故意写成**不像真 key 的形状**（不是 32 位十六进制）：
#    `tools/package.py` 的出包扫描会把「32 位十六进制串」一律当泄漏的真 Key 而拒发，
#    而 `test_empty_state.py` 会真打一次包验证这条防线 —— 写假 key 也别踩它
#    （2026-09-23 实测踩过：本文件原来写 deadbeef×8，直接把出包体检搞红）。
st = HS.Studio(CLIENT, "test-key-not-a-real-one", current="第01期-成品语音")
ok = st.submit_tts("第01期-成品语音")
ck(ok is False, "submit_tts() 直接拒绝（返回 False，不产生任何提交）")
t_now = (st.episode("第01期-成品语音").get("tts") or {})
ck(t_now.get("status") == "done",
   "★ 已经就绪的状态**不被误点涂改成失败**", str(t_now.get("status")))
# 未就绪时误点 → 必须留下人话原因（不能静默什么都没发生）
sent = HS.Studio(CLIENT, "test-key-not-a-real-one", current="第01期-克隆")
e_c = sent.episode("第01期-克隆")
e_c["voiceMode"] = "direct"
HC.save_json(sent.ep_dir("第01期-克隆") / "episode.json", e_c)
sent.submit_tts("第01期-克隆")
err = str((sent.episode("第01期-克隆").get("tts") or {}).get("error") or "")
ck("成品语音模式" in err and "开始切割" in err,
   "未就绪时误点 → 报「不需要克隆，请点开始切割」", err[:90])

# ================================================================== ⑤ ✎ 改文字
print("--- ⑤ 「✎ 改文字」：只改文字、重算音节、作废旧提示词 ---")
ep_path = HC.episode_dir(CLIENT, "第01期-成品语音") / "episode.json"
base = json.loads(ep_path.read_text(encoding="utf-8"))
first_id = ((base.get("cuts") or {}).get("plan") or {}).get("segments")[0]["id"]
# 先塞一份"agent 已写好"的提示词进去，验证改文字会把它作废
for s in base["cuts"]["plan"]["segments"]:
    s["promptEn"] = "integrated_multimodal_description: ..."
HC.save_json(ep_path, base)
r = st.set_seg_line("第01期-成品语音", first_id, "改过的第一段文字，多几个字。")
ck(r.get("syllables") == HC.syllables("改过的第一段文字，多几个字。"),
   "音节按新文字重算", str(r.get("syllables")))
ck(r.get("promptCleared") is True, "★ 原手写提示词被清掉（<d> 必须与 line 逐字一致）")
after = json.loads(ep_path.read_text(encoding="utf-8"))
seg1 = after["cuts"]["plan"]["segments"][0]
ck(seg1["line"] == "改过的第一段文字，多几个字。", "文字落盘", seg1["line"])
ck(not seg1.get("promptEn"), "promptEn 确实没了（不会拿旧提示词静默提交）")
ck(after.get("script") == "".join(s.get("line") or "" for s in after["cuts"]["plan"]["segments"]),
   "全文 script 跟着段文字对齐（两份文字不打架）")
ck(seg1["durationSec"] == base["cuts"]["plan"]["segments"][0]["durationSec"],
   "★ 时长/切点**一点没动**（切点是按音频真实停顿定的）")
# 确认切割之后不许改（改了 prompts 与 line 就错配，必须重新切割）
st.set_stage("第01期-成品语音", "first")
try:
    st.set_seg_line("第01期-成品语音", first_id, "确认之后还想改")
    ck(False, "确认切割之后必须拒绝改文字")
except RuntimeError as ex:
    ck("重新切割" in str(ex), "确认切割之后拒绝改文字，并指向「重新切割」", str(ex)[:70])
try:
    st.set_seg_line("第01期-成品语音", first_id, "   ")
    ck(False, "空文字必须拒绝")
except RuntimeError:
    ck(True, "空文字被拒（不让客户把一段清空）")
st.set_stage("第01期-成品语音", "cuts")

# ================================================================== ⑥ 源码守卫
print("--- ⑥ 源码守卫：线程化调度 + 接口齐备 ---")
src_studio = (TOOLS / "h3_studio.py").read_text(encoding="utf-8")
ck('"/api/setline"' in src_studio, "看板改文字接口 /api/setline 存在")
ck("def prepare_direct" in src_studio and "def start_prepare_direct" in src_studio,
   "prepare_direct / start_prepare_direct 两个入口都在")
tick_src = src_studio[src_studio.index("    def tick(self):"):]
tick_src = tick_src[:tick_src.index("    def loop(self):")]
ck("self.prepare_direct(" not in tick_src,
   "★ tick() 里不许同步调 prepare_direct（反听/装环境要几分钟，会把整条产线冻住）")
ck("start_prepare_direct" in tick_src, "tick() 走的是线程化的 start_prepare_direct")
ck("_prep_threads" in src_studio, "线程表 _prep_threads 存在（防重复起线程）")
src_dv = (TOOLS / "direct_voice.py").read_text(encoding="utf-8")
ck("ASR_OFF_VAR" in src_dv and "asr_off()" in src_dv,
   "识别链路带总开关（测试与「客户不想装」都靠它）")
ck("ASR_ENV_VAR" in src_dv, "允许用 H3_ASR_PYTHON 指定识别解释器")
ck("asr_transcribe.py" in src_dv, "转录脚本 asr_transcribe.py 被真正调用")
src_asr = (TOOLS / "asr_transcribe.py").read_text(encoding="utf-8")
ck('"--text"' in src_asr and "raw_text" in src_asr,
   "转录会写出**带标点**全文（切割切句就靠标点，去标点的字符流没法切句）")
ck("CT-Punc" in src_asr or "ct-punc" in src_asr, "转录带标点恢复模型")

# ================================================================== ⑦ 看板
print("--- ⑦ 看板：direct 模式文案 + ✎ 入口（node 真跑 renderPhase）---")
m = re.search(r"<script>(.*?)</script>", BU.render({"state": {}, "account": {},
                                                    "config": {}, "history": []}), re.S)
node = None
# 🔴 2026-09-27：候选表不再写死本机路径（打包体检按"私有路径"拦下）——
#    改成 PATH + glob 扫描 ~/.workbuddy 下的托管 node，换机器一样能找到。
_cands = [shutil.which("node")]
_vers = pathlib.Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
if _vers.is_dir():
    _cands += [str(p) for p in sorted(_vers.glob("*/node.exe"), reverse=True)]
_cands += [str(pathlib.Path.home() / "AppData" / "Local" / "Programs" / "nodejs" / "node.exe"),
           "/usr/local/bin/node", "/usr/bin/node"]
for c in _cands:
    if c and pathlib.Path(c).exists():
        node = c
        break
if not node:
    print("  SKIP 找不到 node，跳过看板渲染断言")
else:
    js = m.group(1) if m else ""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="vd_ui_"))
    (tmp / "page.js").write_text(js, encoding="utf-8")
    (tmp / "driver.js").write_text(r"""
const fs = require('fs'), vm = require('vm');
let js = fs.readFileSync(process.argv[2], 'utf8');
const cut = js.indexOf('/* ---------------- \u542f\u52a8');
if (cut > 0) js = js.slice(0, cut);
js += '\nglobalThis.__renderPhase = renderPhase;\nglobalThis.__S = S;\n';
const els = {};
function el(id){
  if(!els[id]) els[id] = { id, classList:{add(){},remove(){},toggle(){}}, style:{}, dataset:{},
    innerHTML:'', textContent:'', value:'', addEventListener(){}, removeEventListener(){},
    focus(){}, select(){}, setAttribute(){}, appendChild(){}, remove(){}, onerror:null,
    closest(){ return null; }, getAttribute(){ return null; }, querySelectorAll(){ return []; } };
  return els[id];
}
const doc = { getElementById: (id)=>el(id), querySelectorAll: ()=>[],
  createElement: (t)=>el('__n_'+t), addEventListener(){}, removeEventListener(){},
  body:{ appendChild(){} } };
const ctx = { document: doc, window:{ addEventListener(){} }, navigator:{},
  fetch: async ()=>({ json: async ()=>({ok:true}) }), EventSource: function(){ this.close=()=>{}; },
  location:{}, setInterval:()=>0, setTimeout:()=>0, clearTimeout(){}, clearInterval(){}, console };
vm.createContext(ctx);
vm.runInContext(js, ctx);
const S = ctx.__S, rp = ctx.__renderPhase, out = {};
// direct 模式 · 正在读取
S.voiceMode = 'direct';
S.speech = { file:'assets/客户念好的语音.wav', duration:28.0, textSource:'asr' };
rp('tts', { status:'preparing', note:'正在读取你上传的语音…' }, null, []);
out.preparing = (els.phase && els.phase.innerHTML) || '';
// direct 模式 · 失败 → 要有「重新读取语音」
rp('tts', { status:'failed', error:'识别环境没装成' }, null, []);
out.failed = (els.phase && els.phase.innerHTML) || '';
// clone 模式必须还是老文案（不能被新分支带跑）
S.voiceMode = 'clone';
rp('tts', { status:'submitted', expected:30 }, null, []);
out.clone = (els.phase && els.phase.innerHTML) || '';
// 切割阶段：✎ 入口 + 听写提示
S.voiceMode = 'direct';
const CUT = { total:28.0, segments:[{id:'s1',start:0,end:13.5,durationSec:13.5,
  syllables:40,line:'第一段文字'}] };
rp('cuts', {}, CUT, []);
out.cuts = (els.phase && els.phase.innerHTML) || '';
out.hasEditLine = typeof ctx.editLine === 'function';
fs.writeFileSync(process.argv[3], JSON.stringify(out), 'utf8');
""", encoding="utf-8")
    r = subprocess.run([node, str(tmp / "driver.js"), str(tmp / "page.js"),
                        str(tmp / "out.json")], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    okj = (tmp / "out.json").exists()
    if not okj:
        print("  FAIL node 没跑出来：", (r.stderr or "")[:400])
        FAIL += 1
    else:
        o = json.loads((tmp / "out.json").read_text(encoding="utf-8"))
        ck("准备语音" in o.get("preparing", ""), "阶段条第一步显示「准备语音」")
        ck("你上传的这段语音" in o.get("preparing", ""), "阶段①写清「用的是你上传的语音」")
        ck("不走语音克隆" in o.get("preparing", ""), "并明确「不走语音克隆」")
        ck("本地听写" in o.get("preparing", ""), "标出文字是本地听写来的（待核对）")
        ck("↻ 重新读取语音" in o.get("failed", ""), "失败时给「↻ 重新读取语音」按钮")
        ck("重新生成语音" not in o.get("failed", ""),
           "失败态**不再**误导成「重新生成语音」")
        ck("用你给的音色" in o.get("clone", ""), "★ clone 模式的阶段①文案原样保留")
        ck("你上传" not in o.get("clone", ""), "clone 模式不会串上 direct 的文案")
        ck("✎" in o.get("cuts", "") and 'onclick="editLine(' in o.get("cuts", ""),
           "切割方案每段都有 ✎ 改文字入口")
        ck("机器听写" in o.get("cuts", ""), "并提示文字是听写来的、要逐段核对")
        ck(o.get("hasEditLine") is True, "editLine() 函数真的存在")
    shutil.rmtree(tmp, ignore_errors=True)
    ck("▶ 开始切割" in js, "看板上确实有「▶ 开始切割」（direct 模式的主按钮）")
    ck("/api/setline" in js, "看板改文字打的是 /api/setline")
    ck("▶ 生成语音" in js, "clone 模式的主按钮仍在（两条路都在）")

# ------------------------------------------------------------------ 收尾
shutil.rmtree(SANDBOX, ignore_errors=True)
print(f"\nRESULT: {'OK' if FAIL == 0 else 'FAILED'} — {PASS} 项通过 / {FAIL} 项失败")
sys.exit(0 if FAIL == 0 else 1)
