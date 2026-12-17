/**
 * 打印模板页切换范围、模板和账套时的回填竞态。
 *
 * 较早发起的模板详情、模板列表或预览基础数据，即使晚回来，也不能覆盖
 * 当前范围/账套；新账套的报表模板列表还要清掉上一本账遗留的报表 id。
 */
import { createServer } from 'vite'
import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const VIEW = fs.readFileSync(
  new URL('../src/views/print/PrintTemplate.vue', import.meta.url), 'utf8')

const server = await createServer({
  root: ROOT, logLevel: 'error',
  server: { middlewareMode: true },
  optimizeDeps: { noDiscovery: true, include: [] },
})
const { useLatestLoad } = await server.ssrLoadModule('/src/composables/useLatestLoad.js')
after(() => server.close())

function matchBracket(src, start, open, close) {
  let depth = 0
  let quote = null
  let index = start
  while (index < src.length) {
    const char = src[index]
    if (quote) {
      if (char === '\\') {
        index += 2
        continue
      }
      if (char === quote) quote = null
      index++
      continue
    }
    if (char === '/' && src[index + 1] === '/') {
      const newline = src.indexOf('\n', index)
      index = newline === -1 ? src.length : newline
      continue
    }
    if (char === '/' && src[index + 1] === '*') {
      const end = src.indexOf('*/', index + 2)
      index = end === -1 ? src.length : end + 2
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      index++
      continue
    }
    if (char === open) depth++
    else if (char === close && --depth === 0) return index
    index++
  }
  return -1
}

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(VIEW)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const start = match.index
  const parameterEnd = matchBracket(VIEW, VIEW.indexOf('(', start), '(', ')')
  const bodyStart = VIEW.indexOf('{', parameterEnd)
  const bodyEnd = matchBracket(VIEW, bodyStart, '{', '}')
  assert.ok(parameterEnd !== -1 && bodyStart !== -1 && bodyEnd !== -1,
    `${name} 的函数体没有配平`)
  return VIEW.slice(start, bodyEnd + 1)
}

const LOADERS = [
  'loadTemplates',
  'loadTemplate',
  'loadPreviewData',
].map(grabFn).join('\n')

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function harness(over = {}) {
  const listGuard = useLatestLoad('print/template-list-test')
  const detailGuard = useLatestLoad('print/template-detail-test')
  const previewGuard = useLatestLoad('print/preview-data-test')
  const deps = {
    store: { bookId: 1, currentYear: 2026 },
    scope: { value: 'VOUCHER' },
    templateId: { value: 10 },
    list: { value: [] },
    tpl: { value: {} },
    savedSnapshot: { value: '' },
    selectedId: { value: 'old' },
    activeSlot: { value: 1 },
    meta: {
      value: {
        defaults: {
          VOUCHER: { title: { text: '凭证内置' } },
          BALANCE: { title: { text: '余额表内置' } },
        },
      },
    },
    subjects: { value: [] },
    reports: { value: [] },
    previewSubjectId: { value: 99 },
    previewReportId: { value: 99 },
    previewHtml: { value: '' },
    previewError: { value: '' },
    invalidatePreview: () => {},
    runTemplateList: listGuard.run,
    isTemplateListStale: listGuard.isStale,
    invalidateTemplateList: listGuard.invalidate,
    runTemplateDetail: detailGuard.run,
    isTemplateDetailStale: detailGuard.isStale,
    invalidateTemplateDetail: detailGuard.invalidate,
    runPreviewData: previewGuard.run,
    isPreviewDataStale: previewGuard.isStale,
    invalidatePreviewData: previewGuard.invalidate,
    printApi: {
      templates: async () => [],
      templateDetail: async () => ({ content: {} }),
    },
    EMPTY_TPL: {},
    reportApi: { templates: async () => [] },
    subjectApi: { subjectTree: async () => [] },
    clone: (value) => JSON.parse(JSON.stringify(value)),
    ensureLedgerBook: () => {},
    normalize: () => {},
    migrateVoucherVisibility: () => {},
    resetPreviewSubjectRange: () => {},
    ...over,
  }
  const page = new Function('deps', `
    const {
      store, scope, templateId, list, tpl, savedSnapshot, selectedId, activeSlot,
      meta, subjects, reports, previewSubjectId, previewReportId,
      previewHtml, previewError, invalidatePreview,
      runTemplateList, isTemplateListStale, invalidateTemplateList,
      runTemplateDetail, isTemplateDetailStale, invalidateTemplateDetail,
      runPreviewData, isPreviewDataStale, invalidatePreviewData,
      printApi, EMPTY_TPL, reportApi, subjectApi, clone, ensureLedgerBook, normalize,
      migrateVoucherVisibility, resetPreviewSubjectRange,
    } = deps
    let previewTimer = null
    ${LOADERS}
    return { loadTemplates, loadTemplate, loadPreviewData }
  `)(deps)
  return { ...deps, ...page }
}

