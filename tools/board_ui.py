#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
board_ui.py — 视频合成看板（单页 HTML，内联 CSS/JS，零外部依赖）

设计目标：**适合小白**
  · 一屏看懂：哪条好了、哪条在跑、哪条炸了
  · 勾选顺序 = 合并顺序（卡片左上角数字徽章实时联动，底部可 ↑↓ 微调）
  · 每条独立可重跑，旧版本永不覆盖（版本徽章 v1/v2/v3 随时点回去看）
  · 后台心跳可见（进程死了立刻能看出来）

由 h3_studio.py 调用：render() → 返回完整 HTML 字符串。
页面每 5 秒拉一次 /api/state 自刷新；所有按钮走 POST 真操作。
"""

import json

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>数字人成片台</title>
<style>
:root{
  --bg:#0e1014; --panel:#171a20; --panel2:#1e222a; --panel3:#232833;
  --line:#2a2f3a; --txt:#e8ebf0; --dim:#8b93a3; --dim2:#5f6776;
  --accent:#ff8a3d; --accent2:#ffb37a;
  --ok:#35c98a; --warn:#f5b544; --err:#ff5c5c; --info:#5aa9ff;
  --r:14px;
}
*{box-sizing:border-box;margin:0;padding:0}
body{
  background:var(--bg); color:var(--txt); min-height:100vh;
  font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased; padding-bottom:104px;
}
a{color:var(--info);text-decoration:none}

/* ---------- header ---------- */
header{
  position:sticky;top:0;z-index:30;background:rgba(14,16,20,.9);
  backdrop-filter:blur(12px);border-bottom:1px solid var(--line);
}
.hwrap{max-width:1560px;margin:0 auto;padding:14px 24px 12px}
.hrow{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:10px;font-size:17px;font-weight:650;letter-spacing:.2px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 4px rgba(53,201,138,.14)}
.dot.dead{background:var(--err);box-shadow:0 0 0 4px rgba(255,92,92,.14)}
.dot.busy{background:var(--warn);box-shadow:0 0 0 4px rgba(245,181,68,.14)}
.sub{color:var(--dim);font-size:12.5px;font-weight:400}
.spacer{flex:1}
.pill{
  display:inline-flex;align-items:center;gap:6px;padding:5px 11px;border-radius:999px;
  background:var(--panel2);border:1px solid var(--line);font-size:12.5px;color:var(--dim);
  white-space:nowrap;
}
.pill b{color:var(--txt);font-weight:600}
.pill.ok{border-color:rgba(53,201,138,.4);color:var(--ok)}
.pill.warn{border-color:rgba(245,181,68,.4);color:var(--warn)}
.pill.err{border-color:rgba(255,92,92,.4);color:var(--err)}
.pill.click{cursor:pointer;transition:.15s}
.pill.click:hover{background:var(--panel3);border-color:var(--accent)}

/* ---------- controls ---------- */
.ctrl{display:flex;align-items:center;gap:10px;margin-top:12px;flex-wrap:wrap}
select,input,button{font:inherit;color:var(--txt)}
select{
  background:var(--panel2);border:1px solid var(--line);border-radius:10px;
  padding:8px 12px;min-width:260px;cursor:pointer;outline:none;
}
select:focus{border-color:var(--accent)}
.seg{display:inline-flex;background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:3px}
.seg button{
  background:none;border:none;padding:6px 13px;border-radius:8px;cursor:pointer;
  color:var(--dim);font-size:13px;transition:.15s;white-space:nowrap;
}
.seg button:hover{color:var(--txt)}
.seg button.on{background:var(--accent);color:#1a1206;font-weight:650}
.seg button:disabled{opacity:.4;cursor:not-allowed}
.btn{
  background:var(--accent);color:#1a1206;border:none;border-radius:10px;
  padding:9px 18px;font-weight:650;cursor:pointer;transition:.15s;white-space:nowrap;
}
.btn:hover{background:var(--accent2)}
.btn:disabled{opacity:.4;cursor:not-allowed;background:var(--dim2);color:#0e1014}
.btn.ghost{background:var(--panel2);color:var(--txt);border:1px solid var(--line);font-weight:500}
.btn.ghost:hover{background:var(--panel3);border-color:var(--accent)}
.btn.sm{padding:6px 12px;font-size:12.5px;border-radius:8px}
.btn.danger{background:transparent;color:var(--err);border:1px solid rgba(255,92,92,.35);font-weight:500}
.btn.danger:hover{background:rgba(255,92,92,.1)}

/* ---------- banner ---------- */
.banners{max-width:1560px;margin:14px auto 0;padding:0 24px;display:flex;flex-direction:column;gap:8px}
.banner{
  display:flex;align-items:flex-start;gap:10px;padding:11px 15px;border-radius:12px;
  font-size:13px;border:1px solid; line-height:1.55;
}
.banner.err{background:rgba(255,92,92,.08);border-color:rgba(255,92,92,.35);color:#ffb3b3}
.banner.warn{background:rgba(245,181,68,.08);border-color:rgba(245,181,68,.35);color:#ffdca0}
.banner.info{background:rgba(90,169,255,.08);border-color:rgba(90,169,255,.3);color:#b3d4ff}
.banner b{color:inherit;font-weight:650}

/* ---------- metrics ---------- */
/* ---- 四阶段面板（语音→切割→首段→批量） ---- */
.phase{max-width:1560px;margin:14px auto 0;padding:0 24px}
.phcard{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);overflow:hidden}
.phhead{display:flex;align-items:center;gap:12px;padding:11px 16px;border-bottom:1px solid var(--line);background:var(--panel2)}
.phhead .st{font-weight:650;font-size:14.5px;white-space:nowrap}
.phhead .steps{display:flex;align-items:center;gap:0;flex:1;justify-content:flex-end}
.steps .sp{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--dim2);white-space:nowrap}
.steps .sp.on{color:var(--accent);font-weight:620}
.steps .sp.done{color:var(--ok)}
.steps .sp i{width:18px;height:18px;border-radius:50%;border:1px solid currentColor;display:grid;place-items:center;font-size:10.5px;font-style:normal}
.steps .ln{width:26px;height:1px;background:var(--line);margin:0 10px;flex:none}
.phbody{padding:13px 16px}
.cutbox{border:1px solid var(--line);border-radius:10px;background:var(--panel2);padding:2px 12px;max-height:320px;overflow-y:auto}
.cutrow{padding:8px 0;border-top:1px dashed var(--line);display:grid;grid-template-columns:44px 1fr 26px;gap:4px 12px}
.cutrow:first-child{border-top:none}
.cutrow .cid{color:var(--accent2);font-weight:650;font-variant-numeric:tabular-nums;font-size:13px}
.cutrow .cmeta{color:var(--dim2);font-size:11.5px;font-variant-numeric:tabular-nums}
.cutrow .cmeta.bad{color:var(--err)}
.cutrow .ctxt{color:var(--dim);font-size:12.5px;line-height:1.65;grid-column:2}
/* 「✎ 改文字」：成品语音模式的文字是本地听写出来的，允许在这一步逐段改 */
.cutrow .cedit{grid-column:3;grid-row:1/3;align-self:center;text-align:center;cursor:pointer;
  color:var(--dim2);font-size:14px;border-radius:6px;padding:3px 0;user-select:none}
.cutrow .cedit:hover{color:var(--accent);background:var(--panel2)}
.lineedit{width:100%;min-height:110px;margin-top:9px;padding:10px 12px;border-radius:9px;
  border:1px solid var(--line);background:var(--panel2);color:var(--txt);font-family:inherit;
  font-size:13px;line-height:1.8;resize:vertical;outline:none}
.lineedit:focus{border-color:var(--accent)}
.metrics{max-width:1560px;margin:16px auto 0;padding:0 24px;display:flex;gap:10px;flex-wrap:wrap}
.metric{
  background:var(--panel);border:1px solid var(--line);border-radius:12px;
  padding:10px 16px;min-width:104px;
}
.metric .k{font-size:11.5px;color:var(--dim2);letter-spacing:.4px;text-transform:uppercase}
.metric .v{font-size:20px;font-weight:660;margin-top:2px;font-variant-numeric:tabular-nums}
.metric .v.sm{font-size:15px;font-weight:560;padding-top:4px}

/* ---------- grid ---------- */
.grid{
  max-width:1560px;margin:18px auto;padding:0 24px;
  display:grid;grid-template-columns:repeat(auto-fill,minmax(268px,1fr));gap:16px;
}
.card{
  background:var(--panel);border:1px solid var(--line);border-radius:var(--r);
  overflow:hidden;display:flex;flex-direction:column;transition:.18s;position:relative;
}
.card:hover{border-color:#39404e;transform:translateY(-2px);box-shadow:0 8px 26px rgba(0,0,0,.35)}
.card.picked{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent),0 8px 26px rgba(255,138,61,.15)}
.card.failed{border-color:rgba(255,92,92,.45)}

.stage{position:relative;aspect-ratio:16/9;background:#0a0c0f;overflow:hidden}
.stage video{width:100%;height:100%;object-fit:contain;display:block;background:#000}
.finalwrap{padding:0 22px}
.finalbar{margin:16px 0 4px;padding:14px 16px;border:1px solid var(--line);border-radius:var(--r);background:var(--panel)}
.finalbar .hd{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:11px}
.finalbar .hd b{font-size:13.5px}
.finalbar video{width:100%;max-height:54vh;display:block;background:#000;border-radius:10px}
.finalbar .frow{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px}
.stage .ph{
  position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
  justify-content:center;gap:12px;color:var(--dim);font-size:12.5px;text-align:center;padding:22px;
}
.spin{
  width:34px;height:34px;border-radius:50%;
  border:3px solid rgba(255,138,61,.2);border-top-color:var(--accent);
  animation:sp 1s linear infinite;
}
@keyframes sp{to{transform:rotate(360deg)}}
.shimmer{
  position:absolute;inset:0;
  background:linear-gradient(105deg,transparent 30%,rgba(255,255,255,.045) 50%,transparent 70%);
  background-size:220% 100%;animation:sh 2.1s ease-in-out infinite;
}
@keyframes sh{0%{background-position:120% 0}100%{background-position:-120% 0}}
.errbox{
  position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:10px;padding:22px;text-align:center;background:rgba(255,92,92,.07);
}
.errbox .ico{font-size:26px}
.errbox .t{color:#ff9b9b;font-weight:600;font-size:13.5px}
.errbox .m{color:var(--dim);font-size:11.5px;line-height:1.5;word-break:break-word;max-height:110px;overflow:auto}

.pick{
  position:absolute;top:9px;left:9px;z-index:6;width:27px;height:27px;border-radius:50%;
  background:rgba(10,12,15,.72);border:1.5px solid rgba(255,255,255,.35);
  display:flex;align-items:center;justify-content:center;cursor:pointer;
  font-size:12.5px;font-weight:700;color:#fff;transition:.15s;backdrop-filter:blur(4px);
}
.pick:hover{border-color:var(--accent);transform:scale(1.08)}
.pick.on{background:var(--accent);border-color:var(--accent);color:#1a1206}
.dur{
  position:absolute;top:9px;right:9px;z-index:6;padding:3px 9px;border-radius:7px;
  background:rgba(10,12,15,.72);font-size:11.5px;font-variant-numeric:tabular-nums;
  color:#dfe4ec;backdrop-filter:blur(4px);
}
.badge{
  position:absolute;bottom:9px;right:9px;z-index:6;padding:3px 8px;border-radius:7px;
  font-size:10.5px;font-weight:650;letter-spacing:.4px;background:rgba(10,12,15,.72);
  backdrop-filter:blur(4px);
}
.badge.ultra{color:#ffd479;border:1px solid rgba(255,212,121,.4)}

.body{padding:12px 13px 13px;display:flex;flex-direction:column;gap:9px;flex:1}
.title{display:flex;align-items:center;gap:7px;font-size:13.5px;font-weight:620}
.title .n{color:var(--dim2);font-size:11.5px;font-weight:500}
.line{
  color:var(--dim);font-size:12.5px;line-height:1.55;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;
  white-space:pre-wrap;
}
/* 「查看全部文案」：卡片只露 2 行（文案里带换行时更少），全文走弹窗 */
.moreline{display:flex;align-items:center;gap:7px;margin-top:-3px}
.more{
  color:var(--info);font-size:11.5px;cursor:pointer;border-bottom:1px dashed rgba(94,169,255,.45);
  padding-bottom:1px;user-select:none;
}
.more:hover{color:#8cc4ff;border-bottom-color:#8cc4ff}
.moreline .wc{font-size:11px;color:var(--dim2)}
/* 「✍ 提示词就绪」点一下就把这一镜的提示词复制走（2026-09-18 用户要的）。
   必须**看起来可点** —— 沿用「查看全部文案」那套虚线底边的视觉语言，
   否则客户不会想到去点它。 */
.promptok{
  cursor:pointer;user-select:none;color:var(--ok);
  border-bottom:1px dashed rgba(60,200,120,.45);padding-bottom:1px;
}
.promptok:hover{color:#6ee7a0;border-bottom-color:#6ee7a0}
.promptok .cpi{font-weight:400;opacity:.75;font-size:11px}
.linefull{white-space:pre-wrap;word-break:break-word;color:var(--txt);font-size:13px;line-height:1.95;
  max-height:46vh;overflow:auto;background:var(--panel2);border:1px solid var(--line);
  border-radius:10px;padding:11px 13px;margin:2px 0 10px}
.lmeta{display:flex;gap:14px;flex-wrap:wrap;font-size:11.5px;color:var(--dim2);margin-bottom:2px}
.lmeta b{color:var(--dim);font-weight:600}
.askbox.wide{width:620px}
.spacer2{flex:1}
.vers{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.vchip{
  padding:3px 9px;border-radius:7px;font-size:11.5px;cursor:pointer;
  background:var(--panel3);border:1px solid var(--line);color:var(--dim);transition:.15s;
  display:inline-flex;align-items:center;gap:5px;
}
.vchip:hover{border-color:var(--accent);color:var(--txt)}
.vchip.on{background:rgba(255,138,61,.16);border-color:var(--accent);color:var(--accent2);font-weight:600}
.vchip .sd{width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.65}
.vchip.done .sd{background:var(--ok);opacity:1}
.vchip.run .sd{background:var(--warn);opacity:1;animation:bl 1.3s infinite}
.vchip.err .sd{background:var(--err);opacity:1}
@keyframes bl{50%{opacity:.25}}
.meta{font-size:11.5px;color:var(--dim2);display:flex;gap:10px;flex-wrap:wrap}
/* 抽帧自检结果（防字幕 / 防背景漂移）—— 可疑必须显眼 */
.qc{font-size:11.5px;line-height:1.5;padding:5px 8px;border-radius:6px;margin-top:2px}
.qc.ok{color:var(--ok);background:color-mix(in srgb, var(--ok) 10%, transparent)}
.qc.bad{color:var(--warn);background:color-mix(in srgb, var(--warn) 14%, transparent);
  border:1px solid color-mix(in srgb, var(--warn) 35%, transparent)}
.qcw{color:var(--warn);font-size:10px;margin-left:3px}
.acts{display:flex;gap:7px;flex-wrap:wrap}
.acts .btn{flex:1 1 auto;justify-content:center;text-align:center;white-space:nowrap}

/* ---------- footer ---------- */
footer{
  position:fixed;left:0;right:0;bottom:0;z-index:40;
  background:rgba(23,26,32,.94);backdrop-filter:blur(14px);border-top:1px solid var(--line);
}
.fwrap{max-width:1560px;margin:0 auto;padding:12px 24px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.chips{display:flex;gap:7px;flex-wrap:wrap;align-items:center;flex:1;min-width:200px}
.ochip{
  display:inline-flex;align-items:center;gap:6px;padding:5px 8px 5px 10px;border-radius:9px;
  background:var(--panel3);border:1px solid var(--line);font-size:12.5px;
}
.ochip .num{
  width:17px;height:17px;border-radius:50%;background:var(--accent);color:#1a1206;
  font-size:10.5px;font-weight:700;display:flex;align-items:center;justify-content:center;
}
.ochip .mv{
  cursor:pointer;color:var(--dim2);font-size:11px;line-height:1;padding:2px 3px;border-radius:4px;
}
.ochip .mv:hover{color:var(--accent);background:rgba(255,138,61,.12)}
.empty{color:var(--dim2);font-size:12.5px}

/* ---------- drawer ---------- */
.mask{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:50;opacity:0;pointer-events:none;transition:.22s}
.mask.on{opacity:1;pointer-events:auto}
.drawer{
  position:fixed;top:0;right:0;bottom:0;width:400px;max-width:92vw;z-index:51;
  background:var(--panel);border-left:1px solid var(--line);
  transform:translateX(102%);transition:transform .26s cubic-bezier(.4,0,.2,1);
  display:flex;flex-direction:column;
}
.drawer.on{transform:none}
.dhead{padding:17px 19px;border-bottom:1px solid var(--line);display:flex;align-items:center;gap:10px}
.dhead h3{font-size:15px;font-weight:650;flex:1}
.dbody{flex:1;overflow-y:auto;padding:12px 14px}
.hitem{
  padding:11px 13px;border-radius:11px;border:1px solid var(--line);background:var(--panel2);
  margin-bottom:9px;cursor:pointer;transition:.15s;
}
.hitem:hover{border-color:var(--accent)}
.hitem.cur{border-color:var(--accent);background:rgba(255,138,61,.09)}
.hitem .hn{font-size:13.5px;font-weight:600;display:flex;align-items:center;gap:8px}
.hitem .hm{font-size:11.5px;color:var(--dim2);margin-top:3px;display:flex;gap:10px;flex-wrap:wrap}
.hitem .del{margin-left:auto;color:var(--dim2);font-size:11.5px;padding:2px 7px;border-radius:6px}
.hitem .del:hover{color:var(--err);background:rgba(255,92,92,.12)}
.toast{
  position:fixed;left:50%;bottom:118px;transform:translateX(-50%) translateY(14px);z-index:80;
  background:var(--panel3);border:1px solid var(--line);border-radius:11px;
  padding:10px 18px;font-size:13px;opacity:0;pointer-events:none;transition:.22s;
  box-shadow:0 10px 30px rgba(0,0,0,.45);max-width:80vw;text-align:center;
}
.toast.on{opacity:1;transform:translateX(-50%) translateY(0)}
.toast.err{border-color:rgba(255,92,92,.5);color:#ffb3b3}
.toast.ok{border-color:rgba(53,201,138,.5);color:#a6f0cd}
/* ---------- 自绘确认框（不用原生 confirm：嵌入式预览面板会把它静默拦掉） ---------- */
.askmask{position:fixed;inset:0;background:rgba(0,0,0,.62);z-index:95;opacity:0;pointer-events:none;
  transition:.18s;display:flex;align-items:center;justify-content:center;padding:20px}
.askmask.on{opacity:1;pointer-events:auto}
.askbox{background:var(--panel);border:1px solid var(--line);border-radius:16px;width:452px;max-width:100%;
  box-shadow:0 24px 64px rgba(0,0,0,.65);overflow:hidden;transform:translateY(12px) scale(.98);transition:.18s}
.askmask.on .askbox{transform:none}
.askhead{padding:18px 22px 0;font-size:15.5px;font-weight:650;display:flex;align-items:center;gap:9px}
.askhead::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--accent);flex:none}
.askbody{padding:12px 22px 20px;color:var(--dim);font-size:13.5px;line-height:1.8}
.askbody b{color:var(--txt);font-weight:620}
.askacts{display:flex;gap:9px;justify-content:flex-end;padding:14px 22px;background:var(--panel2);border-top:1px solid var(--line)}
@media(max-width:640px){
  .hwrap,.banners,.metrics,.grid,.fwrap{padding-left:14px;padding-right:14px}
  .grid{grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:12px}
}
</style>
</head>
<body>

<header>
  <div class="hwrap">
    <div class="hrow">
      <div class="brand">
        <span class="dot" id="hb"></span>
        <span id="brandName">数字人成片台</span>
        <span class="sub" id="brandSub"></span>
      </div>
      <div class="spacer"></div>
      <span class="pill" id="pAcct"></span>
      <span class="pill" id="pHeart">—</span>
      <span class="pill click" onclick="openDrawer()">📁 历史 <b id="hCount">0</b></span>
    </div>
    <div class="ctrl">
      <select id="epSel" onchange="switchEpisode(this.value)"></select>
      <span class="seg" id="segInst" title="提交档位：Ultra 更快（需 plus 及以上会员），Plus 通用">
        <button data-i="plus" onclick="setInst('plus')">Plus</button>
        <button data-i="ultra" onclick="setInst('ultra')">⚡ Ultra</button>
      </span>
      <div class="spacer"></div>
      <button class="btn ghost sm" id="btnSubmit" onclick="submitAll()">▶ 开始生成</button>
      <button class="btn ghost sm" onclick="refresh(true)">↻ 立即刷新</button>
    </div>
  </div>
</header>

<div class="phase" id="phase"></div>
<div class="banners" id="banners"></div>
<div class="metrics" id="metrics"></div>
<div class="grid" id="grid"></div>

<div class="finalwrap"><div id="finalbar"></div></div>

<footer>
  <div class="fwrap">
    <div class="chips" id="chips"><span class="empty">勾选卡片左上角圆点来选择要合并的片段，勾选顺序就是成片顺序</span></div>
    <div class="acts" style="display:flex;gap:9px;align-items:center">
      <span class="pill" id="mergeInfo"></span>
      <button class="btn" id="btnMerge" onclick="doMerge()">🎬 合并成片</button>
    </div>
  </div>
</footer>

<div class="mask" id="mask" onclick="closeDrawer()"></div>
<div class="drawer" id="drawer">
  <div class="dhead">
    <h3>历史记录</h3>
    <button class="btn ghost sm" onclick="closeDrawer()">关闭</button>
  </div>
  <div class="dbody" id="hist"></div>
</div>
<div class="toast" id="toast"></div>

<div class="askmask" id="askMask">
  <div class="askbox" id="askBox">
    <div class="askhead" id="askTitle">确认</div>
    <div class="askbody" id="askBody"></div>
    <div class="askacts">
      <button class="btn ghost sm" id="askCancel">取消</button>
      <button class="btn sm" id="askOK">确定</button>
    </div>
  </div>
</div>

<script>
const BOOT = __BOOT_JSON__;
let S = BOOT.state || {};
let ACCT = BOOT.account || {};
let HIST = BOOT.history || [];
let HIDDEN = BOOT.hidden || [];        // 已被「移出历史」的期（视频还在硬盘上，可以找回）
let CFG = BOOT.config || {};
let picked = [];          // [{shotId, vid}] 顺序 = 合并顺序
let cur = BOOT.currentEpisode || "";
let busy = false;
let LAST_SIG = "";
let GRID_DIRTY = false;
let LAST_FHTML = null;

/* ---------------- 工具 ---------------- */
const $ = id => document.getElementById(id);
function esc(s){ return String(s==null?"":s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function toast(msg, kind){
  const t = $("toast");
  t.textContent = msg;
  t.className = "toast on " + (kind||"");
  clearTimeout(t._h);
  t._h = setTimeout(()=>{ t.className = "toast " + (kind||""); }, 3600);
}
/* 自绘确认框：返回 Promise<boolean>。
   为什么不用浏览器原生弹窗：看板在预览面板/iframe 里运行时，原生弹窗会被宿主
   静默拦截并返回 false，表现为「点了按钮完全没反应」，连报错都没有。 */
function ask(o){
  return new Promise(function(res){
    var m = $("askMask"), bOK = $("askOK"), bNO = $("askCancel");
    $("askTitle").textContent = o.title || "确认操作";
    $("askBody").innerHTML = o.body || "";
    bOK.textContent = o.ok || "确定";
    bNO.textContent = o.cancel || "取消";
    bOK.className = "btn sm" + (o.danger ? " danger" : "");
    bNO.style.display = (o.cancel === null) ? "none" : "";
    function done(v){
      m.classList.remove("on");
      document.removeEventListener("keydown", onKey);
      bOK.onclick = bNO.onclick = m.onclick = null;
      res(v);
    }
    function onKey(e){ if(e.key === "Escape" || e.key === "Esc") done(false); }
    bOK.onclick = function(){ done(true); };
    bNO.onclick = function(){ done(false); };
    m.onclick = function(e){ if(e.target === m) done(false); };
    document.addEventListener("keydown", onKey);
    m.classList.add("on");
    setTimeout(function(){ try{ bOK.focus(); }catch(x){} }, 40);
  });
}
async function api(path, body){
  const opt = body ? {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)} : {};
  const r = await fetch(path, opt);
  const j = await r.json().catch(()=>({ok:false, error:"返回不是 JSON"}));
  if(!j.ok){ throw new Error(j.error || ("HTTP " + r.status)); }
  return j;
}
function mediaURL(ep, f){
  return "/media?ep=" + encodeURIComponent(ep) + "&f=" + encodeURIComponent(f);
}

/* ---------------- 状态刷新 ---------------- */
async function refresh(manual){
  try{
    const j = await fetch("/api/state?ep=" + encodeURIComponent(cur)).then(r=>r.json());
    if(!j.ok) throw new Error(j.error||"state 拉取失败");
    S = j.state; ACCT = j.account || ACCT; CFG = j.config || CFG;
    if(j.history) HIST = j.history;
    HIDDEN = j.hidden || [];
    renderHist();
    if(!cur) cur = j.currentEpisode || "";
    render();
    if(manual) toast("已刷新", "ok");
  }catch(e){
    $("hb").className = "dot dead";
    $("pHeart").className = "pill err";
    $("pHeart").innerHTML = "后台未响应";
  }
}
async function refreshHistory(){
  try{
    const j = await fetch("/api/history").then(r=>r.json());
    if(j.ok){ HIST = j.history || []; HIDDEN = j.hidden || []; renderHist(); }
  }catch(e){}
}

/* ---------------- 渲染 ---------------- */
function render(force){
  const ep = S.episode || cur;
  const stage = S.stage || "tts";
  const T = S.tts || {};
  const CUT = (S.cuts || {}).plan || null;
  // 语音来源：clone=用音色样本克隆出整条语音（默认）/ direct=直接用客户上传的成品语音
  // （2026-09-23 新增）。两条路只有"音轨从哪来"不同，从切割方案往后界面完全一样。
  const VM = S.voiceMode || "clone";
  const SP = S.speech || null;
  $("brandName").textContent = (ACCT.client || S.client || "客户") + " · 数字人成片台";
  $("brandSub").textContent = ep ? "当前：" + ep : "";

  // 心跳
  const hb = S.heartbeat || "";
  const age = hb ? (Date.now() - new Date(hb.replace(/-/g,"/")).getTime())/1000 : 1e9;
  const alive = age < 45;
  const running = (S.shots||[]).some(s => (s.versions||[]).some(v => ["queued","submitted","running"].includes(v.status)));
  $("hb").className = "dot" + (!alive ? " dead" : (running ? " busy" : ""));
  $("pHeart").className = "pill" + (!alive ? " err" : (running ? " warn" : " ok"));
  $("pHeart").innerHTML = alive
    ? (running ? "⏳ 后台在跑" : "● 后台待命") + " <b>" + (hb.split(" ")[1]||"") + "</b>"
    : "⚠ 后台离线";

  // 会员
  const m = ACCT.member ? (ACCT.memberLevel || "会员") : "未确认会员";
  $("pAcct").className = "pill" + (ACCT.member ? " ok" : "");
  $("pAcct").innerHTML = "👤 " + esc(ACCT.client||"") + " · " + esc(m)
    + (ACCT.maxConcurrent ? " · " + ACCT.maxConcurrent + " 并发" : "")
    + (ACCT.expireDate ? " · 至 " + esc(ACCT.expireDate) : "");

  // 期选择
  const sel = $("epSel");
  const opts = HIST.length ? HIST : [{episode: ep}];
  const want = opts.map(o => o.episode).join("|");
  if(sel.dataset.sig !== want){
    sel.dataset.sig = want;
    sel.innerHTML = opts.map(o =>
      `<option value="${esc(o.episode)}"${o.episode===ep?" selected":""}>${esc(o.episode)}${o.shotCount?` （${o.shotCount} 镜 · ${o.doneCount||0} 完成）`:""}</option>`
    ).join("");
  }
  $("hCount").textContent = HIST.length || 1;

  // 档位（本版音频恒为「克隆音轨切片 1:1 复用」，没有音频用途开关）
  document.querySelectorAll("#segInst button").forEach(b =>
    b.classList.toggle("on", b.dataset.i === (S.instanceType || CFG.defaultInstance || "plus")));

  // 横幅
  const bn = [];
  (S.banners||[]).forEach(b => bn.push(`<div class="banner ${b.kind||"info"}">${b.html}</div>`));
  if(!alive) bn.push(`<div class="banner err"><span>🛑</span><div><b>后台进程没在跑了。</b>
     生成中的任务不会自己往前走。客户电脑重启过、或者进程被关掉都会这样。<br>
     恢复方法：双击技能目录里的 <b>启动看板.bat</b>（或在技能里说一句「打开看板」），后台会自己接回没跑完的任务。</div></div>`);
  if(ACCT.lastConcurrencyFail && !running)
    bn.push(`<div class="banner warn"><span>⚡</span><div><b>上次遇到过并发额度不足。</b>
     已自动改成一条一条跑。如果客户会员到期了，续费后可以再开并发。<br>
     <span class="sub">${esc(ACCT.lastConcurrencyFail)}</span></div></div>`);
  $("banners").innerHTML = bn.join("");

  // 指标
  const shots = S.shots || [];
  const all = shots.flatMap(s => s.versions || []);
  const nDone = all.filter(v=>v.status==="done").length;
  const nRun  = all.filter(v=>["queued","submitted","running"].includes(v.status)).length;
  const nErr  = all.filter(v=>["failed","blocked"].includes(v.status)).length;
  const coin  = all.filter(v=>v.status==="done").reduce((a,v)=>a+(v.costCoin||0),0);
  const ready = shots.filter(s => (s.versions||[]).some(v=>v.status==="done")).length;
  $("metrics").innerHTML = [
    ["镜头", shots.length, ""],
    ["已成片", ready, ""],
    ["生成中", nRun, nRun?"warn":""],
    ["失败", nErr, nErr?"err":""],
    ["累计消耗", coin ? coin + " 币" : "—", "sm"],
    ["折合", coin ? "≈" + (coin*0.004).toFixed(2) + " 元" : "—", "sm"],
  ].map(([k,v,c])=>`<div class="metric"><div class="k">${k}</div><div class="v ${c==="sm"?"sm":""}" style="${c==="warn"?"color:var(--warn)":c==="err"?"color:var(--err)":""}">${v}</div></div>`).join("");

  // 卡片：指纹没变 / 有视频正在播放 → 不重建 DOM，避免播放被轮询打断
  const sig = gridSig(shots);
  const mustRebuild = (sig !== LAST_SIG) || GRID_DIRTY;
  if(mustRebuild){
    const emptyHint = stage === "tts"
      ? (VM === "direct" ? "正在读取你上传的语音…好了这里会出现切割方案。"
                         : "正在生成语音…语音好了这里会出现切割方案。")
      : stage === "cuts" ? "切割方案还没确认 —— 确认之后这里会出现镜头卡片。"
      : "这一期还没有镜头。让 agent 先跑语音克隆与切割。";
    const html = shots.map(s => card(s)).join("") ||
      `<div class="empty" style="padding:40px 0">${emptyHint}</div>`;
    if(rebuildSafe("grid", html, !!force)){ LAST_SIG = sig; GRID_DIRTY = false; }
    else { GRID_DIRTY = true; }
  }

  // 底部
  const done = shots.filter(s => (s.versions||[]).some(v=>v.status==="done"));
  picked = picked.filter(p => done.some(s => s.id === p.shotId));
  renderChips();
  const mg = S.merge || {};
  $("mergeInfo").className = "pill" + (mg.status === "running" ? " warn" : mg.status === "done" ? " ok" : "");
  $("mergeInfo").innerHTML = mg.status === "running" ? "⏳ 正在合并…"
    : mg.status === "failed" ? "❌ 合并失败"
    : mg.output ? "✔ 成片：" + esc(String(mg.output).split("/").pop()) : "成片：未合并";
  $("btnMerge").disabled = picked.length < 1 || busy || mg.status === "running";
  const fs = firstState(shots);
  $("btnSubmit").disabled = !canSubmit(stage, T, shots, busy);
  $("btnSubmit").textContent = ({tts:(VM === "direct" ? "▶ 开始切割" : "▶ 生成语音"),
    cuts:"✂ 待确认切割",
    first:(fs.started ? "▶ 继续生成剩余" : "▶ 生成首段"),
    h3:"▶ 继续生成", done:"▶ 开始生成"})[stage] || "▶ 开始生成";
  renderPhase(stage, T, CUT, shots);
  renderFinal(mg);
}

/* ---------------- 四阶段面板 ---------------- */
const STEP_KEYS = ["tts", "cuts", "first", "h3"];
const STEP_NAME = {tts:"生成语音", cuts:"确认切割", first:"首段验证", h3:"批量生成"};

// 首段验证闸的判据：**第 1 段有没有跑过**（看版本列表，不看别的状态位）
// 为什么不用单独的状态位：重跑/重试会把它和事实冲散，版本列表才是事实。
function firstState(shots){
  shots = shots || [];
  const s1 = shots[0];
  return {
    started: !!(s1 && (s1.versions||[]).length),
    // 「剩余」= 还没有完成/在跑的段。口径要和后端 continue_all() 一致：
    // 失败版本也算「待跑」（点继续时会重新提交），所以不能只看有没有版本。
    left: shots.filter(s => !(s.versions||[]).some(v =>
      ["done","queued","submitted","running"].includes(v.status))).length,
    // promptSource 形如 "agent 手写（1234 字符）" / "⚠ 模板回退（agent 尚未写 prompt）"
    promptReady: shots.filter(s => String(s.promptSource||"").indexOf("agent 手写") === 0).length,
    total: shots.length,
  };
}

function canSubmit(stage, T, shots, busy){
  if(busy) return false;
  if(stage === "tts")  return !["submitted","running","preparing"].includes(T.status || "");
  if(stage === "cuts") return false;                       // 必须先确认切割方案
  if(stage === "first"){
    if(!shots.length) return false;
    const f = firstState(shots);
    return f.started ? f.left > 0 : true;                  // 未跑 → 生成首段；跑过 → 继续剩余
  }
  return shots.some(s => !(s.versions||[]).length);        // h3 / done
}

function renderPhase(stage, T, CUT, shots){
  const idx = {tts:0, cuts:1, first:2, h3:3, done:4}[stage] ?? 0;
  const vmd = (S.voiceMode || "clone") === "direct";      // 成品语音模式
  const SP = S.speech || null;
  const bar = STEP_KEYS.map((k,i) =>
    `<span class="sp ${i < idx ? "done" : (i === idx ? "on" : "")}">
       <i>${i < idx ? "✓" : (i+1)}</i>${(k === "tts" && vmd) ? "准备语音" : STEP_NAME[k]}</span>`
    + (i < STEP_KEYS.length-1 ? `<span class="ln"></span>` : "")
  ).join("");

  let body = "";
  if(stage === "tts"){
    if(vmd){
      // 成品语音：没有克隆，只有"本地读取 → 出切割方案"
      const st = T.status || "queued";
      const label = {queued:"排队中", preparing:"正在读取…", done:"已完成",
                     failed:"失败"}[st] || st;
      body = `<div style="font-size:13.5px">🎧 直接用<b>你上传的这段语音</b>
        （不走语音克隆、不花钱）—— <b>${label}</b></div>`;
      const meta = [];
      if(SP && SP.file) meta.push("文件 " + esc(String(SP.file).split("/").pop()));
      if(SP && SP.duration) meta.push("时长 " + (+SP.duration).toFixed(1) + "s");
      if(SP && SP.textSource) meta.push("文字：" +
        (SP.textSource === "asr" ? "本地听写（待核对）" : "你给的文案"));
      if(meta.length) body += `<div class="sub" style="margin-top:6px">${meta.join(" · ")}</div>`;
      if(T.note) body += `<div class="sub" style="margin-top:6px">${esc(T.note)}</div>`;
      if(T.error) body += `<div class="banner err" style="margin-top:10px">${esc(T.error)}</div>`;
      if(st === "failed")
        body += `<div style="margin-top:12px"><button class="btn sm" onclick="retryTts()">↻ 重新读取语音</button></div>`;
    } else {
      const st = T.status || "queued";
      const label = {queued:"排队中", submitted:"已提交，生成中", running:"生成中",
                     done:"已完成", failed:"失败"}[st] || st;
      const mine = T.requestedAt ? Math.max(0, Math.floor(
        (Date.now() - new Date(String(T.requestedAt).replace(/-/g,"/")).getTime())/60000)) : 0;
      body = `<div style="font-size:13.5px">🎙 正在用你给的音色把文案念成语音 —— <b>${label}</b>`
        + ((st==="submitted"||st==="running") ? ` · 已等 ${mine} 分` : "") + `</div>`;
      const meta = [];
      // 🔴 2026-10-29：把"这条是谁念的"标出来（普通话+情绪参考 / 方言多语种）。
      //   客户听出"方言不地道"时，第一件事就是确认引擎选错没有。
      if(S.ttsEngineLabel || T.engineLabel)
        meta.push("引擎 " + esc(T.engineLabel || S.ttsEngineLabel));
      if(T.taskId) meta.push("任务号 " + esc(T.taskId));
      if(T.expected) meta.push("预估 " + T.expected + "s");
      if(T.duration) meta.push("实测 " + T.duration + "s");
      if(meta.length) body += `<div class="sub" style="margin-top:6px">${meta.join(" · ")}</div>`;
      if(T.truncated) body += `<div class="banner warn" style="margin-top:10px">
        ⚠ 语音实测时长明显短于预估 —— 有可能尾部被截断，请**亲听**确认。</div>`;
      if(T.error) body += `<div class="banner err" style="margin-top:10px">${esc(T.error)}</div>`;
      else if(T.note) body += `<div class="sub" style="margin-top:6px">${esc(T.note)}</div>`;
      if(st === "failed")
        body += `<div style="margin-top:12px"><button class="btn sm" onclick="retryTts()">↻ 重新生成语音</button></div>`;
    }
  }
  else if(stage === "cuts"){
    const segs = (CUT && CUT.segments) || [];
    const rows = segs.map(s => {
      const over = (+s.durationSec) > 15.05;
      const sp = s.durationSec ? (s.syllables / s.durationSec).toFixed(2) : "—";
      return `<div class="cutrow">
        <span class="cid">${esc(s.id)}</span>
        <span class="cmeta ${over?"bad":""}">${(+s.start).toFixed(2)}→${(+s.end).toFixed(2)}s
          · <b style="color:inherit">${(+s.durationSec).toFixed(2)}s</b> · ${s.syllables} 音节 · 语速 ${sp}
          ${over ? "· ❌ 超 15s" : ""}</span>
        <span class="ctxt">${esc(s.line)}</span>
        <span class="cedit" onclick="editLine('${s.id}')"
              title="改这一段的文字（只改文字，不动音频与时长）">✎</span>
      </div>`;
    }).join("");
    body = `<div style="font-size:13.5px;margin-bottom:9px">
        ${vmd ? "🎧 用的是你上传的语音" : "🎙 语音已生成"} · 整条
        <b>${CUT ? CUT.total.toFixed(2) : "—"}s</b> →
        建议切 <b>${segs.length}</b> 段（每段 ≤15s、不切断句子）
      </div>`
      + (vmd ? `<div class="banner warn" style="margin-bottom:10px">
          ✎ 下面的文字是<b>机器听写</b>出来的 —— 同音字、中英混杂（英文词常被按拼音写错）
          最容易出错，请<b>逐段核对</b>；点每行右边的 <b>✎</b> 就能当场改。</div>` : "")
      + (CUT && CUT.hardCut ? `<div class="banner warn" style="margin-bottom:10px">
          ⚠ 有长句被<b>硬切</b>（可能切在话中间）—— 建议先把那句文案拆成两句，再点「重新切割」。</div>` : "")
      + (CUT && CUT.oversize ? `<div class="banner err" style="margin-bottom:10px">
          ❌ 有段落超过 15s 硬上限，不能提交 —— 请点「重新切割」。</div>` : "")
      + `<div class="cutbox">${rows || "<div class='sub' style='padding:12px 0'>还没有切割方案</div>"}</div>
      <div style="margin-top:12px;display:flex;gap:9px;flex-wrap:wrap">
        <button class="btn sm" onclick="confirmCuts()"${(CUT && CUT.oversize) ? " disabled" : ""}>✅ 确认切割方案</button>
        <button class="btn ghost sm" onclick="replan()">↻ 重新切割</button>
      </div>
      <div class="sub" style="margin-top:9px">
        确认后<b>不会立刻烧钱</b> —— 先等提示词写好，再点「▶ 生成首段」<b>只跑第 1 段</b>，
        看了满意才点「继续生成剩余」。
      </div>`
      + (vmd ? `<div class="sub" style="margin-top:6px">
          点 <b>✎</b> 改过文字的那一镜，提示词会作废 —— 助手会重新写一遍再提交。</div>` : "");
  }
  else if(stage === "first"){
    const f = firstState(shots);
    const doneN = shots.filter(s => (s.versions||[]).some(v => v.status === "done")).length;
    const runN = shots.filter(s => (s.versions||[]).some(v =>
      ["queued","submitted","running"].includes(v.status))).length;
    // 「剩余」取自 firstState().left（口径与后端 continue_all() 一致），
    // 这样单独生成过某镜之后，这里的数字会自动跟着减，不会还写着老数目
    const remain = f.left;
    body = `<div style="font-size:13.5px">
        🎬 <b>首段验证</b> —— 第 1 段${doneN ? "已经生成好了" : (runN ? "正在生成中" : "还没提交")}。
      </div>
      <div class="sub" style="margin-top:7px;line-height:1.7">
        ${f.promptReady === f.total && f.total
          ? `✅ 提示词已就绪 ${f.promptReady}/${f.total} 段。`
          : `⏳ 提示词已就绪 <b>${f.promptReady}/${f.total}</b> 段 —— 还没写好的段提交时会被自检拦下。`}<br>
        ${f.started
          ? `先看下面第 1 段的画面和口型 —— 满意就点右边继续跑剩余 ${remain} 段；不满意就在那张卡片上点「↻ 再跑一版」。也可以只用某张卡片上的「▶ 单独生成这镜」，一个一个来。这样最多只花 1 段的钱。`
          : `点右边的「▶ 生成首段」只跑第 1 段 —— 满意再跑剩余 ${remain} 段。也支持在单张卡片上「▶ 单独生成这镜」。`}
      </div>
      <div style="margin-top:12px">
        <button class="btn sm" onclick="${f.started ? "continueRun()" : "submitAll()"}"
          ${f.started ? (remain > 0 ? "" : " disabled") : ""}>
          ${f.started ? (remain > 0 ? `▶ 继续生成剩余 ${remain} 段` : "✅ 已全部提交") : "▶ 生成首段"}</button>
      </div>`;
  }
  else {
    const n = shots.length;
    const doneN = shots.filter(s => (s.versions||[]).some(v => v.status === "done")).length;
    const runN = shots.filter(s => (s.versions||[]).some(v =>
      ["queued","submitted","running"].includes(v.status))).length;
    const pend = n - doneN - runN;
    body = `<div style="font-size:13.5px">
        进度 <b>${doneN}</b> / ${n} 段完成${runN ? ` · <b style="color:var(--warn)">${runN}</b> 段生成中` : ""}
        ${pend > 0 && stage !== "done" ? ` · ${pend} 段待提交` : ""}
      </div>
      <div class="sub" style="margin-top:6px">
        ${doneN === n && n > 0 ? "全部片段已生成 —— 在下面勾选想要的版本（勾选顺序就是成片顺序），点「合并成片」。"
          : "可以关掉这个页面，后台会继续跑；重开时双击「启动看板.bat」即可。"}
      </div>`;
  }

  // #phase 里没有 video，所以**不走** rebuildSafe 的播放保护（那套会拒绝重建导致进度不刷新）。
  // 改用内容指纹：不变就不碰 DOM，避免每 5 秒闪一下。
  setPhaseHTML(`<div class="phcard"><div class="phhead">
      <span class="st">${esc(S.stageLabel || "① 生成语音中")}</span>
      <span class="steps">${bar}</span>
    </div><div class="phbody">${body}</div></div>`);
}

let LAST_PHASE = "";
function setPhaseHTML(html){
  if(html === LAST_PHASE) return;
  LAST_PHASE = html;
  const el = $("phase");
  if(el) el.innerHTML = html;
}

function fitStage(v, failed){
  if(!v) return;
  const st = v.closest ? v.closest(".stage") : v.parentElement;
  if(!st) return;
  if(!failed && v.videoWidth > 0 && v.videoHeight > 0){
    st.style.aspectRatio = v.videoWidth + " / " + v.videoHeight;
  }
}
function snapVideos(){
  const m = {};
  document.querySelectorAll("#grid video, #finalbar video").forEach(v => {
    if(v.currentTime > 0) m[v.getAttribute("src")] = {t: v.currentTime, paused: v.paused};
  });
  return m;
}
function restoreVideos(m){
  document.querySelectorAll("#grid video, #finalbar video").forEach(v => {
    const st = m[v.getAttribute("src")];
    if(!st) return;
    const go = () => {
      try{ v.currentTime = st.t; }catch(e){}
      if(!st.paused){ const pr = v.play(); if(pr && pr.catch) pr.catch(()=>{}); }
      v.removeEventListener("loadedmetadata", go);
    };
    if(v.readyState >= 1) go();
    else v.addEventListener("loadedmetadata", go);
  });
}
/* 含 video 的容器一律走这里：播放中拒绝重建；必须重建时保住进度。
   force = 用户主动操作（勾选/重跑/合并），此时允许重建但同样要恢复进度。 */
function rebuildSafe(id, html, force){
  const box = $(id);
  if(!box) return false;
  if(anyPlaying() && !force) return false;
  const snap = snapVideos();
  box.innerHTML = html;
  restoreVideos(snap);
  return true;
}
function anyPlaying(){
  const vs = document.querySelectorAll("#grid video, #finalbar video");
  for(const v of vs){ if(!v.paused && v.currentTime > 0) return true; }
  return false;
}
function gridSig(shots){
  return (shots||[]).map(s =>
    s.id + "=" + ((s.versions||[]).map(v =>
      v.vid + ":" + v.status + ":" + (v.file||"") + ":" + (v.costCoin||0)
      + ":" + ((v.qc && v.qc.verdict) || "-")).join(","))
    + "@" + (s.selectedVersion||"") + "#p" + picked.findIndex(x => x.shotId === s.id)
  ).join("|");
}
function renderFinal(mg, force){
  const box = $("finalbar");
  if(!box) return;
  const hist = mg.history || [];
  const last = hist.length ? hist[hist.length-1] : null;
  const out = mg.output || (last ? last.file : "");
  let html = "";
  if(mg.status === "failed"){
    html = `<div class="finalbar"><div class="hd"><b>❌ 合并失败</b>
      <span class="sub" style="color:var(--err)">${esc(mg.error||"未知错误")}</span></div></div>`;
  }else if(mg.status === "running"){
    html = `<div class="finalbar"><div class="hd"><b>⏳ 正在合并…</b>
      <span class="sub">合并通常在几秒内完成</span></div></div>`;
  }else if(!out){
    html = "";
  }else{
  const url = mediaURL(S.episode, out);
  const name = String(out).split("/").pop();
  const cnt = (mg.order||[]).length || (last ? last.n : 0);
  html = `<div class="finalbar">
    <div class="hd"><b>🎬 成片：${esc(name)}</b>
      <span class="pill ok">${cnt} 个镜头</span>
      ${hist.length > 1 ? `<span class="sub">历史 ${hist.length} 版，旧版都保留</span>` : ""}
      ${last && last.at ? `<span class="sub">${esc(last.at)}</span>` : ""}</div>
    <video controls preload="metadata" playsinline src="${url}" onerror="onFinalErr(this)"></video>
    <div class="frow">
      <a class="btn ghost sm" href="${url}" download="${esc(name)}">⬇ 下载成片</a>
      <button class="btn ghost sm" onclick="doMerge()">🎬 按当前勾选重新合并</button>
    </div>
  </div>`;
  }
  // 内容没变就完全不动 DOM；要动也先过 rebuildSafe（播放中不动、重建后恢复进度）
  if(html === LAST_FHTML && !force) return;
  if(rebuildSafe("finalbar", html, !!force)) LAST_FHTML = html;
}
function onFinalErr(v){
  const p = v.parentElement;
  if(p && !p.querySelector(".verr")){
    const d = document.createElement("div");
    d.className = "verr frow";
    d.style.color = "var(--err)";
    d.style.fontSize = "12.5px";
    d.textContent = "成片读不出来（文件位置和记录对不上）。点「按当前勾选重新合并」即可修复，不会重复扣费。";
    p.appendChild(d);
  }
}
function card(s){
  const vs = s.versions || [];
  const sel = s.selectedVersion && vs.some(v=>v.vid===s.selectedVersion)
    ? s.selectedVersion : (vs.length ? vs[vs.length-1].vid : "");
  const v = vs.find(x => x.vid === sel) || {};
  const idx = picked.findIndex(p => p.shotId === s.id);

  let stage;
  if(v.status === "done" && v.file){
    stage = `<video controls preload="metadata" playsinline src="${mediaURL(S.episode, v.file)}" onloadedmetadata="fitStage(this)" onerror="fitStage(this,1)"></video>`;
  }else if(v.status === "failed" || v.status === "blocked"){
    stage = `<div class="errbox"><div class="ico">❌</div><div class="t">这条生成失败了</div>
      <div class="m">${esc(v.error || "未知错误")}</div></div>`;
  }else if(v.status){
    stage = `<div class="shimmer"></div><div class="ph"><div class="spin"></div>
      <div><b>正在生成…</b></div><div>${esc(v.progress || "排队中")}</div>
      <div class="sub">单条通常 5-10 分钟，可以先忙别的</div></div>`;
  }else{
    stage = `<div class="ph"><div style="font-size:26px">🎬</div><div>还没开始生成</div>
      <div class="sub">点卡片下方「▶ 单独生成这镜」，或右下角「开始生成」跑全部</div></div>`;
  }

  const vers = vs.length ? vs.map(x => {
    const st = x.status === "done" ? "done" : (["queued","submitted","running"].includes(x.status) ? "run" : "err");
    // 自检可疑的版本在芯片上就打标 —— 让人在"选它去合并"之前就看得见
    const qcMark = (x.status === "done" && x.qc && x.qc.verdict !== "ok")
      ? `<span class="qcw" title="${esc((x.qc.reasons||[]).join('；'))}">⚠</span>` : "";
    return `<span class="vchip ${st}${x.vid===sel?" on":""}" onclick="pickVer('${s.id}','${x.vid}')">
      <span class="sd"></span>${esc(x.vid)}${qcMark}</span>`;
  }).join("") : `<span class="sub" style="font-size:11.5px">暂无版本</span>`;

  // 「查看全部文案」用：卡片上只露 2 行，这里给真实字数（去掉空白与换行）
  const lineFull = String(s.line || "");
  const lineChars = lineFull.replace(/\s+/g, "").length;

  const meta = [];
  if(v.status === "done"){
    if(v.costTimeSec) meta.push("耗时 " + Math.round(v.costTimeSec/60) + " 分");
    if(v.costCoin) meta.push(v.costCoin + " 币");
    if(v.createdAt) meta.push(v.createdAt.split(" ")[1] || v.createdAt);
  }

  // 按钮区：**一个按钮**，文案随状态自适应（后端都走 /api/rerun：给这一镜 enqueue 一个新版本）：
  //   还没生成过 → 「▶ 单独生成这镜」（给它挂「再跑一版」是错词，客户会以为点不动）
  //   已有版本   → 「↻ 再跑一版（vN）」（旧版本永不覆盖，随时点回去看）
  // 🔴 2026-09-18 收掉冗余：改之前「已有版本」的卡片上同时挂着两个按钮 ——
  //    「↻ 重新生成这条」＋「＋ 单独生成一版」，可它们的 onclick 落到的是
  //    **同一个接口、参数逐字相同**（本文件里两处 `api("/api/rerun", {...})`）。
  //    客户实测会直接问「这两个有什么区别」。既然没有区别，就不该摆两个。
  const pReady = String(s.promptSource || "").indexOf("agent 手写") === 0;
  const instN = String(S.instanceType || "plus").toUpperCase();
  const inflight = vs.some(x => ["queued","submitted","running"].includes(x.status));
  const genTip = !pReady
    ? "这一镜的提示词还没写好，提交会被闸拦下 —— 先让助手补写提示词"
    : (inflight ? "这一镜已有任务在跑，可以等它出片，也可以再提一版" : `提交这一镜，档位 ${instN}，只花这一条的钱`);
  const off = (busy || !pReady) ? "disabled" : "";
  const acts = vs.length
    ? `<button class="btn ghost sm" onclick="rerun('${s.id}')" ${off}
         title="${esc(genTip)}">↻ 再跑一版（v${vs.length + 1}）</button>`
    : `<button class="btn sm" onclick="rerun('${s.id}')" ${off}
         title="${esc(genTip)}">▶ 单独生成这镜</button>`;

  // 出片后抽帧自检（防烧入字幕 / 防背景漂移）—— 后台每段落盘即自动跑，
  // 结果落在 queue.json 的 task.qc，这里只做展示。可疑的必须让人看见，
  // 否则会像 2026-09-18 那样：字幕和背景漂移都溜到用户眼前才发现。
  const qc = v.qc || null;
  const qcHtml = (v.status === "done" && qc)
    ? (qc.verdict === "ok"
        ? `<div class="qc ok">✓ 抽帧自检通过 · 字幕带稳定、背景与形象照一致</div>`
        : `<div class="qc bad">⚠ 抽帧自检可疑 — ${esc((qc.reasons||[]).join("；"))}</div>`)
    : "";

  return `<div class="card ${idx>=0?"picked":""} ${(v.status==="failed"||v.status==="blocked")?"failed":""}">
    ${v.status === "done" ? `<div class="pick ${idx>=0?"on":""}" onclick="togglePick('${s.id}')">${idx>=0?idx+1:""}</div>` : ""}
    <div class="dur">${(s.durationSec||0).toFixed(1)}s</div>
    ${v.instanceType === "ultra" ? `<div class="badge ultra">⚡ULTRA</div>` : ""}
    <div class="stage">${stage}</div>
    <div class="body">
      <div class="title">${esc(s.label || s.id)} <span class="n">${esc(s.id)} · ${s.syllables||0} 音节</span>
          ${String(s.promptSource||"").indexOf("agent 手写") === 0
            ? `<span class="n promptok" onclick="copyPrompt('${s.id}')"
                 title="点击复制这一镜的提示词（提交时实际用的那份，引号已剥）">✍ 提示词就绪 <b class="cpi">⧉</b></span>`
            : `<span class="n" style="color:var(--warn)">⚠ 提示词未写</span>`}</div>
      <div class="line">${esc(s.line || "")}</div>
      <div class="moreline">
        <span class="more" onclick="viewLine('${s.id}')">查看全部文案</span>
        <span class="wc">共 ${lineChars} 字</span>
      </div>
      <div class="spacer2"></div>
      <div class="vers">${vers}</div>
      ${meta.length ? `<div class="meta">${meta.map(esc).join("")}</div>` : ""}
      ${qcHtml}
      <div class="acts">${acts}</div>
    </div>
  </div>`;
}

function renderChips(){
  const shots = S.shots || [];
  if(!picked.length){
    $("chips").innerHTML = `<span class="empty">勾选卡片左上角圆点来选择要合并的片段，勾选顺序就是成片顺序</span>`;
    return;
  }
  $("chips").innerHTML = picked.map((p, i) => {
    const s = shots.find(x => x.id === p.shotId) || {};
    const n = (s.versions||[]).length;
    return `<span class="ochip"><span class="num">${i+1}</span>${esc(s.label||p.shotId)}
      <span class="sub" style="font-size:11px">${esc(p.vid)}</span>
      <span class="mv" onclick="movePick(${i},-1)" title="往前">▲</span>
      <span class="mv" onclick="movePick(${i},1)" title="往后">▼</span>
      <span class="mv" onclick="togglePick('${p.shotId}')" title="移除">✕</span></span>`;
  }).join("");
}

function renderHist(){
  const items = (HIST||[]).map(h => `
    <div class="hitem ${h.episode===S.episode?"cur":""}" onclick="switchEpisode('${esc(h.episode)}')">
      <div class="hn">${esc(h.episode)}
        <span class="del" onclick="event.stopPropagation();delEpisode('${esc(h.episode)}')">删除</span></div>
      <div class="hm"><span>${h.shotCount||0} 镜</span><span>${h.doneCount||0} 已成片</span>
        <span>${esc(h.createdAt||"")}</span></div>
    </div>`).join("");
  // 被移出历史的期：只报个数 + 怎么找回，不再堆列表（抽屉要留给历史列表）
  const foot = HIDDEN.length
    ? `<div class="empty" style="margin-top:8px;line-height:1.7">另有 <b>${HIDDEN.length}</b> 期被移出历史（片段还在硬盘上）。<br>想找回，跟助手说一句「把 xxx 找回来」即可。</div>`
    : "";
  $("hist").innerHTML = (items || `<div class="empty">还没有历史记录</div>`) + foot;
}

/* ---------------- 交互 ---------------- */
function togglePick(shotId){
  const i = picked.findIndex(p => p.shotId === shotId);
  if(i >= 0){ picked.splice(i,1); }
  else{
    const s = (S.shots||[]).find(x => x.id === shotId);
    const vs = (s.versions||[]).filter(v => v.status === "done");
    if(!vs.length){ toast("这条还没生成好，不能选", "err"); return; }
    const chosen = vs.some(v => v.vid === s.selectedVersion) ? s.selectedVersion : vs[vs.length-1].vid;
    picked.push({shotId, vid: chosen});
    if(!picked.some(p=>p.shotId===s.id)) return;
  }
  render(true);
}
function movePick(i, d){
  const j = i + d;
  if(j < 0 || j >= picked.length) return;
  [picked[i], picked[j]] = [picked[j], picked[i]];
  renderChips(); render(true);
}
function pickVer(shotId, vid){
  const s = (S.shots||[]).find(x => x.id === shotId);
  if(s) s.selectedVersion = vid;
  const p = picked.find(x => x.shotId === shotId);
  if(p) p.vid = vid;
  render(true);
}
async function switchEpisode(ep){
  if(ep === cur) { closeDrawer(); return; }
  cur = ep;
  picked = [];
  closeDrawer();
  await refresh();
}
function openDrawer(){ renderHist(); $("mask").classList.add("on"); $("drawer").classList.add("on"); }
function closeDrawer(){ $("mask").classList.remove("on"); $("drawer").classList.remove("on"); }

async function submitAll(){
  const stage = S.stage || "tts";
  const T = S.tts || {};
  const inst = S.instanceType || "plus";

  // ① 语音阶段：clone=去跑语音克隆；direct=本地读取上传的语音并出切割方案
  if(stage === "tts"){
    const vmd = (S.voiceMode || "clone") === "direct";
    if(["submitted","running","preparing"].includes(T.status || "")){
      toast(vmd ? "正在读取语音，等它跑完" : "语音正在生成中，等它跑完", "err"); return;
    }
    if(vmd){
      const SP = S.speech || {};
      if(!await ask({title:"开始切割", ok:"✂ 开始切割",
        body:`直接用<b>你上传的这段语音</b>来切段 —— <b>不走语音克隆、不花钱</b>。<br><br>
              ${SP.textSource === "user" ? "文字用<b>你给的那份文案</b>。"
                : "没给文案，会先用本机把语音<b>听写成文字</b>（第一次可能要装一次识别环境，稍等）。"}
              <br>切完会先出<b>切割方案</b>让你逐段核对，<b>不会直接开跑视频</b>。`})) return;
    } else {
      const n = (S.script || "").length;
      if(!await ask({title:"生成语音", ok:"🎙 开始生成语音",
        body:`会用你给的<b>音色样本</b>把这一整段文案念出来（AI 语音克隆）。<br><br>
              文案 <b>${n}</b> 字。生成完会先出<b>切割方案</b>让你确认，<b>不会直接开跑视频</b>。`})) return;
    }
    busy = true; render();
    try{
      const j = await api("/api/submit", {ep: cur, instanceType: inst});
      toast(j.hint || (vmd ? "正在读取语音…" : "语音克隆已提交"), "ok");
      setTimeout(()=>{ busy = false; refresh(); }, 1200);
    }catch(e){ busy = false; render(true); toast("提交失败：" + e.message, "err"); }
    return;
  }

  // ② 切割待确认：这里必须人点，不能自动跳过
  if(stage === "cuts"){
    toast("先在下面的切割方案里点「确认切割」", "err");
    const el = $("phase"); if(el && el.scrollIntoView) el.scrollIntoView({behavior:"smooth", block:"center"});
    return;
  }

  // ③④ 首段验证 / 批量：走镜提交
  let shots = (S.shots||[]).filter(s => !(s.versions||[]).length);
  if(!shots.length){ toast("所有镜头都已经提交过了", "err"); return; }
  // 首段验证：**第 1 段还没跑**时，这次只提交第 1 段（服务端也是这个逻辑）。
  // 弹窗里的条数必须跟着走，否则会虚报花费 —— 用户最恨"说好的 1 段变成 10 段"。
  const fs = firstState(S.shots);
  const firstRound = (stage === "first" && !fs.started);
  if(firstRound) shots = shots.slice(0, 1);
  const cost = shots.reduce((a,s)=>a + Math.round((s.durationSec||10) * (inst==="ultra"?60:22)), 0);
  if(!await ask({title: firstRound ? "确认生成首段" : "确认开始生成",
    ok: firstRound ? "▶ 生成首段" : "▶ 开始生成",
    body: (firstRound
        ? `先只跑 <b>第 1 段</b>（<b>${inst.toUpperCase()}</b> 档）当探针，看完满意再跑剩余 ${Math.max(0, (S.shots||[]).length - 1)} 段。<br><br>`
        : `即将提交 <b>${shots.length}</b> 条镜头（<b>${inst.toUpperCase()}</b> 档）。<br><br>`)
      + `预计消耗约 <b>${cost}</b> 币，约合 <b>${(cost*0.004).toFixed(2)}</b> 元。`})) return;
  busy = true; render();
  try{
    const j = await api("/api/submit", {ep: cur, instanceType: inst});
    toast(j.hint || "已开始生成，可以关掉这个页面，后台会继续跑", "ok");
    setTimeout(()=>{ busy = false; refresh(); }, 1200);
  }catch(e){ busy = false; render(true); toast("提交失败：" + e.message, "err"); }
}

/* ---------------- 三道人机确认闸 ---------------- */
async function confirmCuts(){
  const CUT = (S.cuts||{}).plan || {};
  const segs = CUT.segments || [];
  if(!segs.length){ toast("还没有切割方案", "err"); return; }
  const list = segs.map(s => {
    const t = String(s.line || "");
    return `${esc(s.id)}　<b>${(+s.durationSec).toFixed(2)}s</b>　${esc(t.slice(0, 20))}${t.length > 20 ? "…" : ""}`;
  }).join("<br>");
  if(!await ask({title:"确认切割方案", ok:"✅ 确认切割方案",
    body:`按下面的方案切成 <b>${segs.length}</b> 段：
          <div style="max-height:230px;overflow:auto;font-size:12.5px;line-height:2;margin:10px 0;
                      padding:10px 12px;background:var(--panel2);border-radius:9px">${list}</div>
          确认后<b>不会立刻开始生成</b>：先等提示词写好，再点「▶ 生成首段」只跑第 1 段，
          满意再点「继续生成剩余」—— 这样最多只花 1 段的钱。`})) return;
  busy = true; render();
  try{
    const j = await api("/api/confirm_cuts", {ep: cur, instanceType: S.instanceType || "plus"});
    toast(`已切成 ${j.shots || segs.length} 段 —— 提示词就绪后点「▶ 生成首段」`, "ok");
    busy = false; refresh(true);
  }catch(e){ busy = false; render(true); toast("确认失败：" + e.message, "err"); }
}

async function replan(){
  if(!await ask({title:"重新切割", ok:"↻ 重新切割",
    body:`按<b>当前文案</b>重新算一次切割方案（音频不动）。<br><br>
          如果你改过文案，请先告诉助手新文案，再回来点这个。`})) return;
  busy = true; render();
  try{
    const j = await api("/api/replan", {ep: cur});
    toast(`已重新切成 ${j.segments} 段`, "ok");
    busy = false; refresh(true);
  }catch(e){ busy = false; render(true); toast("重新切割失败：" + e.message, "err"); }
}

async function continueRun(){
  const n = (S.shots||[]).length;
  if(!await ask({title:"继续生成剩余", ok:"▶ 继续",
    body:`把剩余的 <b>${Math.max(0, n-1)}</b> 段全部提交生成？<br><br>
          已经跑完 / 正在跑的片段<b>不会</b>重复提交。`})) return;
  busy = true; render();
  try{
    const j = await api("/api/continue", {ep: cur});
    toast(`已入队 ${(j.added||[]).length} 段`, "ok");
    busy = false; refresh(true);
  }catch(e){ busy = false; render(true); toast("提交失败：" + e.message, "err"); }
}

async function retryTts(){
  const vmd = (S.voiceMode || "clone") === "direct";
  if(vmd){
    if(!await ask({title:"重新读取语音", ok:"↻ 重新读取",
      body:`再读一次你上传的那段语音（重新听写并算切割方案）。<br><br>
            这一步<b>本地完成、不花钱</b>。上次的文字改动会被重算覆盖。`})) return;
  } else {
    if(!await ask({title:"重新生成语音", ok:"↻ 重新生成",
      body:`重新提交一次语音克隆？<br><br>会再消耗一次语音克隆的费用。`})) return;
  }
  busy = true; render();
  try{
    const j = await api("/api/submit", {ep: cur, instanceType: S.instanceType || "plus"});
    toast(j.hint || "已重新提交", "ok");
    busy = false; refresh(true);
  }catch(e){ busy = false; render(true); toast("失败：" + e.message, "err"); }
}

/* 复制到剪贴板：嵌入式预览面板里 navigator.clipboard 可能没权限，
   退回 textarea + execCommand —— 两条都失败才报错，不让按钮点了没反应。 */
async function copyText(t){
  try{ await navigator.clipboard.writeText(t); return true; }catch(e){}
  try{
    const ta = document.createElement("textarea");
    ta.value = t; ta.setAttribute("readonly", "");
    ta.style.position = "fixed"; ta.style.top = "-1000px"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    const okk = document.execCommand("copy");
    ta.remove();
    return !!okk;
  }catch(e){ return false; }
}

/* 「查看全部文案」：卡片上只露 2 行（文案带换行时更少），全文走这个弹窗，
   顺带给出字数 / 时长 / 语速 —— 客户改文案时能对得上。 */
async function viewLine(shotId){
  const s = (S.shots||[]).find(x => x.id === shotId) || {};
  const full = String(s.line || "");
  const chars = full.replace(/\s+/g, "").length;
  const dur = Number(s.durationSec || 0);
  const spd = dur > 0 ? (chars / dur).toFixed(2) : "—";
  const body = `
    <div class="lmeta">
      <span>共 <b>${chars}</b> 字</span>
      <span>时长 <b>${dur.toFixed(1)}s</b></span>
      <span>语速 <b>${spd}</b> 字/秒</span>
      <span>音节 <b>${s.syllables||0}</b></span>
      <span>已有 <b>${(s.versions||[]).length}</b> 版</span>
    </div>
    <div class="linefull">${esc(full || "（这一镜还没有文案）")}</div>`;
  const r = await ask({title: `${s.label || shotId} · 全部文案`, body,
                       wide: true, ok: "📋 复制全文", cancel: "关闭"});
  if(r){
    if(await copyText(full)) toast("文案已复制到剪贴板", "ok");
    else toast("复制失败，请在弹窗里手动选中", "err");
  }
}

/* 「✎ 改文字」（2026-09-23 新增）：成品语音模式的文字是**本地听写**出来的，
   同音字、中英混杂（B-roll → 必剪肉）一定会有错 —— 让客户在确认切割前当场改掉，
   比"截图发微信 → 助手改文件 → 重新切割"这条链路快得多。
   ⚠️ 只改文字：音频、时长、切点一个都不动（切点是按音频里的真实停顿定的）。
   改完这一镜的手写提示词会被后端清掉（`<d>` 必须与 line 逐字一致），需要助手重写。 */
async function editLine(segId){
  const CUT = (S.cuts||{}).plan || {};
  const seg = (CUT.segments||[]).find(x => x.id === segId) || {};
  const oldLine = String(seg.line || "");
  const dur = Number(seg.durationSec || 0);
  const chars = oldLine.replace(/\s+/g,"").length;
  const r = await ask({title: `${segId} · 改文字`, ok: "💾 保存", wide: true,
    body: `<div class="lmeta">
        <span>时长 <b>${dur.toFixed(2)}s</b></span>
        <span>当前 <b>${chars}</b> 字</span>
        <span>语速 <b>${dur > 0 ? (chars/dur).toFixed(2) : "—"}</b> 字/秒</span>
      </div>
      <textarea id="editLineBox" class="lineedit" spellcheck="false">${esc(oldLine)}</textarea>
      <div class="sub" style="margin-top:8px">只改文字，<b>不动音频、不动时长、不动切点</b>。
        保存后这一镜的提示词会作废，需要助手重新写一次。</div>`});
  if(!r) return;
  const box = document.getElementById("editLineBox");
  const val = box ? box.value.trim() : "";
  if(!val){ toast("文字不能是空的", "err"); return; }
  if(val === oldLine){ toast("没有改动", "info"); return; }
  busy = true; render();
  try{
    const j = await api("/api/setline", {ep: cur, segId, line: val});
    toast(`已改 ${segId}（${j.syllables||0} 音节）`
      + (j.promptCleared ? " · 提示词需重写" : ""), "ok");
    busy = false; refresh(true);
  }catch(e){ busy = false; render(true); toast("改文字失败：" + e.message, "err"); }
}

/* 「✍ 提示词就绪」点一下 = 把这一镜的提示词**直接复制走**（2026-09-18 用户要的）。
   复制的文本取后端 `promptText` —— 与提交时实际送进 node 95 的那份**逐字一致**
   （引号已剥、且**不会**回退成模板），所以拿去别处用不会再带出烧入字幕。
   两路复制都失败时才弹窗让人手动选中 —— 不让按钮点了没反应。 */
async function copyPrompt(shotId){
  const s = (S.shots||[]).find(x => x.id === shotId) || {};
  const txt = String(s.promptText || "");
  if(!txt){ toast("这一镜的提示词还没写好", "err"); return; }
  if(await copyText(txt)){ toast(`提示词已复制 · ${txt.length} 字符`, "ok"); return; }
  const body = `
    <div class="lmeta">
      <span>共 <b>${txt.length}</b> 字符</span>
      <span>浏览器拦了自动复制 —— 请手动选中复制</span>
    </div>
    <div class="linefull">${esc(txt)}</div>`;
  const r = await ask({title: `${s.label || shotId} · 提示词`, body,
                       wide: true, ok: "📋 再试一次", cancel: "关闭"});
  if(r && await copyText(txt)) toast("提示词已复制", "ok");
}

/* 重跑这一镜 —— 后端 /api/rerun：只把这一镜 enqueue 一个新版本，其他镜头一概不碰。
   首次生成和「再跑一版」共用这一个入口。
   🔴 2026-09-18 合并：改之前这里是 rerun() 和 genOne() 两个函数，可它们调的是
   同一个接口、参数逐字相同（`api("/api/rerun", {ep, shotId, instanceType})`），
   区别只在弹窗措辞 —— 客户看着卡片上两个按钮会问「有什么区别」。既然没有，就合成一个。 */
async function rerun(shotId){
  const s = (S.shots||[]).find(x => x.id === shotId);
  if(!s) return;
  const n = (s.versions||[]).length;
  const instN = String(S.instanceType || "plus").toUpperCase();
  const body = n
    ? `再给「<b>${esc(s.label||shotId)}</b>」跑一版 <b>v${n+1}</b>？<br><br>
       原来的 <b>v${n}</b> 不会被删掉，随时可以点回去看。<b>其他镜头不受影响</b>，只花这一条的钱。`
    : `现在单独提交「<b>${esc(s.label||shotId)}</b>」这一镜？<br><br>
       档位 <b>${instN}</b> · 时长 <b>${(s.durationSec||0).toFixed(1)}s</b> · 只花这一条的钱。<br>
       <b>其他镜头不受影响</b> —— 不想等「继续生成剩余」时就用这个。`;
  if(!await ask({title: n ? "再跑一版" : "单独生成这一镜",
                 ok: n ? "↻ 提交生成" : "▶ 提交生成", body})) return;
  busy = true; render();
  try{
    await api("/api/rerun", {ep: cur, shotId, instanceType: S.instanceType || "plus"});
    toast(n ? `已提交「${s.label||shotId}」v${n+1}，旧版本保留`
            : `已提交「${s.label||shotId}」，后台会自己跑`, "ok");
    setTimeout(()=>{ busy = false; refresh(); }, 1200);
  }catch(e){ busy = false; render(true); toast("提交失败：" + e.message, "err"); }
}

async function doMerge(){
  if(!picked.length){
    const old = (S.merge||{}).order || [];
    if(old.length){ picked = old.map(x => ({shotId:x.shotId, vid:x.vid})); renderChips(); }
    else { toast("先勾选要合并的镜头（卡片左上角圆点）", "err"); return; }
  }
  const shots = S.shots || [];
  const names = picked.map((p,i) => `${i+1}. ${esc((shots.find(s=>s.id===p.shotId)||{}).label || p.shotId)}（${esc(p.vid)}）`).join("<br>");
  if(!await ask({title:"合并成片", ok:"🎬 开始合并",
    body:`按下面的顺序合并成片：<br><br>${names}<br><br>合并后是一个完整视频，原片段也会保留。`
       + `<br><br><span class="n">每段尾巴上那截"说完话还在干瞪眼"的静音会自动裁掉`
       + `（只切静音，一个字不动）。</span>`})) return;
  busy = true; render();
  try{
    const j = await api("/api/merge", {ep: cur, order: picked});
    const saved = Number(j.trimSavedSec || 0);
    toast("合并完成：" + (j.output||"").split(/[\\/]/).pop()
          + (saved > 0 ? `（顺手裁掉 ${saved.toFixed(1)}s 尾部静音）` : ""), "ok");
    busy = false; refresh();
  }catch(e){ busy = false; render(true); toast("合并失败：" + e.message, "err"); }
}

/* ⛔ 本版已移除「音频用途」开关（setMode）。
   原因：音色在**语音克隆那一步**就定死了，出片阶段的音频永远是「克隆音轨切片 → 1:1 复用」，
   不存在「参考音色」分支。留着这个开关只会让人以为能切。
   服务端 /api/mode 也同步收紧了：传 voice_clone 一律返回 400。 */

async function setInst(i){
  try{
    await api("/api/instance", {ep: cur, instanceType: i});
    S.instanceType = i;
    toast(i === "ultra" ? "已切到 Ultra 档（更快，需会员）" : "已切到 Plus 档", "ok");
    refresh();
  }catch(e){ toast("切换失败：" + e.message, "err"); }
}
async function delEpisode(ep){
  if(!await ask({title:"从历史列表移出", ok:"移出历史", danger:true,
    body:`把「<b>${esc(ep)}</b>」从左侧历史列表里移出去？<br><br>下一步还会再问你一次：要不要连视频文件一起删。`})) return;
  const purge = await ask({title:"要不要连视频文件一起删？", ok:"连文件一起删", cancel:"只移出历史", danger:true,
    body:`<b>只移出历史</b>（推荐）= 视频还在硬盘上，占的空间不变，以后想找回只要跟助手说一句「把『${esc(ep)}』找回来」。<br><br><b>连文件一起删</b> = 连片段和成片一起删，硬盘空间会释放，删了拿不回来。`});
  try{
    await api("/api/delete", {ep, purge});
    toast(purge ? `已彻底删除「${ep}」（含视频文件，拿不回来了）` : `已把「${ep}」移出历史（视频保留在硬盘上，随时能找回）`, "ok");
    if(ep === cur){ picked = []; cur = ""; }
    await refreshHistory(); await refresh();
  }catch(e){ toast("删除失败：" + e.message, "err"); }
}

/* ---------------- 启动 ---------------- */
renderHist();
refresh();
let pollTick = 0;
setInterval(()=>{
  if(busy) return;
  // 有视频在播/暂停停留：把刷新从 5s 拉长到 20s，别去打扰播放
  if(anyPlaying()){ pollTick++; if(pollTick % 4 !== 0) return; }
  refresh();
}, 5000);
setInterval(refreshHistory, 15000);
</script>
</body>
</html>
"""


