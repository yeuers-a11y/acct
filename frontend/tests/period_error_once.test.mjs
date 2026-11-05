/**
 * 期末结账页面的失败**只出一句话**（2026-11-05 用户报的「一报错就是同时两个弹窗」）。
 *
 * 病根是**两层都在报错**：
 *   · 全局 http 拦截器（``api/client.js``）默认「谁失败谁出声」——
 *     请求带着 ``detail`` 就先弹一条红字；
 *   · 页面自己的 ``catch`` 又弹一条 —— 于是**同时两个弹窗**。
 *
 * 而且两条说的不是一回事：拦截器那条是原文（409 的「已被他人操作」），
 * 页面那条是兜底（「结账失败」）—— 用户看到的是「既是参数错、又是别人动了手」，
 * 两头都不对（审计 P1-06）。
 *
 * 修法：这几个写接口在 ``api/book.js`` 里标 ``silent``（拦截器闭嘴），
 * 由**这一页**报错 —— 它分得清 409（该刷新）与 400（参数不对）。
 *
 * 这里钉四件事：
 *   1. 写接口都标了 ``silent`` —— 拦截器不会同时插一句；
 *   2. 拦截器的沉默分支**在**它弹红字**之前**（顺序错了标了也白标）；
 *   3. 页面这一侧：一趟失败**只弹一次**（把真函数抠出来跑，行为级）；
 *   4. 那句话说得对：后端原话 / 兜底 / 网络中断，三种各说各的。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/views/period/PeriodPanel.vue', import.meta.url), 'utf8')
const API = fs.readFileSync(
  new URL('../src/api/book.js', import.meta.url), 'utf8')
const CLIENT = fs.readFileSync(
  new URL('../src/api/client.js', import.meta.url), 'utf8')

// errorText.js 是零依赖的纯模块，直接 import 就行（不必拉起 vite）
const { failureText } = await import('../src/utils/errorText.js')

let pass = 0, fail = 0
const tests = []
/** 注册用例。别在这里 await —— 统一在末尾串行跑。 */
const t = (name, fn) => tests.push([name, fn])

/** 抠出 `function <name>(...) {...}` 整段源码，做成可执行的函数。 */
function grab(name) {
  const m = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(SRC)
  if (!m) throw new Error(`源码里找不到 function ${name}(`)
  const i = m.index
  let depth = 0, started = false, j = i
  for (; j < SRC.length; j += 1) {
    const ch = SRC[j]
    if (ch === '(') { depth += 1; started = true }
    else if (ch === ')') { depth -= 1; if (started && depth === 0) { j += 1; break } }
    else if (ch === '{' && SRC[j - 1] === ')') { break }     // 形参结束，是函数体
  }
  let end = SRC.indexOf('{', j)
  depth = 0
  for (let k = end; k < SRC.length; k += 1) {
    if (SRC[k] === '{') depth += 1
    else if (SRC[k] === '}') { depth -= 1; if (depth === 0) { end = k; break } }
  }
  return SRC.slice(i, end + 1)
}

/** 造一个 axios 形状的错误。 */
const errOf = (status, detail, extra = {}) => ({
  response: { status, data: detail === undefined ? {} : { detail } },
  ...extra
})

/** 把抠出来的 handlePeriodError 放进一个最小作用域里跑。 */
async function runHandlePeriodError(err) {
  const said = { warnings: [], errors: [] }
  const refreshed = []
  const fn = new Function('ElMessage', 'store', 'failureText',
    `return (${grab('handlePeriodError')})`)(
    {
      warning: (arg) => (typeof arg === 'string'
        ? said.warnings.push(arg) : (said.warnings.push(arg.message), arg.duration)),
      error: (arg) => said.errors.push(arg)
    },
    { loadPeriods: async () => refreshed.push(1) },
    failureText
  )
  await fn(err, '结账失败')
  return { said, refreshed }
}

console.log('== 写接口要让拦截器闭嘴（否则两处都报 = 两个弹窗） ==')

t('期末结账的写接口都标了 silent', () => {
  const writes = [
    'setProfitSubject', 'setRetainedSubject', 'carryForward',
    'closePeriod', 'unclose', 'yearEnd'
  ]
  // 按 `export const` 切块：接口之间可能隔着注释，盯住空行会切错
  const chunks = API.split(/\nexport const /)
  for (const name of writes) {
    const chunk = chunks.find((c) => c.startsWith(`${name} `))
    assert.ok(chunk, `api/book.js 里找不到 ${name}`)
    assert.match(chunk, /silent: true/,
      `${name} 没标 silent —— 拦截器会先弹一条，页面再弹一条，就是两个弹窗`)
  }
})

