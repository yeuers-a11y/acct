import assert from 'node:assert/strict'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true },
  appType: 'custom',
  logLevel: 'error',
  optimizeDeps: { noDiscovery: true },
})

const listeners = new Map()
function bucket(type) {
  if (!listeners.has(type)) listeners.set(type, new Set())
  return listeners.get(type)
}
function resetListeners() {
  listeners.clear()
}
const eventTarget = {
  addEventListener(type, handler) { bucket(type).add(handler) },
  removeEventListener(type, handler) { bucket(type).delete(handler) },
}

const { installCellSelection } = await vite.ssrLoadModule(
  '/src/composables/useCellSelection.js')
globalThis.document = eventTarget
globalThis.window = eventTarget
globalThis.requestAnimationFrame = callback => { callback(); return 0 }

function count(type) {
  return bucket(type).size
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    resetListeners()
    await fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 全站表格选区：重复安装与旧清理 ==')

await test('连续安装两次：各类全局监听都只保留一份', () => {
  const first = installCellSelection()
  const second = installCellSelection()

  for (const type of ['mousedown', 'mouseup', 'mousemove', 'copy', 'keydown', 'hashchange']) {
    assert.equal(count(type), 1, `${type} 被重复安装`)
  }
  first()
  second()
})

await test('重新安装后调用上一份清理：不能拆掉当前仍在使用的监听', () => {
  const first = installCellSelection()
  const second = installCellSelection()

  first()
  for (const type of ['mousedown', 'mouseup', 'mousemove', 'copy', 'keydown', 'hashchange']) {
    assert.equal(count(type), 1, `${type} 被上一份清理误拆`)
  }
  second()
})

await test('当前清理函数执行后：文档与窗口监听全部拆除', () => {
  installCellSelection()()

  for (const type of ['mousedown', 'mouseup', 'mousemove', 'copy', 'keydown', 'hashchange']) {
    assert.equal(count(type), 0, `${type} 未清理`)
  }
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  cell_selection_reinstall: ${pass} passed, ${fail} failed`)
await vite.close()
process.exit(fail === 0 ? 0 : 1)
