import assert from 'node:assert/strict'
import fs from 'node:fs'

const SRC = fs.readFileSync(
  new URL('../src/utils/printFont.js', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`export\\s+function\\s+${name}\\s*\\(`).exec(SRC)
  assert.ok(match, `源码里找不到 export function ${name}(`)
  const open = SRC.indexOf('{', SRC.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < SRC.length; index++) {
    const char = SRC[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') { quote = char; continue }
    if (char === '{') depth++
    else if (char === '}' && --depth === 0) return SRC.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makeFontsReady() {
  const timers = new Map()
  let nextId = 1
  const fontsReady = new Function('setTimeout', 'clearTimeout', `
    ${grabFn('fontsReady').replace('export function', 'function')}
    return fontsReady
  `)(
    (callback, ms) => {
      const id = nextId++
      timers.set(id, { callback, ms })
      return id
    },
    (id) => { timers.delete(id) },
  )
  return { fontsReady, timers }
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

console.log('== 打印字体等待：结束后不保留无用定时器 ==')

await test('字体先就绪：清掉兜底超时定时器', async () => {
  const harness = makeFontsReady()
  const ready = deferred()
  const waiting = harness.fontsReady({ fonts: { ready: ready.promise } }, 5000)
  assert.equal(harness.timers.size, 1)

  ready.resolve()
  await waiting
  await Promise.resolve()

  assert.equal(harness.timers.size, 0)
})

await test('字体加载先失败：已处理失败后仍清掉兜底超时定时器', async () => {
  const harness = makeFontsReady()
  const ready = deferred()
  const waiting = harness.fontsReady({ fonts: { ready: ready.promise } }, 5000)

  ready.reject(new Error('字体文件缺失'))
  await waiting
  await Promise.resolve()

  assert.equal(harness.timers.size, 0)
})

await test('字体一直不返回：超时后照常放行，后续就绪不重复结算', async () => {
  const harness = makeFontsReady()
  const ready = deferred()
  let settled = 0
  const waiting = harness.fontsReady({ fonts: { ready: ready.promise } }, 5000)
    .then(() => { settled += 1 })
  const [[, timer]] = harness.timers.entries()
  assert.equal(timer.ms, 5000)

  timer.callback()
  await waiting
  ready.resolve()
  await Promise.resolve()

  assert.equal(settled, 1)
})

await test('没有字体对象：直接完成且不创建定时器', async () => {
  const harness = makeFontsReady()
  await harness.fontsReady(null, 5000)
  assert.equal(harness.timers.size, 0)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  print_font_timer_cleanup: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