t('拦截器的沉默分支在它弹红字之前（顺序错了标了也白标）', () => {
  const silentAt = CLIENT.indexOf('if (error.config?.silent) return Promise.reject(error)')
  const speakAt = CLIENT.indexOf('if (msg) ElMessage.error(msg)')
  assert.ok(silentAt > 0, '拦截器里没有 silent 分支')
  assert.ok(speakAt > 0, '拦截器里没有那句 ElMessage.error(msg)')
  assert.ok(silentAt < speakAt,
    '沉默分支在出声分支**之后** —— 请求标了 silent 也会被弹一条出来')
})

console.log('')
console.log('== 页面这一侧：一趟失败只弹一次 ==')

t('400：一句话，原文照给', async () => {
  const detail = '2026-03 结账失败：损益类科目本期未结平'
  const { said } = await runHandlePeriodError(errOf(400, detail))
  assert.equal(said.errors.length, 1, '弹了不止一次')
  assert.equal(said.warnings.length, 0)
  assert.equal(said.errors[0], detail)
})

t('409：一句警告 + 重拉期间（不是「参数错误」那句）', async () => {
  const detail = '2026-03 已被他人操作（你手上的版本 1，库里已是 2）。请刷新页面确认当前状态后再操作。'
  const { said, refreshed } = await runHandlePeriodError(errOf(409, detail))
  assert.equal(said.warnings.length + said.errors.length, 1, '弹了不止一次')
  assert.equal(said.errors.length, 0, '409 被当成参数错误弹了')
  assert.equal(refreshed.length, 1, '409 之后必须重拉期间')
})

t('500（后端没给话）：一句兜底，不是 axios 的英文机器话', async () => {
  const { said } = await runHandlePeriodError(
    errOf(500, undefined, { message: 'Request failed with status code 500' }))
  assert.equal(said.errors.length, 1, '弹了不止一次')
  assert.equal(said.errors[0], '结账失败', '后端没给 detail 时的兜底文案')
  assert.ok(!String(said.errors[0]).includes('Request failed'),
    '把 axios 的机器话甩给用户了：' + said.errors[0])
})

t('网络断了：一句中文，不是英文的 Network Error', async () => {
  const { said } = await runHandlePeriodError({
    message: 'Network Error', code: 'ERR_NETWORK', config: {}
  })
  assert.equal(said.errors.length, 1, '弹了不止一次')
  assert.ok(!String(said.errors[0]).includes('Network Error'),
    '把 axios 的英文机器话甩给用户了：' + said.errors[0])
})

t('没标 silent 的读接口：页面不再重复报一遍', () => {
  const i = SRC.indexOf('async function previewUnclose')
  assert.ok(i > 0, '找不到 previewUnclose')
  const fn = SRC.slice(i, SRC.indexOf('\n}', i))
  const catchAt = fn.indexOf('catch')
  assert.ok(catchAt > 0, 'previewUnclose 里的失败没人接（会变成一次没人管的 rejection）')
  const catchBody = fn.slice(catchAt, fn.indexOf('}', catchAt))
  assert.doesNotMatch(catchBody, /ElMessage\./,
    '这一趟没标 silent —— 拦截器已经报过了，页面再报就是两个弹窗')
})

console.log('')
console.log('== 那句话说得对 ==')

t('后端说了什么就说什么（逐字）', () => {
  const msg = '2026-03 结账失败：损益类科目本期未结平'
  assert.equal(failureText(errOf(400, msg), '结账失败'), msg)
})

t('后端没开口：用调用方给的兜底', () => {
  assert.equal(failureText(errOf(500, undefined, { message: 'Request failed with status code 500' }), '结账失败'),
    '结账失败')
})

t('网络断了：说人话', () => {
  const out = failureText({ message: 'Network Error', code: 'ERR_NETWORK', config: {} }, '结账失败')
  assert.ok(out.includes('网络'), '网络失败没有说人话：' + out)
})

t('超时说的是超时，不是笼统的「网络异常」', () => {
  const out = failureText({ message: 'timeout of 30000ms exceeded', code: 'ECONNABORTED', config: {} }, '结账失败')
  assert.ok(out.includes('超时'), '超时没有说超时：' + out)
})

t('结构化 detail 取 message（不甩 [object Object]）', () => {
  const out = failureText(errOf(403, { code: 'MFA_REAUTH_REQUIRED', message: '该操作需要近期完成邮箱二次验证' }), '结账失败')
  assert.equal(out, '该操作需要近期完成邮箱二次验证')
})

console.log('')
for (const [name, fn] of tests) {
  try { await fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}
console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
process.exit(fail === 0 ? 0 : 1)
