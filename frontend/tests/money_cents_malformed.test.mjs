import test from 'node:test'
import assert from 'node:assert/strict'
import { amountToNumber, moneyCents } from '../src/utils/amountGrid.js'

test('金额串先按金额格口径净化，再折成整数分', () => {
  assert.equal(moneyCents('12abc34'), 123400n)
  assert.equal(moneyCents('1-234.56'), -123456n)
  assert.equal(moneyCents('1234元'), 123400n)
})

test('多个小数点或符号先按金额格归一化，定点换算不抛错', () => {
  assert.equal(moneyCents('12..3'), 1230n)
  assert.equal(moneyCents('12.3.4'), 1234n)
  assert.equal(moneyCents('--12.34'), -1234n)
  for (const raw of ['12..3', '12.3.4', '--12.34']) {
    assert.doesNotThrow(() => moneyCents(raw))
    assert.equal(moneyCents(raw), BigInt(amountToNumber(raw) * 100))
  }
})

test('合法的普通小数、负号与千分位仍按原口径换算', () => {
  assert.equal(moneyCents(' 1,234.56 '), 123456n)
  assert.equal(moneyCents('−12.34'), -1234n)
  assert.equal(moneyCents('.5'), 50n)
  assert.equal(moneyCents('12.'), 1200n)
})
