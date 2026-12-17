/**
 * 凭证列表删除动作的账套上下文与重复提交保护。
 *
 * 删除按钮在确认框和接口请求期间都要锁定当前动作；确认后切换账套不能再
 * 请求新账套，服务端删除成功后也不能等列表刷新才清掉旧行。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/VoucherList.vue', import.meta.url), 'utf8')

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

const REMOVE_SRC = grabFn('removeOne')

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function harness(over = {}) {
  const calls = { confirm: 0, remove: [], load: 0 }
  const said = { success: [], warning: [] }
  const deps = {
    store: { bookId: 1 },
    isLocked: () => false,
    deletingId: { value: null },
    selection: { value: [{ id: 9 }, { id: 10 }] },
    rows: { value: [{ id: 9, voucher_no: '记-0009' }, { id: 10, voucher_no: '记-0010' }] },
    total: { value: 2 },
    ElMessageBox: {
      confirm: async () => {
        calls.confirm++
        return true
      },
    },
    ElMessage: {
      success: (text) => said.success.push(text),
      warning: (text) => said.warning.push(text),
    },
    api: {
      deleteVoucher: async (bookId, id) => {
        calls.remove.push({ bookId, id })
      },
    },
    load: async () => { calls.load++ },
    ...over,
  }
  const removeOne = new Function('deps', `
    const {
      store, isLocked, deletingId, selection, rows, total,
      ElMessageBox, ElMessage, api, load,
    } = deps
    let alive = true
    ${REMOVE_SRC}
    return {
      removeOne,
      unmount() { alive = false },
    }
  `)(deps)
  return {
    ...deps, ...deps.ElMessageBox, removeOne: removeOne.removeOne,
    unmount: removeOne.unmount, calls, said,
  }
}

const ROW = { id: 9, voucher_no: '记-0009', status: 'DRAFT' }

test('确认框打开期间换账套，确认后不再删除旧行', async () => {
  const confirm = deferred()
  const page = harness({
    ElMessageBox: {
      confirm: () => {
        page.calls.confirm++
        return confirm.promise
      },
    },
  })

  const request = page.removeOne(ROW)
  assert.equal(page.deletingId.value, 9)
  page.store.bookId = 2
  page.rows.value = [{ id: 20 }]
  page.selection.value = [{ id: 20 }]
  page.total.value = 1
  confirm.resolve(true)
  await request

  assert.equal(page.calls.confirm, 1)
  assert.deepEqual(page.calls.remove, [])
  assert.deepEqual(page.rows.value, [{ id: 20 }])
  assert.deepEqual(page.selection.value, [{ id: 20 }])
  assert.equal(page.total.value, 1)
  assert.equal(page.deletingId.value, null)
  assert.match(page.said.warning[0], /账套已切换，未删除凭证/)
})

test('删除成功后先移除旧行，再等待列表刷新，刷新期间不能再次提交', async () => {
  const loadStarted = deferred()
  const loadReply = deferred()
  const page = harness({
    load: () => {
      page.calls.load++
      loadStarted.resolve()
      return loadReply.promise
    },
  })

  const request = page.removeOne(ROW)
  await loadStarted.promise

  assert.equal(page.deletingId.value, 9)
  assert.deepEqual(page.rows.value, [{ id: 10, voucher_no: '记-0010' }])
  assert.deepEqual(page.selection.value, [{ id: 10 }])
  assert.equal(page.total.value, 1)

  await page.removeOne(ROW)
  assert.equal(page.calls.confirm, 1, '刷新尚未结束时又弹出了第二次删除确认')

  loadReply.resolve()
  await request
  assert.equal(page.deletingId.value, null)
})

test('删除请求在途换账套，仍向发起账套落库且不覆盖新页面', async () => {
  const started = deferred()
  const reply = deferred()
  const page = harness({
    api: {
      deleteVoucher: (bookId, id) => {
        page.calls.remove.push({ bookId, id })
        started.resolve()
        return reply.promise
      },
    },
  })

  const request = page.removeOne(ROW)
  await started.promise
  page.store.bookId = 2
  page.rows.value = [{ id: 20 }]
  page.selection.value = [{ id: 20 }]
  page.total.value = 1
  reply.resolve()
  await request

  assert.deepEqual(page.calls.remove, [{ bookId: 1, id: 9 }])
  assert.equal(page.calls.load, 0)
  assert.deepEqual(page.rows.value, [{ id: 20 }])
  assert.equal(page.total.value, 1)
  assert.match(page.said.success[0], /已在原账套删除凭证 记-0009/)
  assert.equal(page.deletingId.value, null)
})

test('删除失败或取消后释放按钮，不提前移除列表中仍在的凭证', async () => {
  const page = harness({
    ElMessageBox: { confirm: async () => { throw new Error('cancel') } },
  })
  await page.removeOne(ROW)
  assert.equal(page.calls.remove.length, 0)
  assert.equal(page.rows.value.length, 2)
  assert.equal(page.deletingId.value, null)

  page.ElMessageBox.confirm = async () => true
  page.api.deleteVoucher = async () => { throw new Error('500') }
  await assert.rejects(() => page.removeOne(ROW), /500/)
  assert.equal(page.rows.value.length, 2)
  assert.equal(page.total.value, 2)
  assert.equal(page.deletingId.value, null)
})

test('删除确认框等待期间离页，不再发出删除凭证请求', async () => {
  const confirm = deferred()
  const page = harness({
    ElMessageBox: {
      confirm: () => {
        page.calls.confirm++
        return confirm.promise
      },
    },
  })
  const request = page.removeOne(ROW)
  page.unmount()
  confirm.resolve(true)
  await request

  assert.deepEqual(page.calls.remove, [])
  assert.equal(page.said.success.length, 0)
  assert.equal(page.deletingId.value, null)
})

test('删除请求离页后不再提示、改旧列表或刷新页面', async () => {
  const started = deferred()
  const reply = deferred()
  const page = harness({
    api: {
      deleteVoucher: (bookId, id) => {
        page.calls.remove.push({ bookId, id })
        started.resolve()
        return reply.promise
      },
    },
  })
  const request = page.removeOne(ROW)
  await started.promise
  page.unmount()
  reply.resolve()
  await request

  assert.deepEqual(page.rows.value.map((row) => row.id), [9, 10])
  assert.deepEqual(page.selection.value.map((row) => row.id), [9, 10])
  assert.equal(page.total.value, 2)
  assert.equal(page.calls.load, 0)
  assert.equal(page.said.success.length, 0)
  assert.equal(page.deletingId.value, null)
})

test('删除按钮在整个删除动作期间禁用', () => {
  assert.match(
    VIEW,
    /:disabled="isLocked\(row\) \|\| deletingId !== null"/,
    '确认框或请求在途时删除按钮仍然可以再次点击',
  )
  assert.match(VIEW, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*\}\)/)
})
