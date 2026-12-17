/**
 * 管理员用户页的加载与账号写操作上下文。
 *
 * 列表重载只允许最新一趟落地；创建、授权、重置密码、删除、解锁共用入口锁，
 * 确认框或请求在途时不能重复进入。删除与授权等写入固定发起时的目标，
 * 成功后列表刷新失败只给刷新告警，不能倒过来说写入失败。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/views/system/UserAdmin.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(PAGE)
  assert.ok(match, `源码里找不到 function ${name}(`)
  let parenDepth = 0
  let quote = null
  let open = -1
  for (let index = PAGE.indexOf('(', match.index); index < PAGE.length; index++) {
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
    if (char === '(') parenDepth++
    if (char === ')' && --parenDepth === 0) {
      open = PAGE.indexOf('{', index + 1)
      break
    }
  }
  assert.notEqual(open, -1, `${name} 没有函数体`)
  let depth = 0
  quote = null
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

function makeHarness(handlers = {}) {
  const calls = {
    users: 0, books: 0, creates: [], grants: [], passwords: [],
    deletes: [], unlocks: [], extensions: [], confirms: 0, loads: 0,
    notify: 0, logout: false, pushed: false,
    successes: [], warnings: [], errors: [],
  }
  const state = {
    users: { value: [{ id: 9, username: 'old', real_name: '旧用户' }] },
    books: { value: [{ id: 1, name: '甲账套' }] },
    busy: { value: false },
    regBusy: { value: false },
    extBusy: new Set(),
    registration: { value: true },
    protection: { value: null },
    target: { value: { id: 9, username: 'old', real_name: '旧用户' } },
    grant: { books: { 1: { on: true, role: 'ACCOUNTANT' } } },
    newPassword: { value: '123456' },
    dlgUser: { value: true },
    dlgBooks: { value: true },
    dlgReset: { value: true },
    userForm: {
      username: 'newuser', real_name: '新用户', password: '123456',
      books: { 1: { on: true, role: 'ACCOUNTANT' } },
    },
    store: {
      user: { id: 1 },
      logout() { calls.logout = true },
    },
    router: { push() { calls.pushed = true } },
    notifyGrantsChanged() { calls.notify += 1 },
    usernameProblem: () => '',
    passwordProblem: () => '',
    REAL_NAME_MAX: 64,
    errorText: (_error, fallback) => fallback,
    ElMessage: {
      success: (text) => calls.successes.push(
        typeof text === 'string' ? text : text?.message || ''),
      warning: (text) => calls.warnings.push(
        typeof text === 'string' ? text : text?.message || ''),
      error: (text) => calls.errors.push(text),
    },
    ElMessageBox: {
      confirm(...args) {
        calls.confirms += 1
        return (handlers.confirm || (async () => true))(...args)
      },
    },
    sysApi: {
      users() {
        calls.users += 1
        return (handlers.users || (async () => []))()
      },
      allBooks() {
        calls.books += 1
        return (handlers.books || (async () => []))()
      },
      getRegistration() {
        return (handlers.getRegistration || (async () => ({ registration_enabled: true })))()
      },
      getLoginProtection() {
        return (handlers.protection || (async () => null))()
      },
      setRegistration(value) {
        return (handlers.registration || (async () => ({ registration_enabled: value })))(value)
      },
      createUser(payload) {
        calls.creates.push(payload)
        return (handlers.create || (async () => ({})))(payload)
      },
      setUserBooks(id, payload) {
        calls.grants.push([id, payload])
        return (handlers.grant || (async () => ({})))(id, payload)
      },
      updateUser(id, payload) {
        calls.passwords.push([id, payload])
        return (handlers.password || (async () => ({})))(id, payload)
      },
      deleteUser(id) {
        calls.deletes.push(id)
        return (handlers.remove || (async () => ({})))(id)
      },
      unlockUser(id) {
        calls.unlocks.push(id)
        return (handlers.unlock || (async () => ({})))(id)
      },
      setUserExtensions(id, payload) {
        calls.extensions.push([id, payload])
        return (handlers.extensions || (async () => payload))(id, payload)
      },
    },
  }

  const functions = new Function('deps', `
    const {
      users, books, busy, regBusy, extBusy, registration, protection, target,
      grant, newPassword, dlgUser, dlgBooks, dlgReset, userForm, store, router,
      usernameProblem, passwordProblem, REAL_NAME_MAX, errorText, ElMessage,
      ElMessageBox, sysApi, notifyGrantsChanged,
    } = deps
    let alive = true
    let loadSeq = 0
    let registrationSeq = 0
    ${['load', 'toggleRegistration', 'saveUser', 'saveBooks', 'savePassword', 'remove', 'unlock', 'saveExtension']
    .map((name) => grabFn(name)).join('\n')}
    return {
      load, toggleRegistration, saveUser, saveBooks, savePassword, remove, unlock,
      saveExtension, unmount() { alive = false },
    }
  `)(state)
  return { ...state, calls, functions }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}: ${error.message}`)
    fail++
  }
}

console.log('== 列表与账号写操作 ==')

await test('连续重载用户列表时，先发后到的旧用户与旧账套都不能覆盖新结果', async () => {
  const oldUsers = deferred()
  const newUsers = deferred()
  const oldBooks = deferred()
  let usersCall = 0
  let booksCall = 0
  const page = makeHarness({
    users: () => (usersCall++ === 0 ? oldUsers.promise : newUsers.promise),
    books: () => (
      booksCall++ === 0 ? Promise.resolve([{ id: 2, name: '乙账套' }]) : oldBooks.promise
    ),
  })

  const oldRun = page.functions.load()
  const newRun = page.functions.load()
  newUsers.resolve([{ id: 2, username: 'new' }])
  await newRun
  assert.deepEqual(page.users.value, [{ id: 2, username: 'new' }])
  assert.deepEqual(page.books.value, [{ id: 2, name: '乙账套' }])

  oldUsers.resolve([{ id: 1, username: 'old' }])
  oldBooks.resolve([{ id: 1, name: '甲账套' }])
  await oldRun
  assert.deepEqual(page.users.value, [{ id: 2, username: 'new' }])
  assert.deepEqual(page.books.value, [{ id: 2, name: '乙账套' }])
})

await test('自助注册已保存后，先前发出的旧配置读取不得把开关拨回去', async () => {
  const oldConfig = deferred()
  let readStarted
  const reading = new Promise((resolve) => { readStarted = resolve })
  const page = makeHarness({
    getRegistration: () => {
      readStarted()
      return oldConfig.promise
    },
    registration: async (value) => ({ registration_enabled: value }),
  })

  const loading = page.functions.load()
  await reading
  await page.functions.toggleRegistration(true)
  assert.equal(page.registration.value, true)

  oldConfig.resolve({ registration_enabled: false })
  await loading
  assert.equal(page.registration.value, true,
    '旧的注册配置读取把刚保存成功的开关拨回去了')
})

await test('自助注册已保存后，旧配置读取失败也不得把开关按成关闭', async () => {
  const oldConfig = deferred()
  let readStarted
  const reading = new Promise((resolve) => { readStarted = resolve })
  const page = makeHarness({
    getRegistration: () => {
      readStarted()
      return oldConfig.promise
    },
    registration: async (value) => ({ registration_enabled: value }),
  })

  const loading = page.functions.load()
  await reading
  await page.functions.toggleRegistration(true)
  oldConfig.reject(new Error('旧配置读取失败'))
  await loading
  assert.equal(page.registration.value, true)
})

await test('删除确认期间连点只弹一次，取消后释放锁且不发请求', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const row = { id: 9, username: 'old' }
  const first = page.functions.remove(row)
  const second = page.functions.remove(row)
  assert.equal(page.calls.confirms, 1)
  assert.equal(page.busy.value, true)
  answer.reject(new Error('cancel'))
  await Promise.all([first, second])
  assert.equal(page.calls.deletes.length, 0)
  assert.equal(page.busy.value, false)
})

await test('删除固定发起时的用户 id 与名称，不随确认期间行对象变化', async () => {
  const answer = deferred()
  const reply = deferred()
  const page = makeHarness({
    confirm: () => answer.promise,
    remove: () => reply.promise,
  })
  const row = { id: 9, username: 'old' }
  const running = page.functions.remove(row)
  row.id = 10
  row.username = 'changed'
  answer.resolve(true)
  await Promise.resolve()
  await Promise.resolve()
  assert.deepEqual(page.calls.deletes, [9])
  reply.resolve({})
  await running
  assert.equal(page.busy.value, false)
  assert.equal(page.calls.successes.includes('已删除'), true)
})

await test('授权保存连点只提交一次，创建失败不会误报成列表刷新失败', async () => {
  const grantReply = deferred()
  const page = makeHarness({ grant: () => grantReply.promise })
  page.busy.value = false
  const first = page.functions.saveBooks()
  const second = page.functions.saveBooks()
  assert.equal(page.calls.grants.length, 1)
  assert.deepEqual(page.calls.grants[0], [9, [{ book_id: 1, role: 'ACCOUNTANT' }]])
  grantReply.resolve({ deleted_books: [{ name: '甲账套', vouchers: 2 }] })
  await Promise.all([first, second])
  assert.equal(page.busy.value, false)
  assert.match(page.calls.warnings.join('\n'), /甲账套.*2 张凭证.*一并删除/)

  const createReply = deferred()
  const createPage = makeHarness({ create: () => createReply.promise })
  const creating = createPage.functions.saveUser()
  const duplicate = createPage.functions.saveUser()
  assert.equal(createPage.calls.creates.length, 1)
  createReply.resolve({})
  await Promise.all([creating, duplicate])
  assert.equal(createPage.dlgUser.value, false)
  assert.equal(createPage.calls.successes.includes('已创建'), true)
})

await test('重置密码与解锁都受入口锁保护，固定目标后再发请求', async () => {
  const passwordReply = deferred()
  const page = makeHarness({ password: () => passwordReply.promise })
  page.target.value = { id: 9, username: 'old' }
  const first = page.functions.savePassword()
  const second = page.functions.savePassword()
  page.target.value = { id: 10, username: 'other' }
  page.newPassword.value = 'changed'
  assert.deepEqual(page.calls.passwords, [[9, { password: '123456' }]])
  passwordReply.resolve({})
  await Promise.all([first, second])
  assert.equal(page.busy.value, false)
  assert.equal(page.dlgReset.value, false)

  const unlockReply = deferred()
  const unlockPage = makeHarness({ unlock: () => unlockReply.promise })
  const unlockFirst = unlockPage.functions.unlock({ id: 9, username: 'old' })
  const unlockSecond = unlockPage.functions.unlock({ id: 9, username: 'old' })
  assert.deepEqual(unlockPage.calls.unlocks, [9])
  unlockReply.resolve({})
  await Promise.all([unlockFirst, unlockSecond])
  assert.equal(unlockPage.busy.value, false)
})

await test('删除确认框等待期间离页，不再发出删除用户请求', async () => {
  const answer = deferred()
  const page = makeHarness({ confirm: () => answer.promise })
  const running = page.functions.remove({ id: 9, username: 'old' })
  assert.equal(page.calls.confirms, 1)
  page.functions.unmount()
  answer.resolve(true)
  await new Promise((resolve) => setImmediate(resolve))
  await running

  assert.equal(page.calls.deletes.length, 0)
  assert.equal(page.busy.value, false)
})

await test('删除用户请求离页后不再提示或刷新旧列表', async () => {
  const reply = deferred()
  const page = makeHarness({ remove: () => reply.promise })
  const running = page.functions.remove({ id: 9, username: 'old' })
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(page.calls.deletes, [9])
  page.functions.unmount()
  reply.resolve({})
  await running

  assert.equal(page.calls.successes.length, 0)
  assert.equal(page.calls.warnings.length, 0)
  assert.equal(page.calls.users, 0)
  assert.equal(page.busy.value, false)
})

await test('删除用户失败回包在离页后不再弹本地兜底错误', async () => {
  const reply = deferred()
  const page = makeHarness({ remove: () => reply.promise })
  const running = page.functions.remove({ id: 9, username: 'old' })
  await new Promise((resolve) => setImmediate(resolve))
  page.functions.unmount()
  reply.reject(new Error('network'))
  await running

  assert.equal(page.calls.errors.length, 0)
  assert.equal(page.busy.value, false)
})

await test('列表重载回包在离页后不再写回旧页面', async () => {
  const reply = deferred()
  const page = makeHarness({ users: () => reply.promise })
  const running = page.functions.load()
  page.functions.unmount()
  reply.resolve([{ id: 99, username: 'late' }])
  await running

  assert.deepEqual(page.users.value, [{ id: 9, username: 'old', real_name: '旧用户' }])
})

await test('注册开关、建账号、授权、重置与解锁在离页后不再落反馈或刷新', async () => {
  const registrationReply = deferred()
  const registrationPage = makeHarness({ registration: () => registrationReply.promise })
  const toggling = registrationPage.functions.toggleRegistration(false)
  registrationPage.functions.unmount()
  registrationReply.resolve({ registration_enabled: false })
  await toggling
  assert.equal(registrationPage.registration.value, true)
  assert.equal(registrationPage.calls.successes.length, 0)
  assert.equal(registrationPage.calls.errors.length, 0)

  const createReply = deferred()
  const createPage = makeHarness({ create: () => createReply.promise })
  const creating = createPage.functions.saveUser()
  createPage.functions.unmount()
  createReply.resolve({})
  await creating
  assert.equal(createPage.dlgUser.value, true)
  assert.equal(createPage.calls.successes.length, 0)
  assert.equal(createPage.calls.users, 0)

  const grantReply = deferred()
  const grantPage = makeHarness({ grant: () => grantReply.promise })
  const granting = grantPage.functions.saveBooks()
  grantPage.functions.unmount()
  grantReply.resolve({})
  await granting
  assert.equal(grantPage.dlgBooks.value, true)
  assert.equal(grantPage.calls.successes.length, 0)
  assert.equal(grantPage.calls.warnings.length, 0)
  assert.equal(grantPage.calls.users, 0)

  const passwordReply = deferred()
  const passwordPage = makeHarness({ password: () => passwordReply.promise })
  passwordPage.target.value = { id: 9, username: 'old' }
  const resetting = passwordPage.functions.savePassword()
  passwordPage.functions.unmount()
  passwordReply.resolve({})
  await resetting
  assert.equal(passwordPage.dlgReset.value, true)
  assert.equal(passwordPage.calls.successes.length, 0)

  const unlockReply = deferred()
  const unlockPage = makeHarness({ unlock: () => unlockReply.promise })
  const unlocking = unlockPage.functions.unlock({ id: 9, username: 'old' })
  unlockPage.functions.unmount()
  unlockReply.resolve({})
  await unlocking
  assert.equal(unlockPage.calls.successes.length, 0)
  assert.equal(unlockPage.calls.users, 0)
})

await test('拓展功能授权与自行重置密码在离页后不再改旧行或提示', async () => {
  const extensionReply = deferred()
  const extensionPage = makeHarness({ extensions: () => extensionReply.promise })
  const row = extensionPage.users.value[0]
  row.extensions = { feature_a: false }
  const saving = extensionPage.functions.saveExtension(row, 'feature_a', true)
  extensionPage.functions.unmount()
  extensionReply.resolve({ feature_a: true })
  await saving
  assert.deepEqual(row.extensions, { feature_a: false })
  assert.equal(extensionPage.calls.notify, 0)
  assert.equal(extensionPage.calls.errors.length, 0)

  const passwordReply = deferred()
  const passwordPage = makeHarness({ password: () => passwordReply.promise })
  passwordPage.target.value = { id: 1, username: 'me' }
  const resetting = passwordPage.functions.savePassword()
  passwordPage.functions.unmount()
  passwordReply.resolve({})
  await resetting
  assert.equal(passwordPage.calls.successes.length, 0)
  assert.equal(passwordPage.dlgReset.value, true)
  assert.equal(passwordPage.calls.logout, true)
  assert.equal(passwordPage.calls.pushed, true)
})

await test('用户管理页面卸载钩子会停止迟到回包副作用', () => {
  assert.match(PAGE, /onBeforeUnmount\(\(\) => \{\s*alive = false\s*loadSeq \+= 1\s*\}\)/)
})

await test('页面与三个账号弹窗的写入口都绑定统一忙碌态', () => {
  assert.match(PAGE, /:disabled="!isAdmin \|\| busy \|\| regBusy"/)
  assert.match(PAGE, /:disabled="!isAdmin \|\| busy \|\| regBusy"[\s\S]{0,80}@click="openBooks\(row\)"/)
  assert.match(PAGE, /:disabled="!isAdmin \|\| !row\.locked \|\| busy \|\| regBusy"/)
  assert.match(PAGE, /:disabled="!isAdmin \|\| row\.username === 'admin' \|\| busy \|\| regBusy \|\| extBusy\.has\(row\.id\)"/)
  const dialogs = PAGE.match(/<el-dialog(?=\s)[^>]*>/g) || []
  assert.equal(dialogs.length, 3)
  for (const dialog of dialogs) {
    assert.match(dialog, /:close-on-click-modal="!busy"/)
    assert.match(dialog, /:close-on-press-escape="!busy"/)
    assert.match(dialog, /:show-close="!busy"/)
  }
})

console.log(`\n${pass} 通过，${fail} 失败`)
if (fail) process.exit(1)
