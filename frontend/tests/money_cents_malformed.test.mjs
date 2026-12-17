import test from 'node:test'
import assert from 'node:assert/strict'
import { moneyCents } from '../src/utils/amountGrid.js'

test('金额串夹着无关字符时按认不出处理，不拼接残留数字', () => {
  assert.equal(moneyCents('12abc34'), 0n)
  assert.equal(moneyCents('1-234.56'), 0n)
  assert.equal(moneyCents('1234元'), 0n)
})

test('多个小数点或符号不能让定点换算抛错', () => {
  assert.equal(moneyCents('12..3'), 0n)
  assert.equal(moneyCents('12.3.4'), 0n)
  assert.equal(moneyCents('--12.34'), 0n)
})

test('合法的普通小数、负号与千分位仍按原口径换算', () => {
  assert.equal(moneyCents(' 1,234.56 '), 123456n)
  assert.equal(moneyCents('−12.34'), -1234n)
  assert.equal(moneyCents('.5'), 50n)
  assert.equal(moneyCents('12.'), 1200n)
})
