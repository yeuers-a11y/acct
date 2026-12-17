/**
 * 登录页的提交入口不能并发重入；旧回包作废后不得再跳转或报结果。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const LOGIN = fs.readFileSync(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`async\\s+function\\s+${name}\\s*\\(`).exec(LOGIN)
  assert.ok(match, `源码里找不到 async function ${name}(`)
  const open = LOGIN.indexOf('{', LOGIN.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < LOGIN.length; index++) {
    const char = LOGIN[index]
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
    if (char === '}' && --depth === 0) return LOGIN.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

const submitLogin = grabFn('submitLogin')
const submitRegister = grabFn('submitRegister')
const submitPoll = grabFn('submitPoll')
const submitResend = grabFn('submitResend')

let pass = 0
let fail = 0
function test(name, fn) {
  try {
    fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

test('登录与注册在途再次触发不重复提交，按钮同步禁用', () => {
  assert.match(submitLogin, /\{\s*if \(!alive \|\| busy\.value\) return\b/)
  assert.match(submitRegister, /\{\s*if \(!alive \|\| busy\.value\) return\b/)
  assert.match(LOGIN, /class="submit-btn"\s+:loading="busy" :disabled="busy" @click="submitLogin"/)
  assert.match(LOGIN, /class="submit-btn"\s+:loading="busy" :disabled="busy" @click="submitRegister"/)
})

test('等待邮件时验证与重发互斥，按钮同步禁用', () => {
  assert.match(submitPoll, /\{\s*if \(!alive \|\| polling\.value \|\| resending\.value\) return\b/)
  assert.match(submitResend, /\{\s*if \(!alive \|\| resending\.value \|\| polling\.value\) return\b/)
  assert.match(LOGIN, /:loading="polling" :disabled="polling \|\| resending" @click="submitPoll"/)
  assert.match(LOGIN, /:disabled="resendWait > 0 \|\| polling \|\| resending"/)
})

test('作废的登录/轮询/重发回包不再跳转、提示成功或报错', () => {
  assert.match(submitLogin, /const r = await store\.login\([^)]*\)\s+if \(!alive \|\| r\?\.stale\) return/)
  assert.match(submitPoll, /const r = await store\.pollMfa\(\)\s+if \(!alive \|\| r\?\.stale\) return/)
  assert.match(submitResend, /const r = await store\.resendMfa\(\)\s+if \(!alive \|\| r\?\.reason === 'stale'\) return/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  login_action_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
