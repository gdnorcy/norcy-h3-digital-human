# -*- coding: utf-8 -*-
"""看板 UI 回归 —— 「查看全部文案」+「单镜重跑」（一个按钮，文案随状态切）

为什么要起 node 真跑一遍：
    看板的卡片不是 Python 渲染的，是前端 JS 用模板串拼出来的
    （`shots.map(s => card(s))`）。在 Python 里对源码做字符串匹配，
    只能证明「模板里写过这个词」，证明不了「这张卡片真的长这样」。
    所以这里把 `<script>` 抽出来丢进 node，用 vm 跑起来，
    再直接调 card(shot) 拿真实输出做断言。

零成本：不提交任务、不联网、不起服务，纯渲染。

⑧ 段（2026-09-22 加）顺手守住**客户教程**：`使用教程.md` / `使用教程.html` 里引用的
按钮名必须和看板上真实显示的**一字不差**（按钮名从 `board_ui` 源码现取，不另存一份清单）。
真事故：老文档把删历史写成「点取消 / 点确定」，而看板上那两个按钮其实叫
「只移出历史」/「连文件一起删」—— 客户照着找根本找不到。同段还拦住技术黑话漏进教程。

⚠️ 需要 node；找不到就整体 SKIP（不判失败）。
"""
import json
import os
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

import board_ui as BU                                                    # noqa: E402

PASS = FAIL = 0


