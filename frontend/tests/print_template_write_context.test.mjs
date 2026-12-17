/**
 * 打印模板写操作的上下文、防重入与保存期间继续编辑。
 *
 * 提示框或确认框打开、接口在途时，模板操作共用一把写锁；请求固定发起时的
 * 账套与模板，响应不能抢走用户已经切到的另一份模板。保存期间继续改的草稿
 * 也不能被成功后重新载入的旧快照覆盖。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'

const VIEW = fs.readFileSync(
  new URL('../src/views/print/PrintTemplate.vue', import.meta.url), 'utf8')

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

const FUNCTIONS = [
  'templateWriteContext',
  'sameTemplateScope',
  'sameTemplateSelection',
  'withTemplateWrite',
  'applyWriteResult',
  'save',
  'doRename',
  'doCreate',
  'doDelete',
  'doToggleDefault',
].map(grabFn).join('\n')

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function harness(over = {}) {
  const calls = { list: 0, template: 0, update: [], create: [], remove: [] }
  const said = { success: [], warning: [] }
  const store = over.store || { bookId: 1 }
  const scope = over.scope || { value: 'VOUCHER' }
  const list = over.list || {
    value: [{ id: 10, scope: 'VOUCHER', name: '旧名', is_default: false }],
  }
  const templateId = over.templateId || { value: 10 }
  const listOfScope = {
    get value() { return list.value.filter((item) => item.scope === scope.value) },
  }
  const selectedTpl = {
    get value() {
      return list.value.find((item) => item.id === templateId.value) || null
    },
  }
  const deps = {
    store,
    scope,
    templateId,
    list,
    listOfScope,
    selectedTpl,
    tpl: { value: { title: { text: 'v1' } } },
    savedSnapshot: { value: JSON.stringify({ title: { text: 'v1' } }) },
    saving: { value: false },
    templateWriting: { value: false },
    canEditSelected: { value: true },
    canDeleteSelected: { value: true },
    canCreate: { value: true },
    SCOPES: { VOUCHER: '记账凭证', BALANCE: '科目余额表' },
    clone: (value) => JSON.parse(JSON.stringify(value)),
    loadTemplates: async () => {
      calls.list++
      return true
    },
    loadTemplate: async () => {
      calls.template++
      return true
    },
    printApi: {
      updateTemplate: async (bookId, id, body) => {
        calls.update.push({ bookId, id, body })
        return { id, forked: false }
      },
      createTemplate: async (bookId, body) => {
        calls.create.push({ bookId, body })
        return { id: 20 }
      },
      deleteTemplate: async (bookId, id) => {
        calls.remove.push({ bookId, id })
      },
    },
    ElMessageBox: {
      prompt: async () => ({ value: '新模板名称' }),
      confirm: async () => true,
    },
    ElMessage: {
      success: (text) => said.success.push(text),
      warning: (text) => said.warning.push(text),
    },
    ...over,
  }
  const page = new Function('deps', `
    const {
      store, scope, templateId, list, listOfScope, selectedTpl, tpl,
      savedSnapshot, saving, templateWriting, canEditSelected,
      canDeleteSelected, canCreate, SCOPES, clone, loadTemplates, loadTemplate,
      printApi, ElMessageBox, ElMessage,
    } = deps
    ${FUNCTIONS}
    return {
      save, doRename, doCreate, doDelete, doToggleDefault,
    }
  `)(deps)
  return { ...deps, ...page, calls, said }
}

test('保存响应返回前草稿又变了，不重新载入旧快照并保留新改动', async () => {
  const reply = deferred()
  const updates = []
  const page = harness({
    printApi: {
      updateTemplate: (bookId, id, body) => {
        updates.push({ bookId, id, body })
        return reply.promise
      },
      createTemplate: async () => ({ id: 20 }),
      deleteTemplate: async () => {},
    },
  })
  page.tpl.value.title.text = '第一版'

  const request = page.save()
  assert.equal(page.saving.value, true)
  page.tpl.value.title.text = '响应前继续改的第二版'
  await page.save()
  assert.equal(updates.length, 1, '保存期间再次点击发出了第二个写请求')
  reply.resolve({ id: 10, forked: false })
  await request

  assert.equal(updates[0].body.content.title.text, '第一版')
  assert.equal(page.tpl.value.title.text, '响应前继续改的第二版')
  assert.equal(page.calls.template, 0, '保存成功后重载覆盖了请求期间的新改动')
  assert.equal(JSON.parse(page.savedSnapshot.value).title.text, '第一版')
  assert.equal(page.saving.value, false)
  assert.equal(page.templateWriting.value, false)
})

test('确认框打开期间换账套，不删除旧模板且重复点击只保留一个确认框', async () => {
  const confirm = deferred()
  let confirms = 0
  const page = harness({
    ElMessageBox: {
      prompt: async () => ({ value: '新名' }),
      confirm: () => {
        confirms++
        return confirm.promise
      },
    },
  })

  const first = page.doDelete()
  await page.doDelete()
  assert.equal(confirms, 1)
  assert.equal(page.templateWriting.value, true)
  page.store.bookId = 2
  confirm.resolve(true)
  await first

  assert.deepEqual(page.calls.remove, [])
  assert.equal(page.templateWriting.value, false)
  assert.match(page.said.warning[0], /模板已切换，未删除/)
})

test('保存请求在途切换模板，响应不会把选择抢回刚保存的那份', async () => {
  const reply = deferred()
  const page = harness({
    list: {
      value: [
        { id: 10, scope: 'VOUCHER', name: '甲', is_default: false },
        { id: 11, scope: 'VOUCHER', name: '乙', is_default: false },
      ],
    },
    printApi: {
      updateTemplate: () => reply.promise,
      createTemplate: async () => ({ id: 20 }),
      deleteTemplate: async () => {},
    },
  })

  const request = page.save()
  page.templateId.value = 11
  page.tpl.value = { title: { text: '乙的草稿' } }
  reply.resolve({ id: 30, forked: true })
  await request

  assert.equal(page.templateId.value, 11)
  assert.equal(page.tpl.value.title.text, '乙的草稿')
  assert.equal(page.calls.template, 0)
  assert.equal(page.said.success.length, 1)
})

test('删除成功后先摘掉旧项并切到缓存中的下一份，刷新失败也不留可操作死项', async () => {
  const listStarted = deferred()
  const listReply = deferred()
  const page = harness({
    list: {
      value: [
        { id: 10, scope: 'VOUCHER', name: '将被删除', is_default: false },
        { id: 11, scope: 'VOUCHER', name: '下一份', is_default: false },
      ],
    },
    loadTemplates: () => {
      page.calls.list++
      listStarted.resolve()
      return listReply.promise
    },
  })

  const request = page.doDelete()
  await listStarted.promise

  assert.equal(page.templateWriting.value, true, '列表刷新尚未结束时写按钮被提前打开')
  assert.deepEqual(page.list.value.map((item) => item.id), [11])
  assert.equal(page.templateId.value, 11)
  assert.equal(page.calls.template, 1, '没有给新的默认选择载入版式')

  listReply.resolve(false)
  await request
  assert.equal(page.templateWriting.value, false)
  assert.equal(page.templateId.value, 11)
})

test('新建提示框期间换账套，不把旧账套版式写进新账套', async () => {
  const prompt = deferred()
  const page = harness({
    ElMessageBox: {
      prompt: () => prompt.promise,
      confirm: async () => true,
    },
  })

  const request = page.doCreate()
  page.store.bookId = 2
  prompt.resolve({ value: '不应创建' })
  await request

  assert.deepEqual(page.calls.create, [])
  assert.match(page.said.warning[0], /模板已切换，未新建/)
  assert.equal(page.templateWriting.value, false)
})
