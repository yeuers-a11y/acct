/**
 * 发票上传后的后台解析（src/views/voucher/InvoiceImport.vue / api/invoice.js）。
 *
 * 大批次解析要几十秒，上传请求不能一直挂着。上传成功后页面应立刻拿到
 * PARSING 批次，轮询详情，解析完成后自动展示结果；失败时显示可读原因。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const VIEW = fs.readFileSync(
  new URL('../src/views/voucher/InvoiceImport.vue', import.meta.url), 'utf8')
const API = fs.readFileSync(
  new URL('../src/api/invoice.js', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK  ', name); pass++ }
  catch (e) { console.log('  FAIL', name, '—', e.message); fail++ }
}

console.log('== 上传不等待解析 ==')

t('上传成功后启动批次轮询，而不是直接宣布解析完成', () => {
  const m = VIEW.match(/async function upload\(\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 upload')
  assert.match(m[0], /startBatchPolling\(batch\.value\.id\)/)
  assert.doesNotMatch(m[0], /解析完成/)
})

t('上传按钮不转圈，文案就是「上传」', () => {
  const m = VIEW.match(/<el-button[^>]*@click="upload"[^>]*>[\s\S]*?<\/el-button>/)
  assert.ok(m, '找不到上传按钮')
  assert.doesNotMatch(m[0], /:loading="uploading"/)
  assert.doesNotMatch(m[0], /上传并在后台解析/)
  assert.match(m[0], /上传中/)
})

t('上传成功先报成功，再刷新列表', () => {
  const m = VIEW.match(/async function upload\(\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 upload')
  const okAt = m[0].indexOf('上传成功')
  const reloadAt = m[0].indexOf('loadAll')
  assert.ok(okAt > 0, '没有上传成功的提示')
  assert.ok(reloadAt > okAt, '成功提示要早于列表刷新')
})

t('轮询详情走 getBatch，且解析中就继续等', () => {
  const m = VIEW.match(/async function pollBatch\(id\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 pollBatch')
  assert.match(m[0], /invoiceApi\.getBatch/)
  assert.match(m[0], /latest\.status === 'PARSING'/)
  assert.match(m[0], /setTimeout/)
})

t('轮询 GET 必须跳过前端缓存', () => {
  const m = API.match(/export const getBatch[\s\S]*?\.then\(r => r\.data\)/)
  assert.ok(m, '找不到 getBatch')
  assert.match(m[0], /skipCache:\s*true/)
})

t('解析完成后刷新历史并提示张数', () => {
  const m = VIEW.match(/async function pollBatch\(id\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 pollBatch')
  assert.match(m[0], /await loadAll\(\)/)
  assert.match(m[0], /解析完成：\$\{latest\.total\} 张发票/)
})

t('解析失败显示服务端原因，不继续转圈', () => {
  const m = VIEW.match(/async function pollBatch\(id\) \{[\s\S]*?\n\}/)
  assert.ok(m, '找不到 pollBatch')
  assert.match(m[0], /latest\.status === 'FAILED'/)
  assert.match(m[0], /latest\.message/)
})

console.log('== 解析中与失败的界面 ==')

t('解析中隐藏需要发票记录的操作和空表', () => {
  assert.match(VIEW, /batch\.status === 'PARSING'/)
  assert.match(VIEW, /v-if="batch\.status !== 'PARSING' && batch\.status !== 'FAILED'" :data="visibleInvoices"/)
})

t('失败批次仍可作废', () => {
  const m = VIEW.match(/<el-button[^>]*@click="discard"[^>]*>/)
  assert.ok(m, '找不到作废按钮')
  assert.match(m[0], /batch\.status !== 'PARSING'/)
})

t('历史状态能显示解析中与解析失败', () => {
  assert.match(VIEW, /PARSING: '解析中'/)
  assert.match(VIEW, /FAILED: '解析失败'/)
})

console.log(`\n${pass} passed, ${fail} failed`)
if (fail) process.exit(1)
