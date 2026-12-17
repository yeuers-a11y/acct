/**
 * 打开打印弹窗只许发**一次**预览请求。
 *
 * 事故（2026-11-22，生产 nginx 日志）：每打一次凭证，日志里都是两条
 * `/print/vouchers.html` —— 前一条不带 `template_id`，后一条带，前一条
 * 多半是 499（浏览器主动取消）。根因是两个 watch 在同一次 flush 里被调度：
 * `modelValue` 的 watch 进 `init()` 后一碰 await 就让出执行权，`params` 的
 * watch 抢先跑了一趟 `refreshPreview()`，而那时 `templateId` 刚被清成 null，
 * 于是先按默认模板渲染了一整叠凭证；`init()` 拿到模板后再渲染一次，把前一次
 * abort 掉。带发票时白算一次要好几秒。
 *
 * 钉的是：`init()` 用 `initializing` 包住，`params` 的 watch 认这个标记。
 * 守卫被删掉不会报错，只会在服务端日志里多出一条请求 —— 所以要有这条测试。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const DIALOG = fs.readFileSync(
  new URL('../src/components/PrintDialog.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

console.log('== 打开打印弹窗只发一次预览请求 ==')

t('init() 期间置起 initializing，并在 finally 里复位', () => {
  const m = DIALOG.match(/async function init\(\)\s*\{([\s\S]*?)\n\}/)
  assert.ok(m, '源码里没找到 init()')
  assert.match(m[1], /initializing\s*=\s*true/,
    'init() 没有置起 initializing：打开弹窗会先按默认模板多渲染一次')
  assert.match(m[1], /finally\s*\{[\s\S]*?initializing\s*=\s*false/,
    'init() 没有在 finally 里复位 initializing：初始化失败后 params 就再也不刷新预览了')
})

t('params 的 watch 认这个标记', () => {
  const at = DIALOG.indexOf('watch(() => props.params,')
  assert.ok(at >= 0, '源码里没找到 props.params 的 watch')
  assert.match(DIALOG.slice(at, at + 300), /!initializing/,
    'params 的 watch 不再看 initializing：初始化中途会插一条按默认模板的请求')
})

t('挡住那次不会漏：init() 复位之后仍刷新一次', () => {
  const m = DIALOG.match(/async function init\(\)\s*\{([\s\S]*?)\n\}/)
  assert.ok(m, '源码里没找到 init()')
  assert.match(m[1], /if\s*\(loaded\)\s*await refreshPreview\(\)/,
    'init() 复位后不再刷新预览：params 的 watch 被挡住后就没人生成预览了')
  // 刷新必须在复位之后，不能退回 initTemplates 里 —— 否则 initializing 一直
  // 是真，预览在飞的时候用户改范围，watch 全被挡掉，屏幕上永远是旧范围。
  const body = DIALOG.match(/async function initTemplates\([^)]*\)\s*\{([\s\S]*?)\n\}/)
  assert.ok(body, '源码里没找到 initTemplates()')
  assert.doesNotMatch(body[1], /refreshPreview\(\)/,
    'initTemplates() 里又调了 refreshPreview()：那一趟跑在 initializing 为真的时候，会挡住 range 变化的重刷')
})

console.log('')
console.log('通过 ' + pass + ' / 失败 ' + fail)
if (fail) process.exit(1)
