/** 共享卡两个卡级导出的期间弹窗：账面明细账与整卡流水明细（2026-11-01）。
 *
 * 跑的是**构建产物**（plugins/com.cwq.sharedcard/frontend/index.js）——
 * 那一版走的是白名单渲染器 sharedCardSafeReplace：弹窗的标签或属性
 * 有一处不合规，整页就渲染不出来（后端用例看不见这个）。
 * 所以先跑一遍构建（幂等），测的永远是当前源码生成的那一版。
 *
 * 用法：node tools/tests/sharedcard_export_dialog.test.mjs
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const root = path.resolve(fileURLToPath(new URL('../..', import.meta.url)));
execFileSync('python3', [path.join(root, 'tools/build_sharedcard_plugin.py')], { cwd: root });

const model = {
  version: 2, captured_at: '2026-11-01T00:00:00Z',
  card: { id: 3, name: '测试卡', bank_name: '测试银行', last4: '0411', currency: 'CNY' },
  books: [{ id: 12, name: '甲账套' }, { id: 13, name: '乙账套' }],
  members: [{ book_id: 12, subject_code: '1001', subject_name: '库存现金' }],
  summary: { members: 1, transactions: 0 },
  months: [{ month: '2026-09', count: 3 }],
  transactions: [], entries: [],
  // 最新一份对账单声明的匹配月份是 2026-08 —— 后端默认导出的就是它。
  imports: [{ id: 1, filename: '九月对账单.xls', period_start: '2026-09-01', period_end: '2026-09-30',
    declared_match_months: '2026-08', raw_count: 10, new_count: 1, overlap_count: 0, new_ids: [], transaction_ids: [] }],
  ledger: { status: 'OK', months: ['2026-05', '2026-06', '2026-07', '2026-08', '2026-09'].map(month => ({ month, count: 3 })),
    bridges: [], issues: [], summary: {} },
  groups: [], history: [], can_write_books: [12],
};

const html = (data) => `<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/style.css"><div id="app"></div><script type="module">
    import {mountSharedCardTimeline} from '/plugin.js';
    window.__calls=[];
    const api={get:(url,params)=>{window.__calls.push({url,params});return Promise.resolve({content_base64:btoa('xlsx'),filename:'明细账.xlsx',notes:[]});}};
    mountSharedCardTimeline(document.querySelector('#app'),${data},{api},()=>{});
  </script>`;
const server = http.createServer((req, res) => {
  const send = (body, type = 'application/json') => { res.setHeader('Content-Type', type); res.end(typeof body === 'string' ? body : JSON.stringify(body)); };
  if (req.url === '/plugin.js') return send(fs.readFileSync(path.join(root, 'plugins/com.cwq.sharedcard/frontend/index.js'), 'utf8'), 'text/javascript');
  if (req.url === '/style.css') return send(fs.readFileSync(path.join(root, 'plugins/com.cwq.sharedcard/frontend/style.css'), 'utf8'), 'text/css');
  // /empty —— 一张还没有任何账面分录的卡。
  if (req.url === '/empty') return send(html(JSON.stringify({ ...model, ledger: { ...model.ledger, months: [] } })), 'text/html');
  send(html(JSON.stringify(model)), 'text/html');
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const errors = [];
page.on('pageerror', e => errors.push(e.message));
try {
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('[data-tab="members"]').click();
  // 两颗导出按钮必须并排；先补的「导出流水明细」在「导出账面明细账」左边。
  assert.deepEqual(await page.locator('.scv-toolbar button').allTextContents(),
    ['查看归属冲突', '导出流水明细', '导出账面明细账', '管理成员']);

  await page.locator('[data-action="flow-export-open"]').click();
  const flowDialog = page.getByRole('dialog', { name: '导出流水明细' });
  await flowDialog.waitFor();
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '导出流水明细');
  // 流水出口按银行月份选，默认当前月份，不拿账面月份凑。
  assert.equal(await page.locator('[data-field="exportFrom"]').inputValue(), '2026-09');
  assert.equal(await page.locator('[data-field="exportTo"]').inputValue(), '2026-09');
  await page.locator('[data-action="export-confirm"]').click();
  const flowCalls = (await page.evaluate(() => window.__calls))
    .filter(call => call.url.includes('flow-export'));
  assert.equal(flowCalls.length, 1, '没有发出流水导出请求');
  assert.equal(flowCalls[0].params.months, '2026-09', JSON.stringify(flowCalls[0].params));
  assert.equal(await page.getByRole('dialog').count(), 0, '流水导完弹窗还开着');

  await page.locator('[data-action="export-open"]').click();
  const dialog = page.getByRole('dialog', { name: '导出账面明细账' });
  await dialog.waitFor();
  // 焦点要落在弹窗里：不然键盘走不到那两个下拉。
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')), '导出账面明细账');
  // 默认那几个月 = 原来导出的那几个月（最新一份对账单声明的匹配月份）。
  assert.equal(await page.locator('[data-field="exportFrom"]').inputValue(), '2026-08');
  assert.equal(await page.locator('[data-field="exportTo"]').inputValue(), '2026-08');

  await page.locator('[data-field="exportFrom"]').selectOption('2026-05', { force: true });
  await page.locator('[data-field="exportTo"]').selectOption('2026-07', { force: true });
  await page.locator('[data-action="export-confirm"]').click();
  await page.waitForFunction(() => true);
  const calls = await page.evaluate(() => window.__calls);
  const exported = calls.filter(call => call.url.includes('ledger-export'));
  assert.equal(exported.length, 1, '没有发出导出请求');
  assert.equal(exported[0].params.months, '2026-05,2026-06,2026-07', JSON.stringify(exported[0].params));
  assert.equal(await page.getByRole('dialog').count(), 0, '导完弹窗还开着');

  // 起止颠倒：只提示，不发请求。
  await page.locator('[data-action="export-open"]').click();
  await page.locator('[data-field="exportFrom"]').selectOption('2026-09', { force: true });
  await page.locator('[data-field="exportTo"]').selectOption('2026-05', { force: true });
  await page.locator('[data-action="export-confirm"]').click();
  assert.equal((await page.evaluate(() => window.__calls)).filter(call => call.url.includes('ledger-export')).length, 1, '起止颠倒也导出了');
  assert((await page.locator('#scv-message').innerText()).includes('起始期间不能晚于截止期间'));
  assert.deepEqual(errors, []);

  // 一张还没有任何账面分录的卡：弹窗要说清为什么，不能给两个空下拉让人猜。
  const empty = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  await empty.goto(`http://127.0.0.1:${server.address().port}/empty`);
  await empty.locator('[data-tab="members"]').click();
  await empty.locator('[data-action="export-open"]').click();
  await empty.getByRole('dialog', { name: '导出账面明细账' }).waitFor();
  assert((await empty.getByRole('dialog').innerText()).includes('还没有账面期间可导出'));
  await empty.close();

  console.log(JSON.stringify({ passed: ['流水与账面导出并排', '流水出口按银行月份选并传 months', '账面期间在弹窗里选并把 months 传给后端', '起止颠倒不导出', '没有账面期间时说清为什么'], calls }, null, 2));
} finally {
  await browser.close();
  server.close();
}
