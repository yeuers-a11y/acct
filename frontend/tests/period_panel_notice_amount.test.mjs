import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { reportNumber } from '../src/utils/format.js'

const PAGE = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')

test('年度结转提示里的利润金额使用无损格式', () => {
  const amount = '999999999999999999.99'
  assert.equal(reportNumber(amount), '999,999,999,999,999,999.99')
  assert.match(PAGE, /import\s*\{[^}]*reportNumber[^}]*\}\s*from\s*['"]@\/utils\/format['"]/)
  assert.match(PAGE, /\$\{reportNumber\(x\.amount\)\}/)
  assert.doesNotMatch(PAGE, /\$\{fmt\(x\.amount\)\}/)
})
