/**
 * 打印弹窗初始化请求的上下文。
 *
 * 关闭重开或换成另一套模板范围后，旧模板列表晚回不能覆盖当前列表与选中
 * 模板，也不能再补发一趟旧范围的预览。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const DIALOG = fs.readFileSync(
  new URL('../src/components/PrintDialog.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(DIALOG)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = DIALOG.indexOf('{', DIALOG.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < DIALOG.length; index++) {
    const char = DIALOG[index]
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
    if (char === '}' && --depth === 0) return DIALOG.slice(match.index, index + 1)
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

function makeHarness(loadTemplates) {
  const calls = { previews: 0, templateLoads: 0 }
  const deps = {
    props: { bookId: 7, scope: 'VOUCHER', initialTemplateId: 11 },
    visible: { value: true },
    error: { value: '' },
    html: { value: '' },
    templateId: { value: null },
    printDate: { value: '' },
    papers: { value: [{ value: 'A4' }] },
    defaultTemplates: {
      value: { VOUCHER: { orientation: 'portrait' }, LEDGER: { orientation: 'landscape' } },
    },
    invoicePageLimit: { value: 200 },
    tplList: { value: [] },
    defId: { value: null },
    orientation: { value: 'portrait' },
    loading: { value: false },
    templateMeta: async () => ({ papers: [{ value: 'A4' }], defaults: {} }),
    loadTemplates: (...args) => {
      calls.templateLoads += 1
      return loadTemplates(...args)
    },
    pickPapers: (papers) => papers,
    sharedEffectiveDefault: (list) => list[0]?.id ?? null,
    showBuiltinTemplate: () => false,
    orientationOf: (template) => template?.content?.orientation || 'portrait',
    nextTick: async () => {},
    refreshPreview: async () => { calls.previews += 1 },
  }
  const functions = new Function('deps', `
    const {
      props, visible, error, html, templateId, printDate, papers, defaultTemplates,
      invoicePageLimit, tplList, defId, orientation, loading, templateMeta,
      loadTemplates, pickPapers, sharedEffectiveDefault, showBuiltinTemplate,
      orientationOf, nextTick, refreshPreview,
    } = deps
    let initializing = false
    let initSeq = 0
    let token = 0
    let previewController
    ${['stopPreview', 'init', 'initTemplates'].map(grabFn).join('\n')}
    return {
      init,
      stopPreview,
      initializing: () => initializing,
    }
  `)(deps)
  return { ...deps, calls, functions }
}

test('关闭重开后，旧模板列表和旧预览不能覆盖新上下文', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  const page = makeHarness((bookId) => {
    assert.equal(bookId, 7)
    return page.calls.templateLoads === 1 ? oldReply.promise : newReply.promise
  })

  const oldRun = page.functions.init()
  page.props.scope = 'LEDGER'
  page.props.initialTemplateId = 22
  const newRun = page.functions.init()
  assert.equal(page.calls.templateLoads, 2)
  assert.equal(page.functions.initializing(), true)

  newReply.resolve([
    { id: 22, scope: 'LEDGER', content: { orientation: 'landscape' } },
  ])
  assert.equal(await newRun, true)
  assert.equal(page.templateId.value, 22)
  assert.equal(page.orientation.value, 'landscape')
  assert.equal(page.calls.previews, 1)

  oldReply.resolve([
    { id: 11, scope: 'VOUCHER', content: { orientation: 'portrait' } },
  ])
  assert.equal(await oldRun, false)
  assert.deepEqual(page.tplList.value.map((item) => item.id), [22])
  assert.equal(page.templateId.value, 22)
  assert.equal(page.calls.previews, 1)
})

test('初始化在途时关闭弹窗，旧响应不能回填模板或触发预览', async () => {
  const reply = deferred()
  const page = makeHarness(() => reply.promise)
  const running = page.functions.init()
  page.functions.stopPreview()
  page.visible.value = false
  reply.resolve([
    { id: 11, scope: 'VOUCHER', content: { orientation: 'portrait' } },
  ])

  assert.equal(await running, false)
  assert.equal(page.templateId.value, null)
  assert.equal(page.calls.previews, 0)
  assert.equal(page.functions.initializing(), false)
})
