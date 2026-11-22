/**
 * 周期记账前端：科目选择与变量插入的判定逻辑。
 *
 * **它从前是插件前端**（``plugins/com.cwq.periodic/frontend/index.js``）：
 * 2026-11-22 内化进宿主之后，用例跟着搬到这里 —— 页面代码一行没改，改的只有
 * 「从哪儿 import」。硬失败不跳过：这份源码就在宿主里，缺了就是仓库坏了。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'

const page = await import('../src/periodic/page.js')

const SUBJECTS = [
  { code: '1001', name: '库存现金' },
  { code: '1002', name: '银行存款' },
  { code: '2202', name: '应付职工薪酬' },
  { code: '5401', name: '主营业务收入' },
]

test('科目筛选：编码与名称都能搜到，大小写不敏感', t => {
  const { matchSubjectList } = page
  assert.deepEqual(matchSubjectList(SUBJECTS, '1001').map(s => s.code), ['1001'])
  assert.deepEqual(matchSubjectList(SUBJECTS, '库存').map(s => s.code), ['1001'])
  assert.deepEqual(matchSubjectList(SUBJECTS, '100').map(s => s.code), ['1001', '1002'])
  // 搜不到就不该硬凑一个出来
  assert.deepEqual(matchSubjectList(SUBJECTS, '不存在'), [])
  // 空关键词列出全部
  assert.equal(matchSubjectList(SUBJECTS, '').length, 4)
})

test('科目筛选：搜不到也不截断，排在后面的科目照样选得上', t => {
  const many = Array.from({ length: 300 }, (_item, i) => ({
    code: String(1000 + i), name: '科目' + i,
  }))
  const { matchSubjectList } = page
  assert.equal(matchSubjectList(many, '').length, 300)
  assert.equal(matchSubjectList(many, '1299').length, 1)
  assert.equal(matchSubjectList(many, '1299')[0].code, '1299')
})

test('完整编码、完整「编码 名称」都认得', t => {
  const { exactSubjectCode } = page
  assert.equal(exactSubjectCode(SUBJECTS, '1001'), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, '1001 库存现金'), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, ' 1001 '), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, '10011'), null)
  assert.equal(exactSubjectCode(SUBJECTS, ''), null)
})

test('回车选中：敲完整编码直接选它', t => {
  const { chooseSubjectCode } = page
  // 用户报的场景：敲 1001 回车就选中，不必再点下拉
  assert.equal(chooseSubjectCode(SUBJECTS, '1001', 0), '1001')
  // 即使高亮在别处，完整编码优先 —— 那是用户明确敲出来的
  assert.equal(chooseSubjectCode(SUBJECTS, '1002', 3), '1002')
})

test('回车选中：没有完整编码时选高亮的那一条', t => {
  const { chooseSubjectCode } = page
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 0), '1001')
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 1), '1002')
  // 高亮越界时落在最后一条，不越界
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 99), '1002')
  assert.equal(chooseSubjectCode(SUBJECTS, '100', -3), '1001')
})

test('回车选中：一个都搜不到时什么都不选', t => {
  const { chooseSubjectCode } = page
  assert.equal(chooseSubjectCode(SUBJECTS, 'zzz', 0), null)
})

test('变量插入：插在光标处，光标跟着往后挪', t => {
  const { insertVariableText } = page
  const first = insertVariableText('', '本月区间', 0)
  assert.equal(first.text, '{本月区间}')
  assert.equal(first.caret, 6)

  const middle = insertVariableText('养老保险费', '上月区间', 2)
  assert.equal(middle.text, '养老{上月区间}保险费')
  assert.equal(middle.caret, 8)

  // 光标越界时落在末尾，不越界
  const beyond = insertVariableText('abc', '本月', 99)
  assert.equal(beyond.text, 'abc{本月}')
  const negative = insertVariableText('abc', '本月', -5)
  assert.equal(negative.text, '{本月}abc')
})

test('变量插入：多个变量依次插入不会互相吃掉', t => {
  const { insertVariableText } = page
  let step = insertVariableText('', '本月区间', 0)
  step = insertVariableText(step.text, '上月区间', step.caret)
  assert.equal(step.text, '{本月区间}{上月区间}')
})

test('变量清单：插到选中的那条分录，按各条自己的光标位置插', t => {
  const { variableInsertPlan } = page
  const entries = [{ summary: '养老保险费' }, { summary: '' }]

  // 清单只有一份，插到哪条由清单自己决定：选第 2 条就插第 2 条。
  const second = variableInsertPlan(entries, 1, '本月区间', {})
  assert.equal(second.index, 1)
  assert.equal(second.text, '{本月区间}')

  // 记过光标就插在光标处，光标位置按分录各记一份。
  const withCaret = variableInsertPlan(entries, 0, '本月区间', { 'entry:0': 2 })
  assert.equal(withCaret.text, '养老{本月区间}保险费')
  assert.equal(withCaret.caret, 8)
  // 第 2 条没有光标记录，不能借用第 1 条的。
  assert.equal(variableInsertPlan(entries, 1, '本月区间', { 'entry:0': 2 }).text, '{本月区间}')

  // 没记过光标：插到末尾，不是开头（插到开头看着像插错了位置）。
  assert.equal(variableInsertPlan(entries, 0, '本月区间', {}).text, '养老保险费{本月区间}')

  // 目标越界（那条分录被删了之类）就落到第 1 条，不越界。
  assert.equal(variableInsertPlan(entries, 9, '本月区间', {}).index, 0)

  // 没有分录就没什么可插。
  assert.equal(variableInsertPlan([], 0, '本月区间', {}), null)
})

// ---------------------------------------------------------------------------
// 跨期摊销：页面上那些「算出来给人看」的小函数
// ---------------------------------------------------------------------------

const PLAN = {
  id: 7,
  name: '软件使用费',
  total_amount: '3600.00',
  period_count: 12,
  start_label: '2026-01',
  day_of_month: 1,
  debit_code: '560211',
  credit_code: '1801',
  enabled: true,
  amortized_periods: 1,
  missing_count: 11,
  missing: [
    { index: 2, year: 2026, month: 2, label: '2026年2月', amount: '300.00', locked: false },
    { index: 3, year: 2026, month: 3, label: '2026年3月', amount: '300.00', locked: true },
  ],
  next: { index: 2, year: 2026, month: 2, label: '2026年2月', amount: '300.00', locked: false },
}

test('摊销表单初值：服务端缺的字段补齐，不渲染出 undefined', t => {
  const { planDraftFrom } = page
  const draft = planDraftFrom(PLAN)
  assert.equal(draft.id, 7)
  assert.equal(draft.name, '软件使用费')
  assert.equal(draft.total_amount, '3600.00')
  assert.equal(draft.period_count, 12)
  assert.equal(draft.debit_code, '560211')
  assert.equal(draft.enabled, true)

  // 全空的计划也不能给出 undefined：输入框里渲染出 undefined，用户看不出是漏了还是坏了。
  const blank = planDraftFrom({})
  assert.equal(blank.name, '')
  assert.equal(blank.total_amount, '')
  assert.equal(blank.period_count, 12)
  // 新建的摊销计划默认记在月末：短月自动落到当月最后一天。
  assert.equal(blank.day_of_month, 31)
  assert.equal(blank.enabled, true)
})

test('月份文字写法与后端一致', t => {
  const { amortPeriodLabel } = page
  assert.equal(amortPeriodLabel(2026, 11), '2026年11月')
  assert.equal(amortPeriodLabel(2026, 3), '2026年3月')
})

test('本期金额从后端给的待摊清单里取，页面不自己算', t => {
  const { amortPeriodAmount } = page
  assert.equal(amortPeriodAmount(PLAN, 2026, 2).amount, '300.00')
  assert.equal(amortPeriodAmount(PLAN, 2026, 3).locked, true)
  // 不在这一期就没有金额 —— 不是 0 元，是「这一期不存在」。
  assert.equal(amortPeriodAmount(PLAN, 2026, 5), null)
  assert.equal(amortPeriodAmount({}, 2026, 2), null)
})

test('目标月份的状态：已摊、待摊、结账封住、不在这一期、停用', t => {
  const { amortMonthState } = page
  const runs = [{ plan_id: 7, period_label: '2026年1月' }]
  assert.equal(amortMonthState(PLAN, runs, 2026, 1), '本期已摊')
  assert.equal(amortMonthState(PLAN, runs, 2026, 2), '待摊销')
  assert.equal(amortMonthState(PLAN, runs, 2026, 3), '该月已结账')
  assert.equal(amortMonthState(PLAN, runs, 2026, 5), '不在本期')
  assert.equal(amortMonthState({ ...PLAN, enabled: false }, runs, 2026, 2), '停用')
})

test('待摊情况一句话说完：下一期是哪期、还差几期', t => {
  const { amortPendingText } = page
  assert.equal(amortPendingText(PLAN), '下一期 2026年2月（300.00 元），还差 11 期')
  assert.equal(amortPendingText({ ...PLAN, missing: [], next: null, missing_count: 0 }),
    '没有待摊的期数')
  // 下一期那个月结账了 —— 说出来，免得用户点了才知道写不进去。
  const locked = { ...PLAN, next: PLAN.missing[1], missing_count: 1 }
  assert.match(amortPendingText(locked), /该月已结账/)
})

test('摊销状态挑颜色：摊完是绿的，进行中是黄的，其余是灰的', t => {
  const { amortStatusTag } = page
  assert.match(amortStatusTag('已摊完'), /success/)
  assert.match(amortStatusTag('进行中'), /warning/)
  assert.match(amortStatusTag('停用'), /info/)
  assert.match(amortStatusTag('未开始'), /info/)
})
