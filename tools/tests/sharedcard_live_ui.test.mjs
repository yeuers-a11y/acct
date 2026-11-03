import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import {fileURLToPath} from 'node:url';
import { chromium } from 'playwright';

const root=path.resolve(fileURLToPath(new URL('../..',import.meta.url)));
const model=JSON.parse(fs.readFileSync(path.join(root,'.run/sharedcard-redesign/model.json'),'utf8'));
model.groups=[];model.history=[];model.can_write_books=model.books.map(b=>b.id);
model.entries.forEach(e=>e.reference_ok=true);
let groups=[], posts=0, modelReads=0;
const server=http.createServer(async(req,res)=>{
  const send=(body,type='application/json')=>{res.setHeader('Content-Type',type);res.end(typeof body==='string'?body:JSON.stringify(body));};
  if(req.url==='/model'){modelReads++;return send({...model,groups,history:groups.map(g=>({...g,active:true}))});}
  if(req.url==='/api/confirm'){
    const chunks=[];for await(const chunk of req)chunks.push(chunk);
    const p=JSON.parse(Buffer.concat(chunks));posts++;
    const group={id:-posts,root_id:-posts,key:'k'+posts,book_id:p.entry_snapshot[0].book_id,bank:p.bank,entries:p.entries,
      bank_snapshot:p.bank_snapshot,entry_snapshot:p.entry_snapshot,amount_cents:p.bank_snapshot.reduce((n,t)=>n+t.amount_cents,0),
      direction:'IN',created_at:'2026-10-31T00:00:00Z',stale:false,active:true};
    groups.push(group);
    // 服务器把这一组原样交回页面 —— 页面靠它打补丁，不再重拉整个工作台。
    return send({ok:true,id:group.id,group});
  }
  if(req.url==='/api/revoke'){
    const revoked=groups.length?groups[groups.length-1]:null;groups=[];
    return send({ok:true,group:revoked?{...revoked,active:false}:null});
  }
  if(req.url==='/plugin.js')return send(fs.readFileSync(path.join(root,'plugins/com.cwq.sharedcard/frontend/index.js'),'utf8'),'text/javascript');
  if(req.url==='/combo.js')return send(fs.readFileSync(path.join(root,'tools/sharedcard-period-combobox.js'),'utf8'),'text/javascript');
  if(req.url==='/style.css')return send(fs.readFileSync(path.join(root,'plugins/com.cwq.sharedcard/frontend/style.css'),'utf8'),'text/css');
  send(`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/style.css"><div id="app"></div><script type="module">
    import {mountSharedCardTimeline} from '/plugin.js';
    const api={get:()=>fetch('/model').then(r=>r.json()),post:(_,p)=>fetch('/api/confirm',{method:'POST',body:JSON.stringify(p)}).then(r=>r.json()),delete:()=>fetch('/api/revoke').then(r=>r.json())};
    mountSharedCardTimeline(document.querySelector('#app'),await api.get(),{api},()=>{});
  </script>`,'text/html');
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const browser=await chromium.launch({headless:true}),page=await browser.newPage({viewport:{width:1440,height:1100}});
const errors=[];page.on('pageerror',e=>errors.push(e.message));
try{
  await page.goto(`http://127.0.0.1:${server.address().port}`);
  await page.locator('[data-bank-pick]').first().waitFor();
  assert.equal(await page.locator('[data-bank-pick]').count(),8);
  await page.locator('[data-bank-pick]').first().check();
  const bank=await page.locator('[data-bank-pick]:checked').getAttribute('data-bank-pick');
  const tx=model.transactions.find(t=>t.id===bank), entry=model.entries.find(e=>e.id===tx.candidate_entry_ids[0]);
  await page.locator(`[data-entry-pick="${entry.id}"]`).check();
  await page.locator('[data-action="confirm"]').click();
  // 「已保存的核对记录」单独成页：切过去看得到这一组。
  await page.locator('[data-tab="records"]').click();
  await page.getByRole('heading',{name:'已保存的核对记录'}).waitFor();
  await page.locator('[data-action="revoke"]').waitFor();assert.equal(posts,1);
  assert.equal(await page.locator('[aria-label="生效中的核对组"] .scv-group').count(),1);
  // 确认之后**不再重拉整个工作台** —— 那份 0.9 MB、一次往返一秒多。
  assert.equal(modelReads,1,'确认核对后又去拉了一遍工作台');
  // 工作台与资金脉络里不再塞这一块。
  await page.locator('[data-tab="work"]').click();
  assert.equal(await page.locator('[data-action="revoke"]').count(),0,'工作台里还有撤销按钮');
  await page.locator('[data-tab="flow"]').click();
  assert.equal(await page.locator('[data-action="revoke"]').count(),0,'资金脉络里还有撤销按钮');
  await page.locator('[data-tab="records"]').click();
  await page.reload();await page.locator('[data-tab="records"]').click();
  await page.locator('[data-action="revoke"]').waitFor();
  await page.locator('[data-action="revoke"]').click();await page.locator('[data-action="revoke"]').waitFor({state:'detached'});
  assert.equal(await page.locator('[aria-label="生效中的核对组"] .scv-group').count(),0);
  await page.locator('[data-tab="flow"]').click();
  await page.locator('[data-flow-view="ledger"]').click();
  const from=page.getByRole('combobox',{name:'账面资金线起期'});await from.focus();await from.fill('2026-01');await from.press('Enter');
  assert.equal(await page.locator('[data-field="lineFrom"]').inputValue(),'2026-01');
  await from.focus();await from.fill('没有此月份');assert(await page.getByText('没有匹配的选项',{exact:true}).isVisible());await from.press('Escape');
  assert.equal(await from.inputValue(),'2026-01');
  await page.locator('#shared-card-v2').screenshot({path:path.join(root,'.run/sharedcard-redesign/live-period-selector.png')});
  for(const width of [320,768,1440]){
    await page.setViewportSize({width,height:1100});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page overflow at '+width);
  }
  await page.setViewportSize({width:1440,height:1100});
  await page.evaluate(async()=>{
    const {enhanceSharedCardSelects}=await import('/combo.js');
    const root=document.querySelector('#shared-card-v2'),box=document.createElement('div'),select=document.createElement('select');
    select.className='scv-select';select.dataset.field='lineFrom';select.setAttribute('aria-label','长期月份测试');
    for(let n=0;n<240;n++){const o=document.createElement('option');o.value=o.textContent=`${2020+Math.floor(n/12)}-${String(n%12+1).padStart(2,'0')}`;select.append(o);}
    box.append(select);root.append(box);enhanceSharedCardSelects(root);
  });
  const long=page.getByRole('combobox',{name:'长期月份测试'});await long.focus();
  const options=page.locator('.scv-combobox-options:visible');
  assert.equal(await options.getByRole('option').count(),240);
  const box=await options.boundingBox();assert(box.height<=240.5,JSON.stringify(box));
  assert(await options.evaluate(el=>el.scrollHeight>el.clientHeight));
  await long.fill('2039-12');await page.getByRole('option',{name:'2039-12',exact:true}).click();
  assert.equal(await long.inputValue(),'2039-12');
  await long.focus();await long.press('Home');await long.press('Enter');assert.equal(await long.inputValue(),'2020-01');
  // —— 收支方向：银行支出（−）只能对上账面贷方（−）；借方（+）不是它的对应 ——
  // 造一条「金额相同、方向相反」的分录，复现「银行选 −5000、账面侧 +5000
  // 却提示同额」的情形。
  const mirror={...entry,id:entry.id+100000,direction:entry.direction==='DEBIT'?'CREDIT':'DEBIT',
    voucher_no:entry.voucher_no+'镜像'};
  model.entries.push(mirror);
  await page.reload();
  await page.locator('[data-tab="work"]').click();
  await page.locator(`[data-bank-pick="${tx.id}"]`).check();
  const sameRow=page.locator(`tr[data-entry="${entry.id}"]`),mirrorRow=page.locator(`tr[data-entry="${mirror.id}"]`);
  await sameRow.waitFor();await mirrorRow.waitFor();
  assert.equal(await sameRow.locator('span:text-is("与所选合计等额")').count(),1,'同向同额的分录没有标「与所选合计等额」');
  assert.equal(await mirrorRow.locator('span:text-is("等额但方向相反")').count(),1,'方向相反的同额分录没有标出来');
  assert.equal(await mirrorRow.locator('span:text-is("与所选合计等额")').count(),0,'方向相反却标成了「与所选合计等额」');
  // 动作条上的两侧合计要**带符号**：银行 −5,000 与账面 +5,000 的差额不是 0。
  const signed=(tx.direction==='IN'?1:-1)*tx.amount_cents;
  const shown=(signed/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  assert((await page.locator('.scv-actionbar').textContent()).includes(shown),'动作条上的银行侧合计没有带符号：'+shown);
  await page.locator(`[data-entry-pick="${mirror.id}"]`).check();
  assert((await page.locator('.scv-validation').textContent()).includes('同收付方向'),'方向相反却没有拦住');
  assert.deepEqual(errors,[]);
  console.log('PASS: live layout, confirm/reload/revoke, searchable periods, no-match/Escape, 240 months, bounded scroll, keyboard, 320/768/1440');
}finally{await browser.close();server.close();}