def setup_page(clients: str = "") -> str:
    """空态：clients/ 下还没有任何客户档案时打开的引导页。

    为什么要有这一页：客户第一次拿到技能包、双击 `启动看板.bat` 时，
    后端如果直接退出，客户只会看到黑窗口一闪 —— 完全不知道发生了什么。
    所以这里把「下一步该干什么」直接写在浏览器里。
    """
    c = clients or ""
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>数字人成片台 · 还没建客户</title>
<style>
:root{{--bg:#0e1014;--panel:#171a20;--panel2:#1e222a;--line:#2a2f3a;--txt:#e8ebf0;
--dim:#8b93a3;--dim2:#5f6776;--accent:#ff8a3d;--accent2:#ffb37a;--ok:#35c98a;--warn:#f5b544}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:var(--bg);color:var(--txt);min-height:100vh;padding:52px 24px 64px;
font:14px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
-webkit-font-smoothing:antialiased}}
.wrap{{max-width:660px;margin:0 auto}}
.brand{{display:flex;align-items:center;gap:10px;color:var(--dim);font-size:12.5px;letter-spacing:.6px;
text-transform:uppercase;margin-bottom:22px}}
.dot{{width:9px;height:9px;border-radius:50%;background:var(--warn);box-shadow:0 0 0 4px rgba(245,181,68,.14)}}
h1{{font-size:25px;font-weight:660;letter-spacing:-.3px}}
h1 .em{{color:var(--accent2)}}
.sub{{color:var(--dim);margin-top:9px;font-size:13.5px}}
.hint{{background:rgba(245,181,68,.08);border:1px solid rgba(245,181,68,.32);color:#ffdca0;
padding:14px 17px;border-radius:13px;margin:24px 0 26px;font-size:13.5px;line-height:1.65}}
.hint b{{color:#fff;font-weight:640}}
ol{{list-style:none;counter-reset:s}}
ol li{{counter-increment:s;position:relative;padding:15px 18px 15px 56px;background:var(--panel);
border:1px solid var(--line);border-radius:13px;margin-bottom:11px}}
ol li::before{{content:counter(s);position:absolute;left:16px;top:15px;width:25px;height:25px;
border-radius:50%;background:rgba(255,138,61,.13);border:1px solid rgba(255,138,61,.4);
color:var(--accent2);font-size:12.5px;font-weight:660;display:flex;align-items:center;justify-content:center}}
li .t{{font-weight:600;margin-bottom:3px}}
li .d{{color:var(--dim);font-size:13px}}
.q{{display:inline-block;background:var(--panel2);border:1px solid var(--line);border-radius:7px;
padding:1px 8px;color:var(--accent2);font-size:12.5px}}
.cmd{{margin-top:26px;border-top:1px dashed var(--line);padding-top:20px}}
.cmd .k{{color:var(--dim2);font-size:12px;margin-bottom:8px}}
code{{display:block;background:var(--panel2);border:1px solid var(--line);border-radius:10px;
padding:11px 14px;color:var(--accent2);font:12.5px/1.6 ui-monospace,Consolas,monospace;
overflow-x:auto;white-space:pre}}
.foot{{margin-top:26px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
.btn{{background:var(--accent);color:#20130a;border:none;border-radius:10px;padding:10px 20px;
font-size:13.5px;font-weight:620;cursor:pointer;font-family:inherit}}
.btn:hover{{filter:brightness(1.08)}}
.path{{color:var(--dim2);font-size:12px;word-break:break-all;margin-top:16px;line-height:1.7}}
</style></head><body><div class="wrap">
<div class="brand"><span class="dot"></span>数字人成片台</div>
<h1>还差一步：<span class="em">先建客户档案</span></h1>
<div class="sub">这台上还没有任何客户，所以看板暂时是空的。建好客户，这一页就会自动变成完整的成片看板。</div>

<div class="hint"><b>不用担心，你只需要在 WorkBuddy 里说两句话。</b><br>
建客户、排分镜、提交渲染、把片子落回看板，都是自动的 —— 这一页只需要你告诉我要给谁做。</div>

<ol>
  <li><div class="t">先要一个「测试 Key」（第一次用必做）</div>
      <div class="d">在这里说一句「<span class="q">我要测试 Key</span>」—— 我会给你一个<b>NORCY提供的测试 Key</b>，
      不用去任何网站注册申请。拿到后<b>先充 10 元额度</b>再开跑（提交渲染要扣费，余额不足会直接失败）。<br>
      <b>测试满意、能用在你自己生产上之后</b>，再找NORCY安排<b>付费独立部署</b>（独立接口）。</div></li>
  <li><div class="t">在 WorkBuddy 对话框里说：</div>
      <div class="d">「<span class="q">帮我建客户：客户名字</span>」—— 比如「帮我建客户：启元科技」。</div></li>
  <li><div class="t">把素材发给我</div>
      <div class="d">① 主播形象图 1 张（正面、清晰、半身以上；<b>背景会进画面</b>，挑一张你愿意一直待在里面的）<br>
      ② 音色样本 1 段（10~20 秒干净人声；只取前 12 秒，给长了没用）</div></li>
  <li><div class="t">说一句：「这期的口播词是……」</div>
      <div class="d">贴上文案，我会按 15 秒上限排好分镜、算好时长，然后这一页就会变成看板，片子生成完自动落进来。</div></li>
</ol>

<div class="cmd">
  <div class="k">如果你习惯敲命令，也可以直接建（命令行方式）：</div>
  <code>python tools/new_episode.py --client 客户名字 --init</code>
</div>

<div class="foot">
  <button class="btn" onclick="location.reload()">建好了，刷新看看</button>
  <span style="color:var(--dim);font-size:12.5px">建完客户后点这里即可</span>
</div>

<div class="path">客户目录：{c}</div>
</div></body></html>"""


def render(boot: dict) -> str:
    """boot = {state, account, config, history, currentEpisode, setup}"""
    if (boot.get("setup") or {}).get("needed"):
        return setup_page((boot.get("setup") or {}).get("clientsDir") or "")
    payload = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("__BOOT_JSON__", payload)


def offline_page(state: dict, reason: str = "") -> str:
    """后台没跑时的兜底静态页（直接双击 board.html 打开也能看到最后状态）"""
    shots = state.get("shots") or []
    rows = []
    for s in shots:
        vs = s.get("versions") or []
        v = next((x for x in vs if x.get("vid") == s.get("selectedVersion")), vs[-1] if vs else {})
        st = {"done": "✅ 已生成", "failed": "❌ 失败", "blocked": "⛔ 已暂停"}.get(
            v.get("status"), "⏳ " + str(v.get("status") or "未提交"))
        rows.append(f"<tr><td>{s.get('label') or s.get('id')}</td>"
                    f"<td>{float(s.get('durationSec') or 0):.1f}s</td><td>{st}</td>"
                    f"<td style='max-width:520px'>{s.get('line') or ''}</td></tr>")
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>成片台（离线快照）</title><style>
body{{background:#0e1014;color:#e8ebf0;font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;padding:32px 26px;max-width:1000px;margin:0 auto}}
h1{{font-size:19px;margin-bottom:6px}} .w{{background:rgba(245,181,68,.1);border:1px solid rgba(245,181,68,.4);color:#ffdca0;padding:13px 16px;border-radius:12px;margin:16px 0;line-height:1.6}}
table{{width:100%;border-collapse:collapse;margin-top:16px}}
th,td{{text-align:left;padding:9px 12px;border-bottom:1px solid #2a2f3a;font-size:13px}}
th{{color:#8b93a3;font-weight:500}} code{{background:#1e222a;padding:2px 7px;border-radius:6px;color:#ffb37a}}
</style></head><body>
<h1>数字人成片台 · 离线快照</h1>
<div class="sub" style="color:#8b93a3">期：{state.get('episode') or '—'} · 最后更新 {state.get('heartbeat') or '—'}</div>
<div class="w"><b>这是静态快照，按钮点不动。</b><br>
{('原因：' + reason + '<br>') if reason else ''}
要恢复完整功能（预览 / 重新生成 / 合并），双击技能目录里的 <b>启动看板.bat</b>，
然后在浏览器打开 <code>http://127.0.0.1:8787</code>。</div>
<table><tr><th>镜头</th><th>时长</th><th>状态</th><th>口播</th></tr>{''.join(rows) or '<tr><td colspan="4">暂无数据</td></tr>'}</table>
</body></html>"""
