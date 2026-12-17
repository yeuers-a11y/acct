import test from 'node:test'
import assert from 'node:assert/strict'
import { formatInitTime } from '../src/utils/bookInit.js'

test('账套初始化时间固定按北京时间显示，不随设备时区变化', () => {
  const original = process.env.TZ
  try {
    for (const zone of ['UTC', 'America/Los_Angeles', 'Asia/Shanghai']) {
      process.env.TZ = zone
      assert.equal(
        formatInitTime('2026-10-15T08:32:00+00:00'),
        '2026-10-15 16:32',
        `TZ=${zone}`,
      )
    }
  } finally {
    if (original === undefined) delete process.env.TZ
    else process.env.TZ = original
  }
})

test('账套初始化时间跨日后仍按北京时间落到正确日期', () => {
  assert.equal(formatInitTime('2026-12-31T16:30:00+00:00'), '2027-01-01 00:30')
})

test('账套初始化时间拒绝不存在的日期', () => {
  assert.equal(formatInitTime('2026-02-30T08:32:00+00:00'), '')
})
