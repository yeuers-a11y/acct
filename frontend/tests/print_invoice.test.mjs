/**
 * 「发票打印」开关（用户 2026-10-31 批注）。
 *
 * 发票导入生成凭证时，原件就是那张凭证的附件（attachments=1）。这个开关
 * 让打印时把发票原件接在凭证后面印出来，剪下来就能订在一起。
 *
 * 盯的是三件事：
 *   1. 开关**只在一页两张**的模板上出现（一页一张时不露出这个设置）；
 *   2. 打开时请求里带上 print_invoices，后端才知道要印发票页；
 *   3. 开关一动就重出预览 —— 预览里必须看得见发票页。
 *
 * 照应的是后端 `app/api/printing.py::print_vouchers` 的同名参数与
 * `app/invoice/print_pages.py`。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const read = (rel) => fs.readFileSync(new URL(rel, import.meta.url), 'utf8')
const DIALOG = read('../src/components/PrintDialog.vue')
const BACKEND_API = read('../../backend/app/api/printing.py')
const BACKEND_PAGES = read('../../backend/app/invoice/print_pages.py')

/** 去掉注释再断言「代码里没有某个写法」—— 解释这个坑的注释本身会命中。 */
const stripComments = (src) => src
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')

const DIALOG_CODE = stripComments(DIALOG)
const BACKEND_API_CODE = stripComments(BACKEND_API)

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

console.log('== 弹窗上的「发票打印」开关 ==')

t('弹窗里有这个开关', () => {
  assert.ok(/v-model="invoiceOn"/.test(DIALOG_CODE), '弹窗里没有「发票打印」的开关')
  assert.ok(/label="发票打印"/.test(DIALOG_CODE), '这个开关没有标「发票打印」')
})

t('只在一页两张的凭证模板上出现', () => {
  assert.ok(/v-if="isVoucher && isTwoUp"[^>]*label="发票打印"/.test(DIALOG_CODE),
    '「发票打印」没有限定在一页两张')
})

t('开关一动就重出预览', () => {
  assert.ok(/v-model="invoiceOn"[^>]*@change="refreshPreview"/.test(DIALOG_CODE),
    '开关没有接 refreshPreview —— 预览里看不到发票页')
})

t('请求里带上 print_invoices', () => {
  assert.ok(/p\.print_invoices\s*=/.test(DIALOG_CODE), '请求里没有带 print_invoices')
})

t('开关默认是打开的', () => {
  // 用户 2026-11-01 批注「默认打开」：发票原件是凭证的附件，
  // 印凭证不印它等于漏印附件。
  assert.ok(/const invoiceOn = ref\(true\)/.test(DIALOG_CODE),
    '「发票打印」开关默认不是打开的')
})

console.log('== 口径与后端一致 ==')

t('后端认得 print_invoices 这个参数', () => {
  // **接口层的默认仍是「没要求就不印」**（Query(False)）——
  // 那是给不经过弹窗的调用方兜底的；弹窗这一侧每次都显式发自己的意图
  // （buildParams 里 `if (isTwoUp.value) p.print_invoices = invoiceOn.value`），
  // 所以弹窗里的开关默认打开、关掉也一样生效。
  // **两层默认值不一样不是 bug，是两件事** —— 改接口层那个默认值会连带
  // 放松 CSP（img-src）与两条后端用例的契约。
  assert.ok(/print_invoices: bool = Query\(False\)/.test(BACKEND_API_CODE),
    '后端接口没有 print_invoices 参数')
})

t('发票页由发票模块渲染（不是打印模板里硬写的）', () => {
  assert.ok(BACKEND_PAGES.includes('def invoice_pages_html'),
    '发票页的渲染函数不在发票模块里')
  assert.ok(/app\.invoice\.print_pages/.test(BACKEND_API_CODE),
    '打印接口没有用发票模块')
  assert.ok(/invoice_pages_html/.test(BACKEND_API_CODE),
    '打印接口没有调用发票页的渲染函数')
})

const { errorText } = await import('data:text/javascript;base64,' +
  Buffer.from(read('../src/utils/errorText.js')).toString('base64'))
const makeLoader = new Function('http', 'ElMessage', 'fontsReady', 'errorText', 'isCanceled',
  read('../src/api/print.js').replace(/^import .*$/gm, '').replace(/\bexport /g, '') +
  '\nreturn loadPrintHtml')
const detail = '这次打印要带 409 张发票，超过单次上限 200 张。请缩小打印范围（按期间分段打印）后重试。'
for (const [data, expected] of [
  [JSON.stringify({ detail }), detail],
  [{ detail }, detail],
  ['<html>服务不可用</html>', '打印内容生成失败'],
]) {
  const messages = []
  const load = makeLoader({ get: async () => { throw { response: { data } } } },
    { error: message => messages.push(message) }, null, errorText, () => false)
  const result = await load('/print/vouchers.html', { print_invoices: true })
  t('服务端那句「要带多少张发票」原样带回弹窗（且不再额外弹 toast）', () => {
    assert.equal(result.html, '')
    assert.equal(result.error, expected)
    assert.deepEqual(messages, [])
  })
}

const canceledMessages = []
const canceledLoad = makeLoader({ get: async () => { throw { code: 'ERR_CANCELED' } } },
  { error: message => canceledMessages.push(message) }, null, errorText, e => e.code === 'ERR_CANCELED')
const canceled = await canceledLoad('/print/vouchers.html')
t('取消过期预览不报错', () => {
  assert.equal(canceled.html, '')
  assert.equal(canceled.error, '')
  assert.deepEqual(canceledMessages, [])
})

