/**
 * 报表列名 / 项目名的内联编辑落库顺序与失败回滚。
 *
 * 同一字段连续失焦时，请求必须按输入顺序串行，不能先发后到覆盖新值；
 * 只有最新一次写入失败且页面仍在原报表时才恢复上一份已保存文字。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/report/ReportView.vue', import.meta.url), 'utf8')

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

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeHarness(handlers = {}) {
  const calls = { updates: [], cols: [] }
  const templateId = ref(11)
  const store = { bookId: 7 }
  const data = ref({
    cols: [{ col_no: 1, label: '旧列名' }],
    rows: [{
      row_no: 3,
      label: '旧项目名',
      style: { line_right: 3, indent_right: 1, label_right: '旧右项目名' },
    }],
  })
  const api = {
    updateRow(...args) {
      calls.updates.push(args)
      return (handlers.updateRow || (async () => ({})))(...args)
    },
    updateCol(...args) {
      calls.cols.push(args)
      return (handlers.updateCol || (async () => ({})))(...args)
    },
  }
  const functions = new Function('deps', `
    let viewAlive = true
    const savedLabelValues = new WeakMap()
    const labelWriteChains = new Map()
    const labelWriteSequence = new Map()
    const { templateId, store, data, api } = deps
    ${['currentReportSelection', 'sameReportSelection'].map(grabFn).join('\n')}
    ${[
      'rememberSavedLabels', 'enqueueLabelWrite',
      'saveSideLabel', 'renameCol',
    ].map(grabFn).join('\n')}
    return {
      rememberSavedLabels,
      saveSideLabel,
      renameCol,
      unmount() { viewAlive = false },
    }
  `)({ templateId, store, data, api })
  return { ...functions, calls, templateId, store, data }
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

console.log('== 项目名 ==')

await test('右栏提交整份样式快照，保留行次和缩进', async () => {
  const page = makeHarness()
  page.rememberSavedLabels(page.data.value)
  const row = page.data.value.rows[0]
  row.style = { ...row.style, label_right: '新右项目名' }

  await page.saveSideLabel(row, 1, '新右项目名')

  assert.deepEqual(page.calls.updates[0], [
    11, 3,
    { style: { line_right: 3, indent_right: 1, label_right: '新右项目名' } },
    7,
  ])
})

await test('同一项目名连续失焦时按输入顺序串行提交', async () => {
  const gates = [deferred(), deferred()]
  let count = 0
  const page = makeHarness({
    updateRow: () => gates[count++].promise,
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '第一次'
  const first = page.saveSideLabel(row, 0, '第一次')
  await waitUntil(() => page.calls.updates.length === 1, '没有发出第一次保存')

  row.label = '第二次'
  const second = page.saveSideLabel(row, 0, '第二次')
  assert.equal(page.calls.updates.length, 1)
  gates[0].resolve({})
  await waitUntil(() => page.calls.updates.length === 2, '第一次完成后没有发第二次')
  gates[1].resolve({})
  await Promise.all([first, second])

  assert.deepEqual(page.calls.updates.map((args) => args[2].label), ['第一次', '第二次'])
})

await test('最新项目名保存失败时恢复上一份已保存文字', async () => {
  const page = makeHarness({
    updateRow: async () => { throw new Error('失败') },
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '没保存上的名字'
  await page.saveSideLabel(row, 0, '没保存上的名字')

  assert.equal(row.label, '旧项目名')
  assert.deepEqual(page.calls.updates[0][2], { label: '没保存上的名字' })
})

await test('前一次失败但后一次仍在排队时，不回滚用户刚输入的新值', async () => {
  const gates = [deferred(), deferred()]
  let count = 0
  const page = makeHarness({
    updateRow: () => gates[count++].promise,
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '第一次'
  const first = page.saveSideLabel(row, 0, '第一次')
  await waitUntil(() => page.calls.updates.length === 1, '没有发出第一次保存')
  row.label = '第二次'
  const second = page.saveSideLabel(row, 0, '第二次')

  gates[0].reject(new Error('第一次失败'))
  await waitUntil(() => page.calls.updates.length === 2, '第二次没有继续发出')
  assert.equal(row.label, '第二次')
  gates[1].resolve({})
  await Promise.all([first, second])
  assert.equal(row.label, '第二次')
})

await test('项目名保存失败时，不覆盖仍在输入且尚未失焦的下一版', async () => {
  const gate = deferred()
  const page = makeHarness({
    updateRow: () => gate.promise,
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '正在保存的一版'
  const saving = page.saveSideLabel(row, 0, '正在保存的一版')
  await waitUntil(() => page.calls.updates.length === 1, '没有发出项目名保存')

  row.label = '还没失焦的下一版'
  gate.reject(new Error('失败'))
  await saving

  assert.equal(row.label, '还没失焦的下一版')
})

await test('右项目名保存失败时，不覆盖尚未失焦的新草稿', async () => {
  const gate = deferred()
  const page = makeHarness({
    updateRow: () => gate.promise,
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.style = { ...row.style, label_right: '正在保存的一版' }
  const saving = page.saveSideLabel(row, 1, '正在保存的一版')
  await waitUntil(() => page.calls.updates.length === 1, '没有发出右项目名保存')

  row.style = { ...row.style, label_right: '还没失焦的下一版' }
  gate.reject(new Error('失败'))
  await saving

  assert.equal(row.style.label_right, '还没失焦的下一版')
})

await test('排队中的项目名写入遇到报表重载时不再提交旧行', async () => {
  const gates = [deferred(), deferred()]
  let count = 0
  const page = makeHarness({
    updateRow: () => gates[count++].promise,
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '第一次'
  const first = page.saveSideLabel(row, 0, '第一次')
  await waitUntil(() => page.calls.updates.length === 1, '没有发出第一次保存')

  row.label = '第二次'
  const second = page.saveSideLabel(row, 0, '第二次')
  page.data.value = {
    cols: page.data.value.cols,
    rows: [{ row_no: 3, label: '重载后的项目名', style: {} }],
  }
  gates[0].resolve({})
  await Promise.all([first, second])

  assert.equal(page.calls.updates.length, 1)
})

await test('成功保存会成为下一份回滚基线', async () => {
  let count = 0
  const page = makeHarness({
    updateRow: async () => {
      if (count++ === 1) throw new Error('第二次失败')
      return {}
    },
  })
  const row = page.data.value.rows[0]
  page.rememberSavedLabels(page.data.value)
  row.label = '已保存的新名字'
  await page.saveSideLabel(row, 0, '已保存的新名字')

  row.label = '又没存上'
  await page.saveSideLabel(row, 0, '又没存上')
  assert.equal(row.label, '已保存的新名字')
})

console.log('\n== 列名 ==')

await test('同一列连续改名按顺序提交，失败后恢复最后保存值', async () => {
  const gates = [deferred(), deferred(), deferred()]
  let count = 0
  const page = makeHarness({
    updateCol: () => gates[count++].promise,
  })
  const col = page.data.value.cols[0]
  page.rememberSavedLabels(page.data.value)
  col.label = '新列一'
  const first = page.renameCol(col, '新列一')
  await waitUntil(() => page.calls.cols.length === 1, '没有发出第一次改名')
  col.label = '新列二'
  const second = page.renameCol(col, '新列二')
  gates[0].resolve({})
  await waitUntil(() => page.calls.cols.length === 2, '第一次成功后没有发第二次')
  gates[1].reject(new Error('失败'))
  await Promise.all([first, second])

  assert.deepEqual(page.calls.cols.map((args) => args[2].label), ['新列一', '新列二'])
  assert.equal(col.label, '新列一')
})

await test('列名请求失败后页面已卸载，不再改旧实例文字', async () => {
  const page = makeHarness({
    updateCol: async () => { throw new Error('失败') },
  })
  const col = page.data.value.cols[0]
  page.rememberSavedLabels(page.data.value)
  col.label = '失败的新列名'
  page.unmount()
  await page.renameCol(col, '失败的新列名')

  assert.equal(col.label, '失败的新列名')
})

await test('列名保存失败不覆盖仍在输入的新名称', async () => {
  const gate = deferred()
  const page = makeHarness({
    updateCol: () => gate.promise,
  })
  const col = page.data.value.cols[0]
  page.rememberSavedLabels(page.data.value)
  col.label = '正在保存的列名'
  const saving = page.renameCol(col, '正在保存的列名')
  await waitUntil(() => page.calls.cols.length === 1, '没有发出列名保存')

  col.label = '还没失焦的新列名'
  gate.reject(new Error('失败'))
  await saving

  assert.equal(col.label, '还没失焦的新列名')
})

await test('排队中的列名写入遇到报表重载时不再提交旧列', async () => {
  const gates = [deferred(), deferred()]
  let count = 0
  const page = makeHarness({
    updateCol: () => gates[count++].promise,
  })
  const col = page.data.value.cols[0]
  page.rememberSavedLabels(page.data.value)
  col.label = '第一次'
  const first = page.renameCol(col, '第一次')
  await waitUntil(() => page.calls.cols.length === 1, '没有发出第一次改名')

  col.label = '第二次'
  const second = page.renameCol(col, '第二次')
  page.data.value = {
    cols: [{ col_no: 1, label: '重载后的列名' }],
    rows: page.data.value.rows,
  }
  gates[0].resolve({})
  await Promise.all([first, second])

  assert.equal(page.calls.cols.length, 1)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  report_inline_label_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
