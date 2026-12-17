import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/FloatingCalculator.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = PAGE.indexOf('{', PAGE.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < PAGE.length; index++) {
    const char = PAGE[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function makePage(write) {
  const copiedHint = { value: '' }
  const timers = []
  const calls = { clipboard: 0, exec: 0, removed: 0 }
  let timerId = 0
  const factory = new Function('deps', `
    let alive = true
    let copyTimer = null
    const { navigator, document, copiedHint, clearTimeout, setTimeout } = deps
    ${grabFn('copyText')}
    return {
      copyText,
      unmount() {
        alive = false
        clearTimeout(copyTimer)
      },
    }
  `)
  const page = factory({
    copiedHint,
    navigator: {
      clipboard: {
        writeText(text) {
          calls.clipboard += 1
          return write(text)
        },
      },
    },
    document: {
      createElement: () => ({ style: {}, select() {} }),
      body: {
        appendChild() {},
        removeChild() { calls.removed += 1 },
      },
      execCommand() {
        calls.exec += 1
        return true
      },
    },
    clearTimeout() {},
    setTimeout(callback) {
      timers.push(callback)
      timerId += 1
      return timerId
    },
  })
  return { ...page, copiedHint, timers, calls }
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

console.log('== 悬浮计算器：异步复制与离页 ==')

await test('剪贴板成功晚回：离页后不再亮提示或重起定时器', async () => {
  const gate = deferred()
  const page = makePage(() => gate.promise)
  const running = page.copyText('123', 'num')
  page.unmount()
  gate.resolve()
  await running
  assert.equal(page.copiedHint.value, '')
  assert.equal(page.timers.length, 0, '离页后仍调度了隐藏复制提示的定时器')
})

await test('剪贴板失败晚回：离页后不再走旧式复制兜底', async () => {
  const gate = deferred()
  const page = makePage(() => gate.promise)
  const running = page.copyText('123', 'num')
  page.unmount()
  gate.reject(new Error('拒绝写入'))
  await running
  assert.equal(page.calls.exec, 0, '离页后仍调用了 execCommand 兜底复制')
  assert.equal(page.copiedHint.value, '')
})

await test('未离页时仍显示提示，并在定时器到期后清空', async () => {
  const page = makePage(async () => {})
  await page.copyText('123', 'rmb')
  assert.equal(page.copiedHint.value, 'rmb')
  assert.equal(page.timers.length, 1)
  page.timers[0]()
  assert.equal(page.copiedHint.value, '')
})

await test('隐藏提示的定时回调排队到离页之后：不再改写旧状态', async () => {
  const page = makePage(async () => {})
  await page.copyText('123', 'rmb')
  page.unmount()
  page.timers[0]()
  assert.equal(page.copiedHint.value, 'rmb')
})

await test('卸载钩子先标记失活，nextTick 定位也检查存活', () => {
  assert.match(PAGE, /nextTick\(\(\) => \{\s*if \(alive\) syncPositionBounds\(\)/)
  const unmount = PAGE.match(/onUnmounted\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到悬浮计算器的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /clearTimeout\(copyTimer\)/)
})

console.log(`OK  floating_calculator_unmount: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
