import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/components/print/PrintStage.vue', import.meta.url), 'utf8')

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
  const pageH = { value: 100 }
  const pageW = { value: 100 }
  const scale = { value: 1 }
  const fitMode = { value: true }
  const fonts = deferred()
  const scheduled = []
  const observers = []
  let bottom = 0
  let slices = 0
  class FakeObserver {
    constructor(callback) {
      this.callback = callback
      observers.push(this)
    }
    observe() {}
    disconnect() {}
  }
  const document = {
    body: {},
    querySelector: () => null,
    defaultView: { ResizeObserver: FakeObserver },
  }
  const factory = new Function('deps', `
    let alive = true
    let innerRO = null
    const {
      frame, pageH, pageW, scale, fitMode, contentH, H_PAD,
      lockInnerScroll, readContentBottom, sliceSheets, readPages, readHotspots,
      sameList, pageTops, pageHeights, pageCount, activePage, emit, previewNote,
      availBox, fontsReady, nextTick,
    } = deps
    ${grabFn('disconnectInnerRO')}
    ${grabFn('fit')}
    ${grabFn('measure')}
    return {
      fit,
      measure,
      unmount() {
        alive = false
        disconnectInnerRO()
      },
    }
  `)
  const page = factory({
    frame: { value: { contentDocument: document } },
    pageH,
    pageW,
    scale,
    fitMode,
    contentH,
    H_PAD: 2,
    lockInnerScroll() {},
    readContentBottom: () => bottom,
    sliceSheets() { slices += 1 },
    readPages: () => ({ count: 1, tops: [0], heights: [100] }),
    readHotspots() {},
    sameList: () => true,
    pageTops: { value: [0] },
    pageHeights: { value: [] },
    pageCount: { value: 1 },
    activePage: { value: 1 },
    emit() {},
    previewNote: { value: '' },
    availBox: () => ({ w: 1000, h: 800 }),
    fontsReady: () => fonts.promise,
    nextTick: (callback) => { scheduled.push(callback) },
  })
  return {
    ...page,
    contentH,
    scale,
    scheduled,
    observers,
    setBottom(value) { bottom = value },
    resolveFonts() { fonts.resolve() },
    slices() { return slices },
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

console.log('== 打印舞台：离页后的异步测量与自适应 ==')

await test('字体晚回：离页后不再改高度或重排 fit', async () => {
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
  assert.equal(page.scheduled.length, 1)
})

await test('内部观察器回调晚到：离页后不再改写页面高度', async () => {
  const page = makePage()
  page.measure()
  page.unmount()
  page.setBottom(300)
  page.observers[0].callback()
  assert.equal(page.contentH.value, 100)
})

await test('iframe load 在卸页后才触发：不再切页或新建观察器', () => {
  const page = makePage()
  page.unmount()
  page.measure()
  assert.equal(page.observers.length, 0)
  assert.equal(page.slices(), 0)
})

await test('排队的 fit 在离页后执行：不再改旧缩放比', () => {
  const page = makePage()
  page.unmount()
  page.fit()
  assert.equal(page.scale.value, 1)
})

await test('卸载钩子标记失活并保留观察器清理', () => {
  const unmount = PAGE.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到打印舞台的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /ro\?\.disconnect\(\)/)
  assert.match(unmount[0], /disconnectInnerRO\(\)/)
})

console.log(`OK  print_stage_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
