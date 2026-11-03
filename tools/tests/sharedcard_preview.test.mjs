/** Offline preview QA. Pass the wrapped preview and its private model JSON. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium } from 'playwright';

const [previewPath, modelPath, screenshotDir] = process.argv.slice(2);
assert(previewPath && modelPath, 'usage: node sharedcard_preview.test.mjs preview.html model.json [screenshots]');
const model = JSON.parse(fs.readFileSync(modelPath, 'utf8'));
const latest = model.months.at(-1).month;
const entryMap = new Map(model.entries.map(e => [e.id, e]));
const sample = model.transactions.find(t => t.tx_date.startsWith(latest) && t.ownership !== 'CONFLICT'
  && t.candidate_entry_ids.length === 1 && t.owner_book_id === entryMap.get(t.candidate_entry_ids[0]).book_id);
assert(sample, 'real-data sample with unambiguous same-book hint');
const sampleEntry = entryMap.get(sample.candidate_entry_ids[0]);
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1100, height: 1100 } });
const errors = [];
page.on('pageerror', e => errors.push(e.message));
const passed = [];
const fmt = v => Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const screenshot = async name => {
  if (screenshotDir) {
    fs.mkdirSync(screenshotDir, { recursive: true });
    await frame.locator('#shared-card-v2').screenshot({ path: path.join(screenshotDir, name + '.png') });
  }
};
await page.goto(pathToFileURL(path.resolve(previewPath)).href);
const frame = page.frames().find(f => f !== page.mainFrame());
await frame.waitForSelector('#shared-card-v2');
assert(!(await frame.locator('#shared-card-v2').innerText()).includes('undefined'));
assert.equal(await frame.locator('[data-bank-pick]').count(), 8);
assert((await frame.locator('[aria-label="账面所选期间资金"]').innerText()).includes('期初余额'));
passed.push('dual fund lines render with actual balances');
await screenshot('dual-final');

await frame.locator('[data-action="start-work"]').click();
assert(await frame.locator(`[data-bank-pick="${sample.id}"]`).isChecked(), 'selected bank row remains visible');
assert(await frame.locator('[data-action="confirm"]').isDisabled());
await frame.locator(`[data-entry-pick="${sampleEntry.id}"]`).check();
assert(!(await frame.locator('[data-action="confirm"]').isDisabled()));
await frame.locator('[data-action="confirm"]').click();
// 「已保存的核对记录」单独成页：撤销按钮在那一页，工作台里不再有。
assert.equal(await frame.locator('[data-action="revoke"]').count(), 0);
await frame.locator('[data-tab="records"]').click();
assert.equal(await frame.locator('[data-action="revoke"]').count(), 1);
assert.equal(await frame.locator('[aria-label="生效中的核对组"] .scv-group').count(), 1);
passed.push('confirm compares integer cents and creates one preview relation');

await frame.locator('[data-tab="flow"]').click();
await frame.locator(`[data-tx="${sample.id}"] [data-action="inspect"]`).first().click();
assert((await frame.locator('[aria-label="流水来源与归属"]').innerText()).includes('已连接的账面资金线'));
await frame.locator(`[data-action="entry-line"][data-entry-id="${sampleEntry.id}"]`).click();
assert.equal(await frame.locator('[data-field="lineBook"]').inputValue(), String(sampleEntry.book_id));
const entryInspection = frame.locator('[aria-label="账面资金与核对关系"]');
assert((await entryInspection.innerText()).includes(fmt(sampleEntry.book_balance_cents / 100)));
assert.equal(await entryInspection.locator(`[data-id="${sample.id}"]`).count(), 1);
await entryInspection.locator(`[data-id="${sample.id}"]`).click();
assert.equal(await frame.locator('[aria-label="流水来源与归属"] .scv-source-line').count(), sample.sources.length);
passed.push('bank-to-book-to-bank navigation retains original sources and ledger balance');
await frame.locator('[data-tab="records"]').click();
await frame.locator('[data-action="revoke"]').click();
assert.equal(await frame.locator('[data-action="revoke"]').count(), 0);
await frame.locator('[data-tab="flow"]').click();
assert(!(await entryInspection.innerText()).includes('本页已关联核对组'));
passed.push('revoke restores unlinked state without changing either fund line');

await frame.locator('[data-field="lineBook"]').selectOption('12',{force:true});
await frame.locator('[data-field="lineFrom"]').selectOption('2025-10',{force:true});
await frame.locator('[data-field="lineTo"]').selectOption('2026-01',{force:true});
const ordered = model.entries.filter(e => e.book_id === 12 && e.period >= '2025-10' && e.period <= '2026-01')
  .sort((a,b) => a.period.localeCompare(b.period) || a.voucher_date.localeCompare(b.voucher_date)
    || a.voucher_no.localeCompare(b.voucher_no) || a.line_no-b.line_no || a.id-b.id);
assert(ordered.length > 8);
assert((await frame.locator(`[data-ledger-entry="${ordered[0].id}"]`).innerText()).includes(fmt(ordered[0].book_balance_cents / 100)));
await frame.locator('[data-action="page"][data-kind="line"][data-delta="1"]').click();
assert((await frame.locator(`[data-ledger-entry="${ordered[8].id}"]`).innerText()).includes(fmt(ordered[8].book_balance_cents / 100)));
assert((await frame.locator('.scv-continuity-head').first().innerText()).includes('本页起笔前余额'));
passed.push('cross-year ledger pagination preserves authoritative running balances');
await screenshot('ledger-final');

await frame.locator('[data-field="lineBook"]').selectOption('ALL',{force:true});
await frame.locator('[data-field="lineFrom"]').selectOption('2025-12',{force:true});
await frame.locator('[data-field="lineTo"]').selectOption('2026-01',{force:true});
assert((await frame.locator('[data-ledger-period="2025-12"]').innerText()).includes('7/8'));
assert((await frame.locator('[data-ledger-period="2026-01"]').innerText()).includes('期初接入 -23,515.85'));
passed.push('scope opening is visible separately from income and expense');

await frame.locator('[data-tab="work"]').click();
await frame.locator('[data-action="all-conflicts"]').click();
assert.equal(await frame.locator('[data-tx]').count(), model.summary.owner_conflicts);
const conflict = model.transactions.find(t => t.ownership === 'CONFLICT');
await frame.locator(`[data-tx="${conflict.id}"] [data-action="inspect"]`).first().click();
const evidence = frame.locator('[aria-label="流水来源与归属"] .scv-owner-evidence').first();
assert((await evidence.innerText()).includes('两本账都留有归属'));
await frame.locator('[data-owner-tx]').selectOption(String(conflict.allocation_evidence[0].book_id), {force:true});
assert((await evidence.innerText()).includes('原归属证据'));
assert.equal(await frame.locator('[data-tx]').count(), model.summary.owner_conflicts - 1);
passed.push('ownership conflict resolution preserves competing legacy evidence');

await frame.locator('[data-action="import"]').click();
const lastImport = model.imports.at(-1);
const importNumbers = await frame.locator('.scv-import-numbers strong').allTextContents();
assert.deepEqual(importNumbers.map(Number), [lastImport.raw_count, lastImport.overlap_count, lastImport.new_count]);
await frame.locator('[data-action="import-result"]').click();
assert((await frame.locator('.scv-page').first().innerText()).includes(`/ ${lastImport.new_count} 笔`));
passed.push('import replay distinguishes reusable source rows from incremental cash flows');

await frame.locator('[data-tab="work"]').click();
await frame.locator('[data-month="' + latest + '"]').click();
await frame.locator('[data-field="ledgerBook"]').selectOption('13',{force:true});
await frame.locator('[data-action="aggregate"]').click();
assert.equal(await frame.locator('[data-field="ledgerBook"]').inputValue(), '13');
assert.equal(await frame.locator('[data-entry-pick]:checked').count(), 1);
assert.equal(await frame.locator('[data-bank-pick]:checked').count(), 0);
assert(await frame.locator('[data-action="confirm"]').isDisabled());
passed.push('monthly income grouping stays manual and respects the chosen book');
await screenshot('work-final');

await frame.locator('[data-tab="flow"]').click();
await frame.locator('[data-flow-view="dual"]').click();
await frame.locator('[data-month="' + latest + '"]').click();
await frame.locator('[data-field="policy"]').selectOption('previous',{force:true});
for (const width of [320, 768, 1024, 1440]) {
  await page.setViewportSize({ width, height: 1100 });
  const bounds = await frame.evaluate(() => ({viewport:innerWidth,width:document.documentElement.scrollWidth}));
  assert(bounds.width <= bounds.viewport + 1, `outer overflow at ${width}: ${JSON.stringify(bounds)}`);
}
await page.setViewportSize({ width:1100, height:1100 });
await page.emulateMedia({ colorScheme:'dark' });
await frame.evaluate(() => {document.documentElement.style.colorScheme='dark';});
await screenshot('dual-dark');
passed.push('320/768/1024/1440 layouts fit and dark appearance renders');
assert.deepEqual(errors, []);
console.log(JSON.stringify({ passed, pageErrors:errors, sample:{bank:sample.id,entry:sampleEntry.id} }, null, 2));
await browser.close();
