import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/PrintPreview.vue', import.meta.url), 'utf8')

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
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function makePage() {
  const contentH = { value: 0 }
  const pagePx = { value: { h: 100 } }
  const fonts = deferred()
  const scheduled = []
  const observers = []
  let bottom = 0
  class FakeObserver {
    constructor(callback) {
      this.callback = callback
      this.disconnected = 0
      observers.push(this)
    }
    observe() {}
    disconnect() { this.disconnected += 1 }
  }
  const document = {
    body: {},
    defaultView: { ResizeObserver: FakeObserver },
  }
  const factory = new Function('deps', `
    let alive = true
    let innerRO = null
    const {
      frame, pagePx, contentH, H_PAD, lockInnerScroll, readContentBottom,
      fontsReady, nextTick, fit,
    } = deps
    ${grabFn('disconnectInnerRO')}
    ${grabFn('measure')}
    return {
      measure,
      unmount() {
        alive = false
        disconnectInnerRO()
      },
    }
  `)
  const page = factory({
    frame: { value: { contentDocument: document } },
    pagePx,
    contentH,
    H_PAD: 2,
    lockInnerScroll() {},
    readContentBottom: () => bottom,
    fontsReady: () => fonts.promise,
    nextTick: (callback) => { scheduled.push(callback) },
    fit() {},
  })
  return {
    ...page,
    contentH,
    scheduled,
    observers,
    setBottom(value) { bottom = value },
    resolveFonts() { fonts.resolve() },
  }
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

console.log('== 打印预览：离页后的异步测量回调 ==')

await test('字体晚回：离页后不再改内容高度或重排 fit', async () => {
  const page = makePage()
  page.measure()
  assert.equal(page.contentH.value, 100)
  assert.equal(page.scheduled.length, 1)
  page.unmount()
  page.setBottom(300)
  page.resolveFonts()
  await Promise.resolve()
  await Promise.resolve()
  assert.equal(page.contentH.value, 100)
  assert.equal(page.scheduled.length, 1, '离页后字体回包仍排队了 fit')
})

await test('内部观察器回调晚到：离页后不再把旧预览撑高', async () => {
  const page = makePage()
  page.measure()
  assert.equal(page.observers.length, 1)
  page.unmount()
  page.setBottom(300)
  page.observers[0].callback()
  assert.equal(page.contentH.value, 100)
})

await test('iframe load 在卸页后才触发：不再新建内部观察器', () => {
  const page = makePage()
  page.unmount()
  page.measure()
  assert.equal(page.observers.length, 0)
})

await test('卸载钩子标记失活并保留观察器清理', () => {
  const unmount = PAGE.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到打印预览的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /ro\?\.disconnect\(\)/)
  assert.match(unmount[0], /disconnectInnerRO\(\)/)
})

console.log(`OK  print_preview_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
