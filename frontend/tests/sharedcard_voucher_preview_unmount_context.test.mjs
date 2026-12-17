import assert from 'node:assert/strict'
import fs from 'node:fs'

const PAGE = fs.readFileSync(
  new URL('../src/sharedcard/components/VoucherPreviewDrawer.vue', import.meta.url), 'utf8')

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
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makePage() {
  const gates = []
  const requests = []
  const loading = { value: false }
  const loadError = { value: '' }
  const voucher = { value: null }
  const props = {
    modelValue: true,
    bookId: 3,
    voucherId: 21,
  }

  const factory = new Function('deps', `
    let alive = true
    let reqSeq = 0
    const {
      loading, loadError, voucher, props,
      fetchVoucherDetail, extractApiError,
    } = deps
    ${grabFn('loadDetail')}
    return {
      loadDetail,
      unmount() {
        alive = false
      },
    }
  `)
  const page = factory({
    loading,
    loadError,
    voucher,
    props,
    fetchVoucherDetail(bookId, voucherId) {
      const gate = deferred()
      requests.push({ bookId, voucherId })
      gates.push(gate)
      return gate.promise
    },
    extractApiError(error) {
      return error?.message || '未知错误'
    },
  })

  return {
    ...page,
    props,
    loading,
    loadError,
    voucher,
    requests,
    gateAt(index) {
      assert.ok(gates[index], `第 ${index + 1} 个请求尚未发出`)
      return gates[index]
    },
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

console.log('== 共享卡凭证预览：离页后的详情加载 ==')

await test('成功响应晚到：离页后不再回填旧凭证或结束加载态', async () => {
  const page = makePage()
  const running = page.loadDetail()
  assert.equal(page.loading.value, true)

  page.unmount()
  page.gateAt(0).resolve({ id: 21, voucher_no: '记-21' })
  await running

  assert.equal(page.voucher.value, null)
  assert.equal(page.loading.value, true)
  assert.equal(page.loadError.value, '')
})

await test('失败响应晚到：离页后不再写旧错误或结束加载态', async () => {
  const page = makePage()
  const running = page.loadDetail()

  page.unmount()
  page.gateAt(0).reject(new Error('网络断开'))
  await running

  assert.equal(page.loadError.value, '')
  assert.equal(page.loading.value, true)
})

await test('离页后迟到调用：不再发详情请求或改写旧状态', async () => {
  const page = makePage()
  page.unmount()
  page.loadDetail()

  assert.deepEqual(page.requests, [])
  assert.equal(page.voucher.value, null)
  assert.equal(page.loading.value, false)
  assert.equal(page.loadError.value, '')
})

await test('正常加载与覆盖：仍只采用当前凭证的响应', async () => {
  const page = makePage()
  const first = page.loadDetail()
  page.props.voucherId = 22
  const second = page.loadDetail()

  page.gateAt(0).resolve({ id: 21, voucher_no: '旧凭证' })
  await first
  assert.equal(page.voucher.value, null)
  assert.equal(page.loading.value, true)

  page.gateAt(1).resolve({ id: 22, voucher_no: '新凭证' })
  await second
  assert.deepEqual(page.voucher.value, { id: 22, voucher_no: '新凭证' })
  assert.equal(page.loading.value, false)
  assert.equal(page.loadError.value, '')
})

await test('卸载钩子标记失活并作废在途详情代次', () => {
  const unmount = PAGE.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到凭证预览抽屉的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /reqSeq \+= 1/)
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  sharedcard_voucher_preview_unmount_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