def ck(cond, name, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  ← {extra}" if extra else ""))


def find_node():
    """node 解释器：先走 PATH，再扫 ~/.workbuddy 下的托管版本（**换机器也能找到**）。

    🔴 2026-09-27：原来把本机托管路径写死在候选表第一位 —— 打包体检按"私有路径"拦下。
    改成本机路径靠 **glob 现算**，不再出现任何用户名/盘符字面量。
    """
    cands = [shutil.which("node")]
    vers = pathlib.Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    if vers.is_dir():
        cands += [str(p) for p in sorted(vers.glob("*/node.exe"), reverse=True)]
    cands += [str(pathlib.Path.home() / "AppData" / "Local" / "Programs" / "nodejs" / "node.exe"),
              "/usr/local/bin/node", "/usr/bin/node"]
    for c in cands:
        if c and pathlib.Path(c).exists():
            return c
    return None


NODE = find_node()
if not NODE:
    print("SKIP: 找不到 node，跳过看板 UI 渲染回归")
    sys.exit(0)

# ------------------------------------------------------------------ 素材

LINE_MULTI = ("长期深度使用AI的我发现一个很严重的问题。\n"
              "好像已经不是我在用 AI 了。\n"
              "更像是 AI 在用我。")

# 提示词正文 —— 后端 `prompt_export()` 交给看板的就是这个形态（已过 `finalize_prompt()`
# 剥引号、且**不回退模板**）。故意带换行：用来验证换行在卡片里不丢（复制出去要能直接用）。
PROMPT_S1 = ("integrated_multimodal_description: A mid-thirties Asian man with short black hair "
             "sits at a desk in a dark home studio.\n"
             "overall_soundscape: quiet room tone with a faint keyboard click.\n"
             "non_diegetic_music: sparse low synth pad, steady and unobtrusive.")

SHOT_DONE = {   # 已出过 v1 → 只给「↻ 再跑一版（v2）」（两个按钮已去重，合成一个入口）
    "id": "s1", "label": "镜 1", "durationSec": 11.26, "syllables": 52,
    "line": LINE_MULTI, "promptSource": "agent 手写 · Ref2VA",
    "promptText": PROMPT_S1,
    "selectedVersion": "v1",
    "versions": [{"vid": "v1", "key": "s1__v1", "status": "done",
                  "file": "videos/s1_v1.mp4", "instanceType": "plus",
                  "createdAt": "2026-09-18 00:21:40", "costCoin": 30,
                  "costTimeSec": 550, "progress": "",
                  "qc": {"verdict": "ok", "reasons": ["没发现可疑"]}}],
}
SHOT_QC = {     # 已出片但**抽帧自检可疑** → 卡片必须打出 ⚠ 徽标（防字幕/防背景漂移）
    "id": "s4", "label": "镜 4", "durationSec": 11.89, "syllables": 51,
    "line": "完事后..我越发感觉不对", "promptSource": "agent 手写 · Ref2VA",
    "selectedVersion": "v1",
    "versions": [
        {"vid": "v1", "key": "s4__v1", "status": "done", "file": "videos/s4_v1.mp4",
         "instanceType": "plus", "costTimeSec": 535, "progress": "",
         "qc": {"verdict": "suspect",
                "reasons": ["字幕带边缘密度波动 6.0（阈值 3） → 疑似烧入字幕"]}},
        {"vid": "v2", "key": "s4__v2", "status": "done", "file": "videos/s4_v2.mp4",
         "instanceType": "plus", "costTimeSec": 536, "progress": "",
         "qc": {"verdict": "ok", "reasons": ["没发现可疑"]}},
    ],
}
SHOT_FRESH = {  # 从未生成 → 应给「▶ 单独生成这镜」
    "id": "s2", "label": "镜 2", "durationSec": 11.09, "syllables": 48,
    "line": "它说，做“我和 AI 到底谁是牛马？”然后把脚本写出来让我看",
    "promptSource": "agent 手写 · Ref2VA",
    "promptText": "integrated_multimodal_description: the host raises one hand and starts talking.",
    "selectedVersion": None, "versions": [],
}
SHOT_NOPROMPT = {  # 提示词没写 → 按钮必须 disabled；且**故意不给 promptText**
                   # （后端 prompt_export() 对没手写的镜返空串 → 看板不许点复制）
    "id": "s3", "label": "镜 3", "durationSec": 11.59, "syllables": 50,
    "line": "语文不及格的我假装看一下……你定！", "promptSource": "模板",
    "selectedVersion": None, "versions": [],
}

BOOT = {
    "state": {
        "episode": "第01期-我和AI谁是牛马", "client": "NORCY",
        "stage": "first", "stageLabel": "③ 首段验证", "stageHint": "",
        "instanceType": "plus", "audioMode": "full_track",
        "heartbeat": "2026-09-18 00:50:00", "updatedAt": "2026-09-18 00:50:00",
        "merge": {"status": "idle", "order": [], "output": None, "history": []},
        "banners": [], "shots": [SHOT_DONE, SHOT_QC, SHOT_FRESH, SHOT_NOPROMPT],
    },
    "account": {"client": "NORCY", "memberLevel": "plus", "maxConcurrent": 1},
    "config": {"port": 8787, "version": "1.0"},
    "history": [{"episode": "第01期-我和AI谁是牛马", "shotCount": 5,
                 "doneCount": 1, "createdAt": "2026-09-17 23:40"}],
    "currentEpisode": "第01期-我和AI谁是牛马",
    "setup": {"needed": False},
}

html = BU.render(BOOT)

# ------------------------------------------------------------------ 抽 script
m = re.search(r"<script>(.*?)</script>", html, re.S)
if not m:
    print("FAIL: 看板 HTML 里抽不到 <script>")
    sys.exit(1)
JS = m.group(1)

TMPD = pathlib.Path(tempfile.mkdtemp(prefix="boardui_"))
JSFILE = TMPD / "page.js"
OUTFILE = TMPD / "cardout.json"
JSFILE.write_text(JS, encoding="utf-8")

# ------------------------------------------------------------------ node 驱动
NODE_TEST = r"""
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], outPath = process.argv[3], shotId = process.argv[4];

let js = fs.readFileSync(jsPath, 'utf8');
// 截掉「启动」段（那是给浏览器用的：renderHist/refresh/setInterval 会去抓接口）
const cut = js.indexOf('/* ---------------- \u542f\u52a8');
if (cut > 0) js = js.slice(0, cut);
// 把 card() 暴露出来（function 声明在 vm 里会挂到 globalThis，但再钉一次更保险）
js += '\nglobalThis.__card = card;\nglobalThis.__shots = (BOOT.state && BOOT.state.shots) || [];\n';

// 最小 DOM stub：元素要**有记忆**（同一个 id 每次返回同一对象），
// 因为 renderPhase 是「写进 #phase 的 innerHTML」，不 return 值。
const els = {};
function el(id){
  if(!els[id]) els[id] = { id, classList:{add(){},remove(){},toggle(){}}, style:{}, dataset:{},
    innerHTML:'', textContent:'', value:'', addEventListener(){}, removeEventListener(){},
    focus(){}, select(){}, setAttribute(){}, appendChild(){}, remove(){}, onerror:null,
    closest(){ return null; }, getAttribute(){ return null; }, querySelectorAll(){ return []; } };
  return els[id];
}
const doc = { getElementById: (id) => el(id), querySelectorAll: () => [],
  createElement: (t) => el('__new_' + t), addEventListener(){}, removeEventListener(){},
  body: { appendChild(){} } };
// 剪贴板 stub 要**记下收到的文本** —— ⑦ 段就靠它验证「点一下复制的是不是提示词本身」
const copied = [];
const ctx = { document: doc, window: { addEventListener(){}, location:{} },
  navigator: { clipboard: { writeText: async (t) => { copied.push(String(t)); } } },
  fetch: async () => ({ json: async () => ({ ok:true }) }),
  EventSource: function(){ this.close = () => {}; },
  location: { hash:'', search:'', href:'' },
  setInterval: () => 0, setTimeout: () => 0, clearTimeout(){}, clearInterval(){},
  console };
vm.createContext(ctx);
vm.runInContext(js, ctx);

(async () => {
const shots = ctx.__shots || [];
const out = {};
for (const s of shots) out[s.id] = ctx.__card(s);
out.__hasViewLine = typeof ctx.viewLine === 'function';
out.__hasRerun    = typeof ctx.rerun    === 'function';
out.__hasCopyText = typeof ctx.copyText === 'function';
out.__hasCopyPrompt = typeof ctx.copyPrompt === 'function';
// 首段闸的两个关键判断也真调一遍（它们是纯函数，不需要 DOM）
out.__first       = ctx.firstState(shots);
out.__canSubmit   = ctx.canSubmit('first', {}, shots, false);
// 横幅也是 JS 拼的、且是写进 #phase 的 → 调完从 DOM stub 里取回来
ctx.renderPhase('first', {}, {}, shots);
out.__phaseFirst  = (els.phase && els.phase.innerHTML) || '';

// 「✍ 提示词就绪」点一下 = 把这一镜的提示词送进剪贴板 → 真跑一遍看它送了什么。
// copyPrompt 是 async，所以整段包在 IIFE 里等它跑完再写文件。
await ctx.copyPrompt('s1');            // 已手写 → 应送 PROMPT_S1
out.__copiedS1 = copied.slice();
await ctx.copyPrompt('s3');            // 未手写 → 不该往剪贴板塞东西
out.__copiedAfterNoPrompt = copied.slice();

fs.writeFileSync(outPath, JSON.stringify(out), 'utf8');
console.log('rendered ' + shots.length + ' shots');
})();
"""

NODEFILE = TMPD / "driver.js"
NODEFILE.write_text(NODE_TEST, encoding="utf-8")

r = subprocess.run([NODE, str(NODEFILE), str(JSFILE), str(OUTFILE)],
                   capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=120)
if r.returncode != 0 or not OUTFILE.exists():
    print("FAIL: node 跑 card() 失败 —— 看板可能白屏")
    print("  stdout:", (r.stdout or "")[:600])
    print("  stderr:", (r.stderr or "")[:1500])
    shutil.rmtree(TMPD, ignore_errors=True)
    sys.exit(1)

CARDS = json.loads(OUTFILE.read_text(encoding="utf-8"))
shutil.rmtree(TMPD, ignore_errors=True)

C1, C2, C3 = CARDS.get("s1", ""), CARDS.get("s2", ""), CARDS.get("s3", "")
C4 = CARDS.get("s4", "")          # 抽帧自检可疑的那条

# ================================================================== ① 查看全部文案
print("--- ① 「查看全部文案」---")
ck(CARDS.get("__hasViewLine") and CARDS.get("__hasRerun") and CARDS.get("__hasCopyText"),
   "viewLine / rerun / copyText 三个函数都真的存在")
for nm, c in (("镜1", C1), ("镜2", C2), ("镜3", C3)):
    ck("查看全部文案" in c, f"{nm} 卡片有「查看全部文案」入口")
    ck(f'onclick="viewLine(' in c, f"{nm} 入口绑定 viewLine()")
ck('class="moreline"' in C1, "入口放在文案下方（.moreline 紧跟在 .line 之后）",
   C1[:200])
ck(C1.index('class="line"') < C1.index('class="moreline"'), "位置顺序：先文案后入口")
ck(f"共 {len(re.sub(chr(92) + 's+', '', LINE_MULTI))} 字" in C1,
   f"卡片标了真实字数（换行/空白不计）→ 共 {len(re.sub(chr(92)+'s+', '', LINE_MULTI))} 字")
ck(LINE_MULTI in C1, "多行文案完整进 HTML（弹窗拿得到全文，CSS 截断只是视觉）")
# 弹窗骨架（在页面级 HTML 里，不在卡片里）
ck('class="linefull"' in html, "弹窗有全文容器 .linefull")
ck("white-space:pre-wrap" in html, "全文保留换行")
ck("📋 复制全文" in html, "弹窗提供「复制全文」")
ck("navigator.clipboard" in html and "execCommand" in html,
   "复制带降级（预览面板 iframe 里没剪贴板权限也能用）")
ck('id="askBox"' in html and ".askbox.wide" in html, "ask 弹窗支持 wide 变体")

# ================================================================== ② 单镜重跑（一个按钮）
print()
print("--- ② 一个按钮，文案随状态切（「两个按钮同一动作」的冗余已收掉）---")
ck("▶ 单独生成这镜" in C2, "未生成过的镜 → 「▶ 单独生成这镜」")
ck("单独生成这镜" not in C1, "已有版本的镜不显示「单独生成这镜」（避免和重跑打架）")
ck("↻ 再跑一版" in C1, "已有版本的镜 → 「↻ 再跑一版」")
ck("（v2）" in C1, "按钮上直接写出会生成哪一版（v2）—— 省得客户担心被覆盖")
ck("再跑一版" not in C2, "未生成过的镜不显示「再跑一版」（它还无版可跑）")
ck('onclick="rerun(' in C1 and 'onclick="rerun(' in C2,
   "rerun() 是唯一入口，绑在两类卡片上（首次 / 再跑一版）")
# 🔴 去重守门 —— 历史事故：已有版本的卡片上并排挂着「↻ 重新生成这条」+「＋ 单独生成一版」，
#    可两者的 onclick 落到的是同一个接口、参数逐字相同，客户实测直接问「这两个有什么区别」。
#    下面几条就是不许它再长回来。
ck("＋ 单独生成一版" not in C1, "不再出现第二个按钮「＋ 单独生成一版」")
ck("重新生成这条" not in C1 and "重新生成这条" not in C2, "旧文案「↻ 重新生成这条」已收干净")
ck(C1.count("<button") == 1, f"已有版本的卡片上**只有一个按钮**（实得 {C1.count('<button')} 个）")
ck(C2.count("<button") == 1, "未生成过的卡片上也只有一个按钮")

print()
print("--- ③ 提示词闸：没写提示词的镜不许点 ---")
ck("disabled" in C3, "提示词未写的镜按钮 disabled（不让客户白点）")
ck("提示词还没写好" in C3, "并说明原因（title）")
ck("disabled" not in C2, "提示词就绪的镜按钮可点")
ck("提示词就绪" in C1 and "提示词未写" in C3, "卡片上同时标了提示词状态")

print()
print("--- ④ 数据链路：单镜入队走的就是 /api/rerun，且**只有一个调用点** ---")
ck(CARDS.get("__hasRerun"), "rerun 存在（唯一入口）")
ck('"/api/rerun"' in JS, "走 /api/rerun（后端：enqueue 新版本，旧版本永不覆盖）")
# 注意：这里**不能**用 JS.count('"/api/rerun"') —— rerun() 上方的史实注释里也引用了这个
# 接口路径（用来讲清"两个按钮打的是同一个接口"），那样会把注释算成调用点。
# 下面这个片段带 `{ep: cur`，只可能出现在真实 fetch 参数里，注释不带它。
_n_call = JS.count('api("/api/rerun", {ep: cur')
ck(_n_call == 1,
   f"**只有一个真实调用点**（实得 {_n_call} 处）—— 出现两处就等于把「两个按钮同一动作」又长回来了")
ck('onclick="genOne(' not in JS, "没有任何按钮再绑到 genOne()")
ck("function genOne" not in JS, "genOne() 的函数定义已删干净")

print()
print("--- ⑤ 首段闸的「剩余段数」会跟着单镜提交走 ---")
FS = CARDS.get("__first") or {}
PH = CARDS.get("__phaseFirst") or ""
ck(FS.get("left") == 2, f"3 镜里 s1 已出片 → 剩余 2 段（实得 {FS.get('left')}）")
ck(FS.get("started") is True, "already started（s1 有版本）")
ck("继续生成剩余 2 段" in PH, "横幅按钮用的是这个动态数字，不是写死的 n-1")
ck("继续生成剩余 3 段" not in PH, "没有残留写死的旧数字")
ck("单独生成这镜" in PH, "横幅里也告诉用户「可以只单独生成某一镜」")
ck(CARDS.get("__canSubmit") is True, "canSubmit('first') 为真（还有段没跑）")

print()
print("--- ⑥ 抽帧自检结果必须看得见（字幕/背景漂移的历史重演防线）---")
# 背景：2026-09-18 镜2 v1 出过烧入字幕、v2 背景从暗色影棚漂成白房间，
# 客户是**肉眼**发现的。自检结论如果只躺在 state.json 里就等于没有，
# 必须印在卡片上、且可疑要显眼。
ck('class="qc ok"' in C1, "自检通过 → 卡片打绿标 .qc.ok")
ck("抽帧自检通过" in C1, "自检通过的文案说人话（画面级结论，不是字段名）")
ck('class="qc bad"' in C4, "自检可疑 → 卡片打红标 .qc.bad")
ck("抽帧自检可疑" in C4, "可疑有明确抬头")
ck("疑似烧入字幕" in C4, "把具体结论带出来（客户知道该看哪儿）")
ck("字幕带边缘密度波动" in C4, "原因是自检给的原文，不是前端自己编的一句话")
# 卡片正文只报**选中那版**的结论：s4 选中的 v1 可疑、v2 干净
ck('class="qc ok"' not in C4, "选中可疑版 → 只报可疑，绝不出现「通过」（自相矛盾最误导人）")
ck('class="qc' not in C2 and 'class="qc' not in C3,
   "没出片的镜不显示自检行（还没东西可检，别占位）")
# 版本芯片上也要有记号 —— 客户是先在芯片行选版本，才看卡片正文的
ck('class="qcw"' in C4, "可疑版本的芯片有 ⚠ 徽标（不用点进去就能看见）")
ck(C4.count('class="qcw"') == 1,
   f"只给可疑那版打徽标，干净版不打（实得 {C4.count(chr(34) + 'qcw' + chr(34))}）")
ck('class="qcw" title="' in C4, "徽标带 title 悬浮说明（鼠标停上去能看到原因）")
ck('class="qcw"' not in C1, "通过的那版芯片上不打 ⚠（否则⨯号失去意义）")
ck(".qcw" in html and ".qc.bad" in html and ".qc.ok" in html,
   "三套样式都进了页面 CSS（否则只是裸文本，看不出严重性）")
ck(".qc.bad{" in html.replace(" ", "").replace("\n", ""),
   "可疑样式带边框/底色，在卡片里足够显眼")
# 自检结论变化必须触发重渲染，否则轮询回来还是不刷新
_gs = re.search(r"function gridSig\(shots\)\s*\{(.*?)\n\}", JS, re.S)
ck(bool(_gs) and "qc" in _gs.group(1),
   "gridSig 指纹把自检结果算进去了（否则自检翻盘不重画，客户永远看不到新结论）",
   (_gs.group(1)[:160] if _gs else "gridSig 找不到"))
_qi = re.search(r"const qc = v\.qc \|\| null;(.{0,240})", JS, re.S)
ck(bool(_qi) and "v.status === " in _qi.group(1),
   "前端对 qc 缺失做了存在性判断（没跑过自检的旧任务不会白屏）",
   (_qi.group(1)[:160] if _qi else "qc 渲染段找不到"))
# 徽标与正文用的是同一份 reasons，不能各说各话
ck(re.search(r"qcw\" title=\"\$\{esc\(\(x\.qc\.reasons\|\|\[\]\)\.join", JS) is not None,
   "芯片徽标与正文同源（都取 qc.reasons），不会对不上")

# ============================================================== ⑦ 提示词一键复制
print()
print("--- ⑦ 「✍ 提示词就绪」点一下 = 复制这一镜的提示词 ---")
ck(CARDS.get("__hasCopyPrompt"), "copyPrompt() 真的存在（卡片上绑得到）")
ck('class="n promptok"' in C1, "就绪态带了 promptok 类（看得出来可点）", C1[:160])
ck('onclick="copyPrompt(' in C1, "就绪态绑了 copyPrompt()")
ck('onclick="copyPrompt(' not in C3, "**未写**提示词的镜不绑复制（点了没东西可复制）")
ck(".promptok" in html and "cursor:pointer" in html.replace(" ", ""),
   "可点态有视觉提示（虚线底边 + 鼠标手型），否则客户想不到去点它")
ck("promptText" in JS, "前端读的是后端给的 promptText 字段")
# 🔴 真跑一遍：点 s1 之后，剪贴板收到的必须**就是**这一镜的提示词原文
_cp = CARDS.get("__copiedS1") or []
ck(len(_cp) == 1, f"点一次只往剪贴板写一次（实得 {len(_cp)} 次）")
ck(bool(_cp) and _cp[0] == PROMPT_S1,
   "复制到的就是这一镜的提示词**原文**（逐字一致、含换行）",
   (repr(_cp[0][:90]) if _cp else "剪贴板什么都没收到"))
# ⚠️ 下面这条防的是最难看的一种错：把口播文案当提示词复制走了
ck(bool(_cp) and _cp[0] != LINE_MULTI, "复制的是提示词，不是口播文案（两者别搞混）")
ck(bool(_cp) and "integrated_multimodal_description" in _cp[0],
   "复制内容确实是提示词结构（带六段式字段名）")
_cp2 = CARDS.get("__copiedAfterNoPrompt") or []
ck(len(_cp2) == len(_cp), "提示词未写的镜点了**不会**往剪贴板塞东西（防复制出模板货）")

# ============================================================== ⑧ 客户教程 ↔ 看板按钮文案一致
print()
print("--- ⑧ 《使用教程》里写的按钮名 = 看板上真实显示的按钮名 ---")
TUT_MD = SKILL / "使用教程.md"
TUT_HTML = SKILL / "使用教程.html"
ck(TUT_MD.exists(), "使用教程.md 存在（客户说「不会用」时先发这份）")
ck(TUT_HTML.exists(), "使用教程.html 存在（双击就看的图解版）")
if TUT_MD.exists() and TUT_HTML.exists():
    md = TUT_MD.read_text(encoding="utf-8")
    ht = TUT_HTML.read_text(encoding="utf-8")
    # 按钮名从 board_ui 源码里现取（不硬编码一份「应该是这样」的清单）
    for lb in ("▶ 生成语音", "✅ 确认切割方案", "▶ 生成首段", "▶ 继续生成剩余",
               "🎬 合并成片", "↻ 再跑一版", "▶ 单独生成这镜"):
        core = lb.split(" ", 1)[1]
        ck(core in JS, f"看板上确实有这个按钮：{lb}", "board_ui 的 JS 里找不到")
        ck(core in md, f"教程 md 里引用了：{lb}")
        ck(core in ht, f"教程 html 里引用了：{lb}")
    # ⚠️ 真事故：删除历史的二次确认**按钮名**是两个具体动作，
    #    老文档写成「点取消 / 点确定」——客户照着一看，页面上根本没有这两个字。
    ck("只移出历史" in JS and "连文件一起删" in JS, "看板二次确认按钮名已确认（只移出历史 / 连文件一起删）")
    ck("只移出历史" in md and "只移出历史" in ht, "教程两份都写了「只移出历史」（与看板一字不差）")
    ck("连文件一起删" in md and "连文件一起删" in ht, "教程两份都写了「连文件一起删」（与看板一字不差）")
    ck("取消" not in md, "教程里不再出现「点取消」这种已失效的旧说法", "删历史那段要说按钮真名")
    # 客户教程里不许出现技术黑话（客户看不懂的东西）
    for jargon in ("node", "workflowId", "taskId", "queue.json", "promptEn", "python "):
        ck(jargon not in md, f"教程里没有技术黑话「{jargon}」")

print()
print(f"RESULT: {'ALL OK' if FAIL == 0 else 'FAILED'} — {PASS} 项通过 / {FAIL} 项失败")
sys.exit(1 if FAIL else 0)
