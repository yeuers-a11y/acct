/**
 * 打印模板预览请求的页面上下文。
 *
 * 切账套、范围或模板时，旧预览必须立即失效；即使新的预览还在防抖或
 * 模板详情请求中，旧响应也不能把上一页纸面写回来。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/print/PrintTemplate.vue', import.meta.url), 'utf8')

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
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return PAGE.slice(match.index, index + 1)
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

function ref(value) {
  return { value }
}

function makeHarness(handlers = {}) {
  const calls = { previews: [], details: [], normalized: 0 }
  const store = { bookId: 1, currentYear: 2026 }
  const scope = ref('VOUCHER')
  const templateId = ref(11)
  const tpl = ref({ title: { text: '旧模板' } })
  const savedSnapshot = ref('')
  const selectedId = ref('old')
  const activeSlot = ref(0)
  const previewSubjectId = ref(1)
  const previewFromSubjectId = ref(null)
  const previewToSubjectId = ref(null)
  const previewReportId = ref(null)
  const previewPeriodId = ref(202612)
  const fromPeriodId = ref(null)
  const previewRangeSubjects = ref([])
  const previewHtml = ref('')
  const previewError = ref('')
  const previewing = ref(false)
  const printApi = {
    previewHtml(...args) {
      calls.previews.push(args)
      return (handlers.preview || (async () => '<p>新预览</p>'))(...args)
    },
    templateDetail(...args) {
      calls.details.push(args)
      return (handlers.detail || (async () => ({ content: { title: { text: '新模板' } } })))(...args)
    },
  }
  const functions = new Function('deps', `
    let previewToken = 0
    let previewTimer = null
    const {
      store, scope, templateId, tpl, savedSnapshot, selectedId, activeSlot,
      previewSubjectId, previewFromSubjectId, previewToSubjectId, previewReportId,
      previewPeriodId, fromPeriodId, previewRangeSubjects,
      previewHtml, previewError, previewing, printApi,
      invalidateTemplateDetail, runTemplateDetail, isTemplateDetailStale,
      EMPTY_TPL, clone, ensureLedgerBook, normalize, migrateVoucherVisibility,
    } = deps
    ${[
      'invalidatePreview', 'previewPayload', 'schedulePreview',
      'refreshPreview', 'loadTemplate',
    ].map(grabFn).join('\n')}
    return {
      invalidatePreview,
      schedulePreview,
      refreshPreview,
      loadTemplate,
      stopTimer() { clearTimeout(previewTimer) },
    }
  `)({
    store,
    scope,
    templateId,
    tpl,
    savedSnapshot,
    selectedId,
    activeSlot,
    previewSubjectId,
    previewFromSubjectId,
    previewToSubjectId,
    previewReportId,
    previewPeriodId,
    fromPeriodId,
    previewRangeSubjects,
    previewHtml,
    previewError,
    previewing,
    printApi,
    invalidateTemplateDetail() {},
    runTemplateDetail: (task) => task(),
    isTemplateDetailStale: () => false,
    EMPTY_TPL: {},
    clone: (value) => JSON.parse(JSON.stringify(value)),
    ensureLedgerBook() {},
    normalize() { calls.normalized += 1 },
    migrateVoucherVisibility() {},
  })
  return {
    ...functions,
    calls,
    store,
    scope,
    templateId,
    tpl,
    savedSnapshot,
    previewHtml,
    previewError,
    previewing,
  }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

console.log('== 预览响应归属 ==')

await test('当前上下文返回时正常写入预览并结束渲染态', async () => {
  const page = makeHarness()
  await page.refreshPreview()

  assert.deepEqual(page.calls.previews[0].slice(0, 1), [1])
  assert.equal(page.previewHtml.value, '<p>新预览</p>')
  assert.equal(page.previewError.value, '')
  assert.equal(page.previewing.value, false)
})

await test('请求在途切账套，旧预览即使没被主动作废也不能落页', async () => {
  const reply = deferred()
  const page = makeHarness({ preview: () => reply.promise })
  const running = page.refreshPreview()

  page.store.bookId = 2
  reply.resolve('<p>旧账套</p>')
  await running

  assert.equal(page.previewHtml.value, '')
  assert.equal(page.previewing.value, false)
})

await test('主动作废旧预览后，成功和失败响应都不改当前错误与纸面', async () => {
  for (const outcome of ['resolve', 'reject']) {
    const reply = deferred()
    const page = makeHarness({ preview: () => reply.promise })
    const running = page.refreshPreview()
    page.invalidatePreview(true)
    page.previewHtml.value = '<p>新结果</p>'
    page.previewError.value = '新的错误'
    if (outcome === 'resolve') reply.resolve('<p>旧结果</p>')
    else reply.reject(new Error('旧请求失败'))
    await running

    assert.equal(page.previewHtml.value, '<p>新结果</p>')
    assert.equal(page.previewError.value, '新的错误')
    assert.equal(page.previewing.value, false)
  }
})

await test('安排下一次预览时立即作废在途请求，但保留已显示的草稿结果', async () => {
  const reply = deferred()
  const page = makeHarness({ preview: () => reply.promise })
  page.previewHtml.value = '<p>当前草稿</p>'
  const running = page.refreshPreview()

  page.schedulePreview(100000)
  reply.resolve('<p>迟到的旧草稿</p>')
  await running

  assert.equal(page.previewHtml.value, '<p>当前草稿</p>')
  assert.equal(page.previewing.value, false)
  page.stopTimer()
})

await test('切换模板一开始就清掉旧预览，详情等待期间旧响应也回不来', async () => {
  const oldPreview = deferred()
  const detail = deferred()
  const page = makeHarness({
    preview: () => oldPreview.promise,
    detail: () => detail.promise,
  })
  page.previewHtml.value = '<p>旧模板预览</p>'
  page.previewing.value = true
  const runningPreview = page.refreshPreview()
  page.templateId.value = 12
  const loading = page.loadTemplate(12)

  assert.equal(page.previewHtml.value, '')
  assert.equal(page.previewing.value, false)
  oldPreview.resolve('<p>旧模板迟到预览</p>')
  await runningPreview
  assert.equal(page.previewHtml.value, '')

  detail.resolve({ content: { title: { text: '新模板' } } })
  assert.equal(await loading, true)
  assert.equal(page.tpl.value.title.text, '新模板')
  assert.equal(page.savedSnapshot.value, '{"title":{"text":"新模板"}}')
  assert.equal(page.calls.normalized, 1)
})

await test('未选账套时不发空账套请求，也不伪造新结果', async () => {
  const page = makeHarness()
  page.store.bookId = 0
  page.previewHtml.value = '<p>上一本账</p>'

  await page.refreshPreview()

  assert.equal(page.calls.previews.length, 0)
  assert.equal(page.previewHtml.value, '<p>上一本账</p>')
})

console.log('\n== 接入点 ==')

await test('切账套、切期间和卸载时都会立即作废预览', () => {
  assert.match(
    PAGE,
    /watch\(\(\) => previewPeriodId\.value, \(\) => schedulePreview\(0, true\)\)/
  )
  assert.match(
    PAGE,
    /watch\(\(\) => store\.bookId, async \(\) => \{\n  invalidatePreview\(true\)/
  )
  assert.match(
    PAGE,
    /onBeforeUnmount\(\(\) => \{\n  viewAlive = false\n  clearTimeout\(previewTimer\)\n  invalidatePreview\(\)/
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  print_template_preview_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
