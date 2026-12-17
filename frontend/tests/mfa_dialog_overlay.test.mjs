/**
 * 二次验证对话框的**遮罩不许留在屏幕上**。
 *
 * **现象**（2026-11-18 用户报）：偶发卡住，点任何地方都没反应，只有
 * Ctrl+Shift+R 强制刷新才恢复。
 *
 * **机制**：``el-dialog`` 自带一层遮罩（``el-overlay``：``position:fixed``，
 * 铺满整个视口）。这层遮罩是**跟着对话框一起被卸掉的** —— 对话框不关，
 * 它就留在屏幕上，把对话框以外的每一次点击都吃掉：整个窗口看着像卡死了，
 * 而对话框里的按钮其实还能点。
 *
 * 以前对话框**只开不关**：``watch`` 里只有「store 里有待验证状态 ⇒ 打开」
 * 这一半。于是「store 把状态清空了、但对话框还开着」的时候，遮罩就留下了。
 * 什么时候会这样：
 *   · 10 分钟的超时兜底结算了（``session.js`` 的 ``armMfaReauthTimeout``）
 *     —— store 把 ``mfaReauth`` 置成 null，对话框自己不会关；
 *   · 管理员登出或被 401 清了（``clearLocal``）。
 *
 * 本文件跑的是**真代码**：从 ``MfaReauthDialog.vue`` 里把那个 watcher 抠出来
 * 跑一遍。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const DIALOG = fs.readFileSync(
  new URL('../src/components/MfaReauthDialog.vue', import.meta.url), 'utf8')

/** 抠出那个 watcher（从 ``watch(() => store.mfaReauth`` 到它的结尾）。 */
function watchBlock() {
  const a = DIALOG.indexOf('watch(() => store.mfaReauth')
  assert.ok(a !== -1, '源码里找不到那个 watcher')
  const b = DIALOG.indexOf('}, { deep: true })', a)
  assert.ok(b > a, '源码里找不到那个 watcher 的结尾')
  return DIALOG.slice(a, b + '}, { deep: true })'.length)
}

const WATCH_BLOCK = watchBlock()

/** 跑那个 watcher：store、对话框状态、提示都是假的，逻辑是真的。 */
function makeDialog() {
  const store = { mfaReauth: null }
  const visible = { value: false }
  const localError = { value: '' }
  const messages = []
  const ctx = { handler: null }
  const watch = (_getter, cb) => { ctx.handler = cb }
  const ElMessage = {
    warning: (text) => messages.push(text),
    success: (text) => messages.push(text),
  }
  const factory = new Function(
    'watch', 'store', 'visible', 'localError', 'ElMessage', 'ctx',
    `let alive = true\n${WATCH_BLOCK}\nreturn ctx.handler`)
  const handler = factory(watch, store, visible, localError, ElMessage, ctx)
  return { store, visible, localError, messages, fire: (v) => handler(v) }
}

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', String(e.message).split('\n')[0]); fail++ }
}

console.log('== 对话框跟着 store 的状态走 ==')

t('store 里出现「待重新验证」⇒ 对话框打开', () => {
  const d = makeDialog()
  d.fire({ phase: 'idle' })
  assert.equal(d.visible.value, true, '对话框没有打开')
})

t('store 的状态被清空 ⇒ 对话框关掉（遮罩跟着走）', () => {
  const d = makeDialog()
  d.fire({ phase: 'sent' })
  assert.equal(d.visible.value, true)
  // 10 分钟超时兜底 / 登出 / 被 401 清了 —— store 把状态置成 null。
  d.store.mfaReauth = null
  d.fire(null)
  assert.equal(d.visible.value, false,
    '对话框还开着 —— 它那层铺满窗口的遮罩就把整个窗口的点击都吃掉了')
})

t('状态被清空时要说一句为什么关掉了', () => {
  const d = makeDialog()
  d.fire({ phase: 'sent' })
  d.fire(null)
  assert.equal(d.messages.length, 1, '对话框凭空消失了，没跟管理员说一声')
  assert.match(d.messages[0], /未执行/, '没说明那个操作到底执行了没有')
})

t('「取消」那条路：对话框已经自己关了，不再多弹一次提示', () => {
  const d = makeDialog()
  d.fire({ phase: 'sent' })
  // cancel()：先 visible = false，再把 store 清空。
  d.visible.value = false
  d.fire(null)
  assert.equal(d.visible.value, false)
  assert.equal(d.messages.length, 0,
    '「取消」已经提示过一句了，这里又来一句 —— 同一件事说两遍')
})

t('「已通过」的提示只在**真由它裁决**时才弹', () => {
  // store 的 finishMfaReauth 是「一次性裁决」：管理员先取消、或超时兜底
  // 先结算了，后来那趟轮询回来时它什么也不做（返回 false）。这时说
  // 「正在继续刚才的操作」就是对一次高危写操作说假话。
  const code = DIALOG.replace(/\/\*[\s\S]*?\*\//g, '')
  assert.match(code, /const adjudicated = store\.finishMfaReauth\(\)/,
    '没有问 store「这一把是不是你裁的」')
  assert.match(code, /if \(adjudicated\) ElMessage\.success/,
    '不管是不是它裁的都弹「已通过」')
})

t('「未执行」只在**真由「取消」裁决**时才说', () => {
  // 验证已通过、原动作正在继续时再点「取消该操作」，说「未执行」就是假话。
  const code = DIALOG.replace(/\/\*[\s\S]*?\*\//g, '')
  assert.match(code, /if \(store\.cancelMfaReauth\(\)\) ElMessage\.warning|if \(store\.cancelMfaReauth\(\)\) \{/,
    '不管裁没裁到都弹「已取消、未执行」')
})

t('重发送取消（流程已结束）不报「发送失败」', () => {
  const code = DIALOG.replace(/\/\*[\s\S]*?\*\//g, '')
  assert.match(code, /r\.reason !== 'cancelled'/, '那趟已经收摊了，还按发送失败报')
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
process.exit(fail === 0 ? 0 : 1)
