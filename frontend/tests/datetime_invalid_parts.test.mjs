import test from 'node:test'
import assert from 'node:assert/strict'
import { dateTimeMs, formatDate, formatDateTime } from '../src/utils/datetime.js'

test('不存在的日历日期不能被静默进位成另一个日期', () => {
  assert.equal(dateTimeMs('2026-02-30T14:28:52+00:00'), null)
  assert.equal(dateTimeMs('2025-02-29T14:28:52+00:00'), null)
  assert.equal(formatDateTime('2026-02-30T14:28:52+00:00'), '2026-02-30T14:28:52+00:00')
})

test('越界的时分与时区偏移不能交给 Date 自动归一化', () => {
  assert.equal(dateTimeMs('2026-10-18T24:00:00+00:00'), null)
  assert.equal(dateTimeMs('2026-10-18T14:60:00+00:00'), null)
  assert.equal(dateTimeMs('2026-10-18T14:28:60+00:00'), null)
  assert.equal(dateTimeMs('2026-10-18T14:28:52+24:00'), null)
  assert.equal(formatDateTime('2026-10-18T14:28:52+24:00'), '2026-10-18T14:28:52+24:00')
})

test('合法闰日与跨日时区偏移仍按原口径换算', () => {
  assert.equal(dateTimeMs('2024-02-29T16:30:00+00:00'), Date.UTC(2024, 1, 29, 16, 30))
  assert.equal(formatDateTime('2024-02-29T16:30:00+00:00'), '2024-03-01 00:30:00')
})

test('只取日期时也不能把无法解析的串截成看似合法的日期', () => {
  assert.equal(formatDate('2026-02-30T14:28:52+00:00'), '2026-02-30T14:28:52+00:00')
  assert.equal(formatDate('2026-10-18junk'), '2026-10-18junk')
  assert.equal(formatDate('2026-10-19'), '2026-10-19')
})