const controllerSource = DIALOG_CODE.slice(DIALOG_CODE.indexOf('let token = 0'),
  DIALOG_CODE.indexOf('watch(() => props.modelValue'))
const makeController = new Function('props', 'loading', 'printing', 'html', 'error', 'visible',
  'buildParams', 'loadPrintHtml', 'openPrintWindow', 'printWindow',
  'isVoucher', 'isTwoUp', 'invoiceOn', 'invoicePageLimit',
  controllerSource + '\nreturn { refreshPreview, doPrint, stopPreview }')
const loading = { value: false }, printing = { value: false }, html = { value: '' }
const error = { value: '' }, visible = { value: true }, requests = [], printed = []
const controller = makeController({ path: '/print/vouchers.html' }, loading, printing, html,
  error, visible, () => ({ print_invoices: true }),
  (path, params, options) => new Promise((resolve) => requests.push({ options, resolve })),
  doc => ({ doc }), w => { printed.push(w.doc); return Promise.resolve(true) },
  { value: true }, { value: true }, { value: true }, { value: 200 })
const oldRequest = controller.refreshPreview()
const newRequest = controller.refreshPreview()
t('换设置时取消旧预览请求', () => assert.equal(requests[0].options.signal.aborted, true))
requests[1].resolve({ html: '<html>new preview</html>', error: '' })
await newRequest
requests[0].resolve({ html: '<html>old preview</html>', error: '' })
await oldRequest
controller.doPrint()
await Promise.resolve()
t('打印复用最新预览而不再次下载', () => {
  assert.equal(requests.length, 2)
  assert.deepEqual(printed, ['<html>new preview</html>'])
  assert.equal(visible.value, false)
})
visible.value = true
const pendingRequest = controller.refreshPreview()
controller.doPrint()
controller.stopPreview()
requests[2].resolve({ html: '', error: '' })
await pendingRequest
t('预览未完成不能打印旧结果，关闭后取消加载', () => {
  assert.equal(printed.length, 1)
  assert.equal(requests[2].options.signal.aborted, true)
  assert.equal(loading.value, false)
})

// ---- 打印没唤起成功时，弹窗必须留着（用户 2026-11-22）----
const failedVisible = { value: true }
const failedController = makeController({ path: '/print/vouchers.html' },
  { value: false }, { value: false }, { value: '' }, { value: '' }, failedVisible,
  () => ({ print_invoices: true }),
  async () => ({ html: '<html>preview</html>', error: '' }),
  doc => ({ doc }), () => Promise.resolve(false),
  { value: true }, { value: true }, { value: true }, { value: 200 })
await failedController.refreshPreview()
await failedController.doPrint()
t('图片没加载完 / 超时时不收弹窗（否则看起来像打完了）', () => {
  assert.equal(failedVisible.value, true)
})

// ---- 发票页超限：**发请求之前**就拦下（用户 2026-11-22）----
visible.value = true
const overRequests = [], overError = { value: '' }, overHtml = { value: 'stale' }
const overController = makeController({ path: '/print/vouchers.html', invoicePages: 409 },
  { value: false }, { value: false }, overHtml, overError, { value: true },
  () => ({ print_invoices: true }),
  (path, params, options) => { overRequests.push(options); return Promise.resolve({ html: '', error: '' }) },
  doc => ({ doc }), w => { printed.push(w.doc); return Promise.resolve(true) },
  { value: true }, { value: true }, { value: true }, { value: 200 })
await overController.refreshPreview()
t('发票页超限时不发请求，并把上限写给用户看', () => {
  assert.equal(overRequests.length, 0, '超限还在发预览请求')
  assert.equal(overHtml.value, '', '超限时还留着上一版预览')
  assert.match(overError.value, /409/)
  assert.match(overError.value, /200/)
})

const makePrintWindow = new Function('http', 'ElMessage', 'fontsReady', 'errorText', 'isCanceled', 'setTimeout',
  read('../src/api/print.js').replace(/^import .*$/gm, '').replace(/\bexport /g, '') + '\nreturn printWindow')
// 只让「等版面稳定」那 600ms 立刻跑；120 秒的总超时定时器不触发。
const timersNow = (fn, ms) => (ms >= 100000 ? 0 : fn())
// printWindow 里几层 await 串起来，跑到 print() 要好几轮微任务；只会数
// Promise.resolve() 的个数，改一次实现就假失败。直接把微任务队列跑空。
const settle = () => new Promise(resolve => setImmediate(resolve))
let decodeImage, printCount = 0
const imageReady = new Promise(resolve => { decodeImage = resolve })
const printLoaded = makePrintWindow(null, { error: () => assert.fail('图片加载应成功') },
  () => Promise.resolve(), errorText, () => false, timersNow)
printLoaded({ document: { images: [{ decode: () => imageReady }] }, focus() {}, print() { printCount++ } })
await settle()
t('图片尚未解码时不唤起打印', () => assert.equal(printCount, 0))
decodeImage()
await settle()
t('图片解码完成后才打印', () => assert.equal(printCount, 1))
const imageErrors = []
const printBroken = makePrintWindow(null, { error: message => imageErrors.push(message) },
  () => Promise.resolve(), errorText, () => false, timersNow)
printBroken({ document: { images: [{ decode: () => Promise.reject(new Error('broken image')) }] },
  focus() {}, print() { printCount++ } })
await settle()
t('图片加载失败时阻止打印并说明原因', () => {
  assert.equal(printCount, 1)
  assert.equal(imageErrors.length, 1)
})

console.log('\n通过 ' + pass + ' / 失败 ' + fail)
process.exit(fail ? 1 : 0)
