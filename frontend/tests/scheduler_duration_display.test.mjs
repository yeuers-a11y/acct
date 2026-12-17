import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import * as datetime from '../src/utils/datetime.js'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/SchedulerTasks.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PAGE.indexOf('{', PAGE.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

const durationText = new Function('deps', `
  const { dateTimeMs, formatDurationMs } = deps
  ${grabFn('durationText')}
  return durationText
`)(datetime)

test('耗时进位后不能显示“1 分 60 秒”或“60 分 60 秒”', () => {
  assert.equal(durationText({
    started_at: '2026-10-18T00:00:00.400+00:00',
    finished_at: '2026-10-18T00:02:00+00:00',
  }), '2 分 0 秒')
  assert.equal(datetime.formatDurationMs(3_599_600), '60 分 0 秒')
})

test('不足一分钟仍保留一位小数，接近一分钟时按分钟进位', () => {
  assert.equal(datetime.formatDurationMs(59_949), '59.9 秒')
  assert.equal(datetime.formatDurationMs(59_960), '1 分 0 秒')
})

test('无效日期和负耗时显示占位符，不显示自动进位后的假耗时', () => {
  assert.equal(durationText({
    started_at: '2026-02-29T00:00:00+00:00',
    finished_at: '2026-03-01T00:00:00+00:00',
  }), '—')
  assert.equal(datetime.formatDurationMs(-1), '—')
  assert.equal(datetime.formatDurationMs(Number.NaN), '—')
})
