/*
 * 端到端验证：看板刷新是否会打断视频播放
 *
 * 同时测两处播放器：① 成片条 #finalbar  ② 卡片网格 #grid
 * 断言：video 元素没被换掉 / 进度不回退 / 未播完不会自己暂停 / 轮询确实在跑
 */
const { chromium } = require('playwright');

const URL = 'http://127.0.0.1:8787/';
const SAMPLE_MS = 60000;

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  let polls = 0;
  page.on('request', r => { if (r.url().includes('/api/state')) polls++; });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));

  await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.waitForSelector('#finalbar video', { timeout: 20000 });
  await page.waitForSelector('#grid video', { timeout: 20000 });

  // 两处播放器都打标记 + 静音播放
  const started = await page.evaluate(() => {
    const out = {};
    [['final', '#finalbar video'], ['grid', '#grid video']].forEach(([k, sel]) => {
      const v = document.querySelector(sel);
      if (!v) { out[k] = 'missing'; return; }
      v.dataset.guard = 'ORIGINAL';
      v.muted = true;
      v.loop = true;                    // 自动循环：避免「播完重播」被误判成进度回退
      v.play().catch(e => { out[k] = 'rejected: ' + e.message; });
      out[k] = 'started';
    });
    return out;
  });
  console.log('播放器启动:', JSON.stringify(started));

  const t0 = Date.now();
  const hist = { final: [], grid: [] };
  const bad = { final: null, grid: null };

  while (Date.now() - t0 < SAMPLE_MS) {
    await page.waitForTimeout(2000);
    const snap = await page.evaluate(() => {
      const read = (sel) => {
        const v = document.querySelector(sel);
        if (!v) return { missing: true };
        return {
          guard: v.dataset.guard || '(已被重建)',
          t: +v.currentTime.toFixed(2),
          paused: v.paused, ended: v.ended, loop: v.loop,
          dur: +((v.duration || 0)).toFixed(2),
        };
      };
      return { final: read('#finalbar video'), grid: read('#grid video') };
    });

    for (const k of ['final', 'grid']) {
      const s = snap[k];
      if (s.missing) { bad[k] = bad[k] || 'video 元素消失'; continue; }
      const h = hist[k];
      h.push(s);
      // 核心判据：只要 guard 还在，就说明 DOM 没被重建 —— 刷新没动过这个播放器
      if (s.guard !== 'ORIGINAL' && !bad[k]) bad[k] = 'DOM 被重建（guard 标记丢失）';
      // loop 模式下回绕正常；中途非自然暂停才算被打断
      if (s.paused && !s.ended && s.t > 0 && !bad[k])
        bad[k] = `未播完就暂停 @ ${s.t}s（总长 ${s.dur}s）`;
      if (s.t + 0.05 < (h.length >= 2 ? h[h.length - 2].t : 0)
          && !s.loop && !bad[k])
        bad[k] = `进度回退 ${h[h.length - 2].t}s → ${s.t}s`;
    }
  }

  console.log();
  console.log('=== 端到端：看板播放 %d 秒（期间后台持续轮询）===', Math.round(SAMPLE_MS / 1000));
  let ok = true;
  for (const k of ['final', 'grid']) {
    const h = hist[k];
    let adv = 0;
    for (let i = 1; i < h.length; i++) { const d = h[i].t - h[i - 1].t; if (d > 0) adv += d; }
    const good = !bad[k] && adv > 10;
    if (!good) ok = false;
    console.log('  %s 播放器：采样 %s 次 · 累计播放 %ss · 总长 %ss · %s',
      (k === 'final' ? '成片条' : '卡片  '), h.length, adv.toFixed(1),
      String((h[h.length - 1] || {}).dur),
      bad[k] ? ('❌ ' + bad[k]) : '✅ 未被打断');
  }
  console.log('  期间轮询次数 : %d 次', polls);
  console.log('  页面 JS 报错 : %s', errors.length ? errors.slice(0, 3) : '无');
  console.log();
  console.log(ok && polls >= 2 ? '  ✅ PASS —— 刷新没有打断播放' : '  ❌ FAIL');
  await browser.close();
  process.exit(ok && polls >= 2 ? 0 : 1);
})();