test('连续切范围时，旧模板详情不能覆盖当前版式', async () => {
  const oldReply = deferred()
  const newReply = deferred()
  const page = harness({
    printApi: {
      templates: async () => [],
      templateDetail: (_bookId, id) => id === 10 ? oldReply.promise : newReply.promise,
    },
  })

  const oldRun = page.loadTemplate(10)
  page.scope.value = 'LEDGER'
  page.templateId.value = 20
  const newRun = page.loadTemplate(20)
  newReply.resolve({ content: { title: { text: '新范围模板' } } })
  await newRun
  oldReply.resolve({ content: { title: { text: '旧范围模板' } } })
  await oldRun

  assert.equal(page.tpl.value.title.text, '新范围模板')
  assert.match(page.savedSnapshot.value, /新范围模板/)
})

test('切到只有内置版式的范围时，在途的旧详情也不能回来覆盖', async () => {
  const oldReply = deferred()
  const page = harness({
    printApi: {
      templates: async () => [],
      templateDetail: () => oldReply.promise,
    },
  })

  const oldRun = page.loadTemplate(10)
  page.scope.value = 'BALANCE'
  page.templateId.value = 0
  await page.loadTemplate(0)
  oldReply.resolve({ content: { title: { text: '迟到的旧模板' } } })
  await oldRun

  assert.equal(page.tpl.value.title.text, '余额表内置')
})

test('换账套时旧模板列表不能覆盖新账套，模板详情也有独立代次', async () => {
  const oldList = deferred()
  const newList = deferred()
  const page = harness({
    printApi: {
      templates: (bookId) => bookId === 1 ? oldList.promise : newList.promise,
      templateDetail: async () => ({ content: {} }),
    },
  })

  const oldRun = page.loadTemplates()
  page.store.bookId = 2
  const newRun = page.loadTemplates()
  newList.resolve([{ id: 20, scope: 'VOUCHER' }])
  await newRun
  oldList.resolve([{ id: 10, scope: 'VOUCHER' }])
  await oldRun

  assert.deepEqual(page.list.value, [{ id: 20, scope: 'VOUCHER' }])
})

test('预览基础数据并发回填时，旧账套科目和报表不能覆盖新账套', async () => {
  const oldSubjects = deferred()
  const oldReports = deferred()
  const page = harness({
    previewSubjectId: { value: 0 },
    previewReportId: { value: 99 },
    subjectApi: {
      subjectTree: (bookId) => bookId === 1
        ? oldSubjects.promise
        : Promise.resolve([{ id: 2, code: '2001', name: '新账套科目', active: true }]),
    },
    reportApi: {
      templates: (bookId) => bookId === 1
        ? oldReports.promise
        : Promise.resolve([{ id: 200, name: '新账套报表' }]),
    },
  })

  const oldRun = page.loadPreviewData()
  page.store.bookId = 2
  const newRun = page.loadPreviewData()
  await newRun
  oldSubjects.resolve([{ id: 1, code: '1001', name: '旧账套科目', active: true }])
  oldReports.resolve([{ id: 100, name: '旧账套报表' }])
  await oldRun

  assert.deepEqual(page.subjects.value.map((item) => item.name), ['新账套科目'])
  assert.deepEqual(page.reports.value.map((item) => item.name), ['新账套报表'])
  assert.equal(page.previewReportId.value, 200,
    '旧账套遗留的报表 id 没有随新账套列表切换')
})
