import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/print/PrintTemplate.vue', import.meta.url), 'utf8')

const MOUNT_TOKEN = 'onMounted(async () => {'
const mountStart = VIEW.indexOf(MOUNT_TOKEN)
assert.ok(mountStart >= 0, '找不到打印模板页的异步挂载钩子')
const mountBodyStart = mountStart + MOUNT_TOKEN.length
const mountBodyEnd = VIEW.indexOf('\n})\n\n// 顶栏切期间', mountBodyStart)
assert.ok(mountBodyEnd > mountBodyStart, '打印模板页挂载钩子的结尾变了')
const MOUNT_BODY = VIEW.slice(mountBodyStart, mountBodyEnd)

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makeHarness(overrides = {}) {
  const calls = { lists: 0, previews: 0, restores: 0, templates: [] }
  const replies = {
    meta: { defaults: {} },
    list: true,
    preview: true,
    template: true,
  }
  const deps = {
    store: { bookId: 7 },
    printApi: {
      templateMeta: async () => replies.meta,
    },
    meta: { value: null },
    templateId: { value: null },
    listOfScope: { value: [{ id: 11, is_default: true }, { id: 12 }] },
    loadTemplates: async () => {
      calls.lists += 1
      return typeof replies.list === 'function' ? replies.list() : replies.list
    },
    loadPreviewData: async () => {
      calls.previews += 1
      return typeof replies.preview === 'function' ? replies.preview() : replies.preview
    },
    restore: () => { calls.restores += 1 },
    loadTemplate: async (id) => {
      calls.templates.push(id)
      return typeof replies.template === 'function' ? replies.template(id) : replies.template
    },
  }
  Object.assign(deps, overrides)
  const mounted = new Function('deps', `
    const {
      store, printApi, meta, templateId, listOfScope,
      loadTemplates, loadPreviewData, restore, loadTemplate,
    } = deps
    let viewAlive = true
    return {
      async run() {
        ${MOUNT_BODY}
      },
      unmount() { viewAlive = false },
    }
  `)(deps)
  return { ...deps, ...mounted, calls, replies }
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

console.log('== 打印模板页：首屏异步链离页后的上下文 ==')

await test('元数据晚回时已离页：不回填、不继续加载、不复原 URL', async () => {
  const gate = deferred()
  const page = makeHarness({
    printApi: { templateMeta: () => gate.promise },
  })
  const running = page.run()
  page.unmount()
  gate.resolve({ defaults: { VOUCHER: { title: '旧页面' } } })
  await running

  assert.equal(page.meta.value, null)
  assert.equal(page.calls.lists, 0)
  assert.equal(page.calls.previews, 0)
  assert.equal(page.calls.restores, 0)
  assert.deepEqual(page.calls.templates, [])
})

await test('模板列表等待期间离页：不加载预览、不选默认模板', async () => {
  const gate = deferred()
  const page = makeHarness({
    loadTemplates: () => {
      page.calls.lists += 1
      return gate.promise
    },
  })
  const running = page.run()
  await Promise.resolve()
  page.unmount()
  gate.resolve(true)
  await running

  assert.equal(page.calls.previews, 0)
  assert.equal(page.calls.restores, 0)
  assert.equal(page.templateId.value, null)
  assert.deepEqual(page.calls.templates, [])
})

await test('预览基础数据等待期间离页：不复原 URL、不加载旧模板详情', async () => {
  const gate = deferred()
  const page = makeHarness({
    loadPreviewData: () => {
      page.calls.previews += 1
      return gate.promise
    },
  })
  const running = page.run()
  await Promise.resolve()
  await Promise.resolve()
  page.unmount()
  gate.resolve(true)
  await running

  assert.equal(page.calls.restores, 0)
  assert.equal(page.templateId.value, null)
  assert.deepEqual(page.calls.templates, [])
})

await test('正常首屏仍复原条件、选择默认模板并加载详情', async () => {
  const page = makeHarness()
  await page.run()

  assert.deepEqual(page.meta.value, { defaults: {} })
  assert.equal(page.calls.lists, 1)
  assert.equal(page.calls.previews, 1)
  assert.equal(page.calls.restores, 1)
  assert.equal(page.templateId.value, 11)
  assert.deepEqual(page.calls.templates, [11])
})

await test('卸载钩子先标记失活，并保留预览、列表和监听清理', () => {
  const unmount = VIEW.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到打印模板页的卸载钩子')
  assert.match(unmount[0], /viewAlive = false/)
  assert.match(unmount[0], /clearTimeout\(previewTimer\)/)
  assert.match(unmount[0], /invalidatePreview\(\)/)
  assert.match(unmount[0], /invalidateTemplateList\(\)/)
  assert.match(unmount[0], /invalidatePreviewData\(\)/)
  assert.match(unmount[0], /removeEventListener\('resize'/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  print_template_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
