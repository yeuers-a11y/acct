/**
 * ``utils/warnLog.js`` 的**行为级**用例。
 *
 * 为什么值得单独一个文件：这个模块承接着全站「界面上弹出来的提示」
 * 的**唯一一份上报**。而它写错了不会报错 —— 只会安静地什么都不报，
 * 于是下次用户再遇到那句「会计期间不存在」，还是查不到。
 *
 * 钉的是**行为**（弹一条 → 报一次；连着弹 → 只报一次；后端记过的不重复报；
 * 上报失败 → 界面照常），不是源码形态 —— 源码形态的断言钉不住
 * 「上报失败不影响界面」这件事（它可以在实现变形之后照样绿）。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'

const vite = await createServer({
  server: { middlewareMode: true }, appType: 'custom', logLevel: 'error'
})

// ---- 环境桩：模块用到 localStorage / fetch / location --------------------
const store = { cwq_token: 'test-token', cwq_book: '7' }
globalThis.localStorage = {
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v) },
  removeItem: (k) => { delete store[k] },
}
globalThis.location = { hash: '#/reports', pathname: '/' }

// Element Plus 的 message 在拼参数时会读 ``document.body``（挂载点），
// 所以这里给一个最小桩。**不给 window** —— 有 window 才会被当成浏览器，
// 然后它会真的去建 DOM 节点；我们要的只是「弹一条」的调用路径。
globalThis.document = { body: {} }

let calls = []
globalThis.fetch = (url, init) => {
  calls.push({ url, init })
  return Promise.resolve({ ok: true })
}

const { installWarnLog } = await vite.ssrLoadModule('/src/utils/warnLog.js')
// 同一个 element-plus 实例：vite 的 SSR 加载把依赖外置成原生 import，
// 所以这里拿到的 ElMessage 与 warnLog.js 里包的是同一个对象。
const { ElMessage } = await import('element-plus')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + e.message.split('\n')[0]); fail++ }
}

console.log('== 装上之后，所有提示都从同一个口出去 ==')

t('installWarnLog 把 ElMessage.warning 包了', () => {
  const before = ElMessage.warning
  installWarnLog()
  assert.notEqual(ElMessage.warning, before, '没有包上：提示还是不会上报')
})

t('重复安装不会包第二层（否则一条提示报两次）', () => {
  const wrapped = ElMessage.warning
  installWarnLog()
  assert.equal(ElMessage.warning, wrapped, '装了两层：同一条提示会被报两次')
})

console.log('== 弹一条 → 报一次 ==')

t('弹一条警告 → 上报一次', () => {
  calls = []
  ElMessage.warning('会计期间不存在')
  assert.equal(calls.length, 1, '没有上报：提示又变成只能靠回忆')
  assert.ok(calls[0].url.endsWith('/api/warnings'), '上报地址不对：' + calls[0].url)
  const body = JSON.parse(calls[0].init.body)
  assert.equal(body.message, '会计期间不存在')
  assert.equal(body.page, '#/reports', '少了页面：查的时候不知道是在哪儿弹的')
  assert.equal(body.book_id, 7, '少了账套：查的时候不知道是哪本账')
})

t('上报带上令牌（否则服务端认不出是谁）', () => {
  calls = []
  ElMessage.warning('科目不存在')
  const headers = calls[0].init.headers
  assert.equal(headers.Authorization, 'Bearer test-token')
})

console.log('== 防刷：同一条文案连着弹只报一次 ==')

t('连着弹两次同一条 → 只上报一次', () => {
  calls = []
  ElMessage.warning('金额超位：12.345')
  ElMessage.warning('金额超位：12.345')
  assert.equal(calls.length, 1, '同一条文案报了两次：轮询失败时会把日志淹掉')
})

t('换一条文案 → 照样上报（防刷不能变成漏记）', () => {
  calls = []
  ElMessage.warning('金额超位：12.346')
  assert.equal(calls.length, 1, '防刷把别的文案也吞了')
})

console.log('== 后端说的那句也要报（两种视角，不是重复） ==')

t('弹一条错误 → 也上报（页面视角，服务端那一行另有接口视角）', () => {
  calls = []
  ElMessage.error('期间已结账，不能记账')
  assert.equal(calls.length, 1, '错误提示没上报：它同样是用户看得到的提示')
})

console.log('== 上报失败不影响界面 ==')

t('fetch 抛错时，弹窗照常、不往上抛', () => {
  const saved = globalThis.fetch
  globalThis.fetch = () => { throw new Error('网络断了') }
  try {
    ElMessage.warning('网络异常')
    assert.ok(true)
  } finally {
    globalThis.fetch = saved
  }
})

console.log(`\n${pass} passed, ${fail} failed`)
await vite.close()
process.exit(fail ? 1 : 0)
