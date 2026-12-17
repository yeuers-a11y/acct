/**
 * 账套分组的写操作互斥。
 *
 * 分组新建、改名、删除和单本换组共同改写同一份布局；尤其在「内部账套」
 * 移出后再分组时需要两次请求，不能允许用户连点后交错执行。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')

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

async function waitUntil(predicate, message) {
  for (let attempt = 0; attempt < 20; attempt++) {
    if (predicate()) return
    await new Promise((resolve) => setImmediate(resolve))
  }
  assert.fail(message)
}

function makeHarness(handlers = {}) {
  const calls = {
    confirm: 0, deletes: [], internal: [], groups: [],
    groupCreates: [], errors: [], successes: [],
  }
  const store = {
    shellMode: true,
    async setInternalGroup(bookId, member) {
      calls.internal.push([bookId, member])
      return (handlers.setInternalGroup || (async () => member))(bookId, member)
    },
    async setBookGroup(bookId, groupId) {
      calls.groups.push([bookId, groupId])
      return (handlers.setBookGroup || (async () => groupId))(bookId, groupId)
    },
    async createBookGroup(name) {
      calls.groupCreates.push(name)
      return (handlers.createBookGroup || (async () => ({ id: 9, name })))(name)
    },
    async deleteBookGroup(id) {
      calls.deletes.push(id)
      return (handlers.deleteBookGroup || (async () => {}))(id)
    },
  }
  const ref = (value) => ({ value })
  const page = new Function('deps', `
    const {
      ref, store, ElMessage, ElMessageBox, errorText,
      NEW_GROUP, UNGROUPED, INTERNAL_GROUP_ID, INTERNAL_GROUP_NAME,
      askGroupName,
    } = deps
    const groupMutating = ref(false)
    ${grabFn('openCreateGroup')}
    ${grabFn('renameGroup')}
    ${grabFn('removeGroup')}
    ${grabFn('onPickGroup')}
    return { groupMutating, openCreateGroup, renameGroup, removeGroup, onPickGroup }
  `)({
    ref,
    store,
    ElMessage: {
      success(message) { calls.successes.push(message) },
      error(message) { calls.errors.push(message) },
      warning() {},
    },
    ElMessageBox: {
      confirm() {
        calls.confirm++
        return handlers.confirm ? handlers.confirm() : Promise.resolve()
      },
    },
    errorText: (_error, fallback) => fallback,
    NEW_GROUP: 'new',
    UNGROUPED: 0,
    INTERNAL_GROUP_ID: -1,
    INTERNAL_GROUP_NAME: '内部账套',
    askGroupName: handlers.askGroupName || (async () => '新组'),
  })
  return { ...page, calls }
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

await test('同一本账换组在途时，第二次选择不再发请求', async () => {
  const gate = deferred()
  const page = makeHarness({ setBookGroup: () => gate.promise })
  const first = page.onPickGroup({ id: 7 }, 4)
  await page.onPickGroup({ id: 7 }, 5)

  assert.equal(page.groupMutating.value, true)
  assert.deepEqual(page.calls.groups, [[7, 4]])

  gate.resolve(4)
  await first
  assert.equal(page.groupMutating.value, false)
})

await test('内部账套移出并换组的两步期间保持互斥', async () => {
  const clear = deferred()
  const setGroup = deferred()
  const page = makeHarness({
    setInternalGroup: () => clear.promise,
    setBookGroup: () => setGroup.promise,
  })
  const first = page.onPickGroup({ id: 7, internal_group: true }, 4)
  await waitUntil(() => page.calls.internal.length === 1, '没有先退出内部账套')

  await page.onPickGroup({ id: 7, internal_group: false }, 5)
  assert.equal(page.calls.groups.length, 0)

  clear.resolve(false)
  await waitUntil(() => page.calls.groups.length === 1, '没有继续设置个人分组')
  assert.deepEqual(page.calls.groups, [[7, 4]])
  setGroup.resolve(4)
  await first
  assert.equal(page.groupMutating.value, false)
})

await test('删除分组确认和请求期间，其他换组操作被挡住', async () => {
  const confirm = deferred()
  const deleting = deferred()
  const page = makeHarness({
    confirm: () => confirm.promise,
    deleteBookGroup: () => deleting.promise,
  })
  const removing = page.removeGroup({ id: 3, name: '旧组', books: [{ id: 7 }] })
  await waitUntil(() => page.calls.confirm === 1, '没有打开删除确认')

  await page.onPickGroup({ id: 7 }, 4)
  assert.equal(page.calls.groups.length, 0)

  confirm.resolve()
  await waitUntil(() => page.calls.deletes.length === 1, '没有删除分组')
  await page.onPickGroup({ id: 7 }, 4)
  assert.equal(page.calls.groups.length, 0)

  deleting.resolve()
  await removing
  assert.equal(page.groupMutating.value, false)
})

await test('换组失败后释放互斥，下一次选择仍可提交', async () => {
  let attempt = 0
  const page = makeHarness({
    setBookGroup: async () => {
      if (attempt++ === 0) throw new Error('失败')
      return 5
    },
  })
  await page.onPickGroup({ id: 7 }, 4)
  assert.equal(page.groupMutating.value, false)

  await page.onPickGroup({ id: 7 }, 5)
  assert.deepEqual(page.calls.groups, [[7, 4], [7, 5]])
})

await test('移出内部账套成功但设置分组失败时，明确说出半完成状态', async () => {
  const page = makeHarness({
    setInternalGroup: async () => false,
    setBookGroup: async () => { throw new Error('分组不存在') },
  })

  await page.onPickGroup({ id: 7, internal_group: true }, 4)

  assert.deepEqual(page.calls.internal, [[7, false]])
  assert.deepEqual(page.calls.groups, [[7, 4]])
  assert.deepEqual(page.calls.errors, [
    '账套已移出「内部账套」，但设置分组失败；请重新选择分组',
  ])
  assert.equal(page.groupMutating.value, false)
})

await test('新建分组成功但放入失败时，不把已建好的分组说成换组没成', async () => {
  const page = makeHarness({
    setBookGroup: async () => { throw new Error('写入失败') },
  })

  await page.onPickGroup({ id: 7 }, 'new')

  assert.deepEqual(page.calls.groupCreates, ['新组'])
  assert.deepEqual(page.calls.groups, [[7, 9]])
  assert.deepEqual(page.calls.errors, [
    '新分组「新组」已建立，但账套未能放入该分组；请重新选择',
  ])
})

await test('新建分组本身失败时，明确停在新建分组这一步', async () => {
  const page = makeHarness({
    createBookGroup: async () => { throw new Error('重名') },
  })

  await page.onPickGroup({ id: 7 }, 'new')

  assert.deepEqual(page.calls.errors, ['新建分组失败'])
  assert.deepEqual(page.calls.groups, [])
  assert.equal(page.groupMutating.value, false)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  book_group_action_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
