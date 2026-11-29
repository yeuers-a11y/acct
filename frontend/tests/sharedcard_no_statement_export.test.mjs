/**
 * 共享卡：**没有对账单的卡**也能导出账面明细账，且提供登记成员与导入引导。
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const model = await import('../src/sharedcard/model.js')

const readSharedCardFile = rel =>
  readFileSync(resolve(process.cwd(), 'src/sharedcard', rel), 'utf8')

test('没有对账单的卡：保留成员账套引导、账面明细账导出与导入对账单三条路径', () => {
  const viewSource = readSharedCardFile('SharedCardView.vue')
  const membersSource = readSharedCardFile('components/MembersTab.vue')
  const dialogSource = readSharedCardFile('components/ExportDialog.vue')

  // 无流水空态同时给出三条入口：登记成员账套 / 导出账面明细账 / 导入对账单
  assert.match(viewSource, /这张卡还没有银行流水/)
  assert.match(viewSource, /登记成员账套/)
  assert.match(viewSource, /导出账面明细账/)
  assert.match(viewSource, /导入对账单/)

  // 没有对账单时，导出期间仍可从 card.ledger_months 读取并调 /ledger-export
  assert.match(viewSource, /card\.value\?\.ledger_months/)
  assert.match(viewSource, /\/cards\/\$\{card\.value\.id\}\/ledger-export/)
  assert.match(viewSource, /months:\s*monthsList\.join\(','\)/)

  // 成员账套页直接挂出「导出账面明细账」，不依赖银行流水是否存在
  assert.match(membersSource, /导出账面明细账/)
  assert.match(membersSource, /:disabled="!members\.length \|\| busy"/)

  // 导出弹窗支持起止期间选择并走闭区间 monthsInRange
  assert.match(dialogSource, /起始期间/)
  assert.match(dialogSource, /截止期间/)
  assert.match(dialogSource, /monthsInRange/)
})

test('没有对账单时：ledger_months 闭区间导出参数计算准确', () => {
  const months = ['2026-08', '2026-09']
  const selected = model.monthsInRange(months, '2026-08', '2026-09')
  assert.deepEqual(selected, ['2026-08', '2026-09'])
  assert.equal(selected.join(','), '2026-08,2026-09')
})
