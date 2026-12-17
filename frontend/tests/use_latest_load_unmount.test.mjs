import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { effectScope } from 'vue'

const vite = await createServer({
  server: { middlewareMode: true },
  appType: 'custom',
  logLevel: 'error',
  optimizeDeps: { noDiscovery: true },
})
const { useLatestLoad } = await vite.ssrLoadModule('/src/composables/useLatestLoad.js')

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function scopedGuard() {
  const scope = effectScope()
  let guard
  scope.run(() => {
    guard = useLatestLoad('unmount-context-test')
  })
  assert.ok(guard, '组合式函数没有创建成功')
  return { guard, stop: () => scope.stop() }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== useLatestLoad：组件卸载后的迟到响应 ==')

await test('成功响应晚回：请求已随作用域销毁，结果标记为过期', async () => {
  const gate = deferred()
  const { guard, stop } = scopedGuard()
  const running = guard.run(() => gate.promise)
  assert.equal(guard.loading.value, true)
  stop()
  gate.resolve({ marker: 'late-success' })
  const result = await running
  assert.equal(guard.isStale(result), true, '卸载后的成功响应仍被当成有效结果')
  assert.equal(guard.loading.value, false)
})

await test('失败响应晚回：不再写旧错误，也不把异常抛给调用方', async () => {
  const gate = deferred()
  const { guard, stop } = scopedGuard()
  const running = guard.run(() => gate.promise)
  stop()
  gate.reject(new Error('迟到失败'))
  const result = await running
  assert.equal(guard.isStale(result), true)
  assert.equal(guard.error.value, '', '卸载后仍把错误写回了旧实例')
})

await test('卸载后再调用 run：不再发起新请求', async () => {
  const { guard, stop } = scopedGuard()
  stop()
  let called = 0
  const result = await guard.run(async () => {
    called += 1
    return { marker: 'should-not-run' }
  })
  assert.equal(called, 0, '组件卸载后仍发起了新的加载任务')
  assert.equal(guard.isStale(result), true)
})

console.log(`OK  use_latest_load_unmount: ${pass} passed, ${fail} failed`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
