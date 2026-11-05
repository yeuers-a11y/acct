/**
 * 周期记账插件前端：科目选择与变量插入的判定逻辑。
 *
 * **源码入库了**（2026-11-05 起 ``plugins/com.cwq.periodic/`` 受 git 追踪）。于是「源码
 * 不在」不再是「本机环境差异」，而是**仓库坏了** —— 所以这里**失败**，不跳过。
 *
 * **为什么不再跳过**：源码不入库那阵子，这条用例在干净 checkout（也就是 CI）里
 * 是整段跳过的 —— 覆盖等于零，而 CI 依然全绿。入库就是为了补回它；要是这里还
 * 留着跳过，改一次 .gitignore 就能把覆盖再清零一次。
 */
import { existsSync } from 'node:fs'
import { test } from 'node:test'
import assert from 'node:assert/strict'

const PLUGIN_ENTRY = new URL('../../plugins/com.cwq.periodic/frontend/index.js', import.meta.url)
const plugin = existsSync(PLUGIN_ENTRY) ? await import(PLUGIN_ENTRY.href) : null

const SUBJECTS = [
  { code: '1001', name: '库存现金' },
  { code: '1002', name: '银行存款' },
  { code: '2202', name: '应付职工薪酬' },
  { code: '5401', name: '主营业务收入' },
]

function requirePlugin() {
  // **硬失败，不跳过**。源码受 git 追踪，缺失说明 .gitignore 或工作区坏了 ——
  // 把「仓库坏了」说成「这台机器没装」，就没人会来查。
  if (!plugin) {
    throw new Error('com.cwq.periodic 插件源码不在仓库里：plugins/com.cwq.periodic 受 git 追踪，'
      + '缺失说明 .gitignore 或工作区出了问题')
  }
}

test('科目筛选：编码与名称都能搜到，大小写不敏感', t => {
  requirePlugin()
  const { matchSubjectList } = plugin
  assert.deepEqual(matchSubjectList(SUBJECTS, '1001').map(s => s.code), ['1001'])
  assert.deepEqual(matchSubjectList(SUBJECTS, '库存').map(s => s.code), ['1001'])
  assert.deepEqual(matchSubjectList(SUBJECTS, '100').map(s => s.code), ['1001', '1002'])
  // 搜不到就不该硬凑一个出来
  assert.deepEqual(matchSubjectList(SUBJECTS, '不存在'), [])
  // 空关键词列出全部
  assert.equal(matchSubjectList(SUBJECTS, '').length, 4)
})

test('科目筛选：搜不到也不截断，排在后面的科目照样选得上', t => {
  requirePlugin()
  const many = Array.from({ length: 300 }, (_item, i) => ({
    code: String(1000 + i), name: '科目' + i,
  }))
  const { matchSubjectList } = plugin
  assert.equal(matchSubjectList(many, '').length, 300)
  assert.equal(matchSubjectList(many, '1299').length, 1)
  assert.equal(matchSubjectList(many, '1299')[0].code, '1299')
})

test('完整编码、完整「编码 名称」都认得', t => {
  requirePlugin()
  const { exactSubjectCode } = plugin
  assert.equal(exactSubjectCode(SUBJECTS, '1001'), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, '1001 库存现金'), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, ' 1001 '), '1001')
  assert.equal(exactSubjectCode(SUBJECTS, '10011'), null)
  assert.equal(exactSubjectCode(SUBJECTS, ''), null)
})

test('回车选中：敲完整编码直接选它', t => {
  requirePlugin()
  const { chooseSubjectCode } = plugin
  // 用户报的场景：敲 1001 回车就选中，不必再点下拉
  assert.equal(chooseSubjectCode(SUBJECTS, '1001', 0), '1001')
  // 即使高亮在别处，完整编码优先 —— 那是用户明确敲出来的
  assert.equal(chooseSubjectCode(SUBJECTS, '1002', 3), '1002')
})

test('回车选中：没有完整编码时选高亮的那一条', t => {
  requirePlugin()
  const { chooseSubjectCode } = plugin
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 0), '1001')
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 1), '1002')
  // 高亮越界时落在最后一条，不越界
  assert.equal(chooseSubjectCode(SUBJECTS, '100', 99), '1002')
  assert.equal(chooseSubjectCode(SUBJECTS, '100', -3), '1001')
})

test('回车选中：一个都搜不到时什么都不选', t => {
  requirePlugin()
  const { chooseSubjectCode } = plugin
  assert.equal(chooseSubjectCode(SUBJECTS, 'zzz', 0), null)
})

test('变量插入：插在光标处，光标跟着往后挪', t => {
  requirePlugin()
  const { insertVariableText } = plugin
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
  requirePlugin()
  const { insertVariableText } = plugin
  let step = insertVariableText('', '本月区间', 0)
  step = insertVariableText(step.text, '上月区间', step.caret)
  assert.equal(step.text, '{本月区间}{上月区间}')
})

test('变量清单：插到选中的那条分录，按各条自己的光标位置插', t => {
  requirePlugin()
  const { variableInsertPlan } = plugin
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
