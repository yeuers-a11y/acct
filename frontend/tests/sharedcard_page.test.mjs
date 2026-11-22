/**
 * 共享卡对账页：匹配月份范围的判定逻辑。
 *
 * **它从前是插件前端**（plugins/com.cwq.sharedcard/frontend/index.js）：
 * 共享卡内化进宿主之后，页面搬进 src/sharedcard/page.js —— 用例跟着搬。
 *
 * **不再有「源码不在就跳过」那一条**：插件那阵子源码不入库，用例在干净
 * checkout 里整段跳过（覆盖等于零而 CI 全绿）。现在这份页面是宿主自己的
 * 源码，跟着构建走，缺了就是仓库坏了。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

const page = await import('../src/sharedcard/page.js')

test('月份标签：年补四位、月补两位', t => {
  const { monthLabel } = page
  assert.equal(monthLabel(2026, 8), '2026-08')
  assert.equal(monthLabel(2026, 12), '2026-12')
  // **前补零**：不补的话「2026-1」与「2026-01」是两种写法，排序与比较都会错。
  assert.equal(monthLabel(2026, 1), '2026-01')
  assert.equal(monthLabel(999, 3), '0999-03')
})

test('候选月份：前后各三个月，跨年也对得上', t => {
  const { monthChoices } = page
  assert.deepEqual(monthChoices('2026-09', 3), [
    '2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12',
  ])
  // **跨年**：12 月的前三个月是 9/10/11 月，次年的 1/2/3 月。
  assert.deepEqual(monthChoices('2026-12', 3), [
    '2026-09', '2026-10', '2026-11', '2026-12', '2027-01', '2027-02', '2027-03',
  ])
  // **跨年往前**：1 月的前三个月是上一年的 10/11/12 月。
  assert.deepEqual(monthChoices('2026-01', 3), [
    '2025-10', '2025-11', '2025-12', '2026-01', '2026-02', '2026-03', '2026-04',
  ])
  // 认不出来就别硬凑月份出来。
  assert.deepEqual(monthChoices('', 3), [])
})

test('勾选月份：勾上就加上，勾掉就减去', t => {
  const { toggleMonth } = page
  // 「9 月的对账单去对 8 月的账」—— 勾上 8 月。
  assert.deepEqual(toggleMonth(['2026-09'], '2026-08'), ['2026-08', '2026-09'])
  // 勾掉 9 月 → 只剩 8 月。
  assert.deepEqual(toggleMonth(['2026-08', '2026-09'], '2026-09'), ['2026-08'])
  // **减到一个不剩 = 回到默认**（跟着对账单自己的月份走），
  // 而不是「什么都不匹配」—— 用户要的是「对 8 月的账」，不是「谁都不对」。
  assert.deepEqual(toggleMonth(['2026-09'], '2026-09'), [])
})

test('勾选月份：结果始终按时间排序', t => {
  const { toggleMonth } = page
  // 「2026-10」排到「2026-09」前面 —— 字符串排序与时间排序在这里一致，
  // 但顺序乱了会让「现在按哪几个月对账」那句话读起来像乱码。
  assert.deepEqual(toggleMonth(['2026-10'], '2026-09'), ['2026-09', '2026-10'])
  assert.deepEqual(toggleMonth(['2026-08'], '2026-11'), ['2026-08', '2026-11'])
})

test('金额：千分位与差额符号', t => {
  const { money, diffClass } = page
  assert.equal(money('100007401.00'), '100,007,401.00')
  assert.equal(money('-1234.5'), '-1,234.5')
  assert.equal(money(''), '—')
  assert.equal(diffClass('-1.00'), 'sc-danger')
  assert.equal(diffClass('0.00'), 'sc-ok')
  assert.equal(diffClass('12.00'), 'sc-warn')
})

test('导出期间：起止之间的月份（闭区间）', t => {
  const { monthsInRange } = page
  const months = ['2026-07', '2026-08', '2026-09', '2026-10']
  // 「8 月到 9 月」含 9 月 —— 用户说的是这段，不是「到 9 月之前」。
  assert.deepEqual(monthsInRange(months, '2026-08', '2026-09'), ['2026-08', '2026-09'])
  // 只选一个月也是一段。
  assert.deepEqual(monthsInRange(months, '2026-09', '2026-09'), ['2026-09'])
  // 账套没有的那些月不在清单里 —— 不硬凑。
  assert.deepEqual(monthsInRange(['2026-09'], '2026-08', '2026-09'), ['2026-09'])
})

test('导出期间：没选出区间就是空', t => {
  const { monthsInRange } = page
  const months = ['2026-08', '2026-09']
  // 缺一头：用户还没选完 —— 不能拿半个区间去导。
  assert.deepEqual(monthsInRange(months, '', '2026-09'), [])
  assert.deepEqual(monthsInRange(months, '2026-08', ''), [])
  // 起止颠倒：宁可空着让人改，也不要导出一个反着的区间。
  assert.deepEqual(monthsInRange(months, '2026-09', '2026-08'), [])
})
