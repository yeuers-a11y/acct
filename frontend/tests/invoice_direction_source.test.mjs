/**
 * 进项/销项**凭什么判出来的**（方向来源徽标）。
 *
 * **为什么要有这个徽标。**
 *
 * 方向判不出来时，系统现在会用「对方单位在本账套里的往来科目」反推：
 * 对方是客户（收入科目）就是我方卖出去的（销项），对方是供应商（费用
 * 科目）就是我方买进来的（进项）。这是**推断**，不是板上钉钉的事实 ——
 * 用户得一眼看见它不是按自家税号判的，判错了才改得动。
 *
 * 按税号、按名称判出来的不用标：那是确定的事实，标出来只是噪声。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 方向来源徽标 ==')

t('徽标挂在发票类型旁边', () => {
  const m = VIEW.match(/<el-form-item label="发票类型">[\s\S]*?<\/el-form-item>/)
  assert.ok(m, '找不到发票类型那一栏')
  assert.match(m[0], /directionSourceBadge\(row\)/)
  assert.match(m[0], /directionSourceText\(row\)/)
})

t('读的是后端给的 direction_source', () => {
  assert.match(VIEW, /row\?\.resolution\?\.direction_source/)
})

t('只有「按对方科目推断」与「沿用上次」才挂徽标', () => {
  // 按税号（TAX_ID）、按名称（NAME）、人工指定（MANUAL）都不挂 ——
  // 那三种是确定的事实，标出来只是噪声。
  //
  // 只看方向来源那张表：同一个文件里还有一张「结算科目来源」表，
  // 那张表里有 MANUAL 是另一回事。
  const m = VIEW.match(/const DIRECTION_SOURCE_TEXT = \{[\s\S]*?\}/)
  assert.ok(m, '找不到方向来源表')
  assert.match(m[0], /COUNTERPARTY: '科目推断'/)
  assert.match(m[0], /SAVED: '沿用上次'/)
  assert.doesNotMatch(m[0], /TAX_ID: '/)
  assert.doesNotMatch(m[0], /NAME: '/)
  assert.doesNotMatch(m[0], /MANUAL: '/)
})

t('徽标带一句说明，让人知道它不是按税号判的', () => {
  assert.match(VIEW, /directionSourceHint/)
  assert.match(VIEW, /:title="directionSourceHint\(row\)"/)
})

t('推断出来的方向用警示色（沿用上次用普通色）', () => {
  assert.match(VIEW, /directionSourceType/)
  assert.match(VIEW, /'SAVED' \? 'info' : 'warning'/)
})

console.log(`\n${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
