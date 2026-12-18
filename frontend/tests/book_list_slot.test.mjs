/**
 * 顶栏账套下拉的选项，以及**旧的那套归档机制整套不在了**。
 *
 * 用 vite 的 ssrLoadModule 直接加载**真实的源码**（零新依赖）。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})

const { bookSelectOptions } = await server.ssrLoadModule('/src/utils/bookListSlot.js')

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), 'utf8')
const SLOT = read('../src/utils/bookListSlot.js')
const LAYOUT = read('../src/layouts/MainLayout.vue')
const BOOKS = read('../src/views/book/BookManager.vue')
const SESSION = read('../src/stores/session.js')
const API = read('../src/api/book.js')
const CLIENT = read('../src/api/client.js')
const MAIN = read('../src/main.js')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 一本账。 */
const b = (id, extra = {}) => ({ id, name: '账套' + id, ...extra })

console.log('== 顶栏下拉的选项 ==')

t('当前这本在列表里：原样返回，不补', () => {
  const rows = [b(1), b(2)]
  assert.equal(bookSelectOptions(rows, b(2)), rows)
})

t('当前这本不在列表里：补在最前面', () => {
  const rows = [b(1), b(2)]
  const out = bookSelectOptions(rows, b(9))
  assert.deepEqual(out.map((x) => x.id), [9, 1, 2])
})

t('没有当前账套：原样返回', () => {
  const rows = [b(1)]
  assert.equal(bookSelectOptions(rows, null), rows)
})

t('列表不是数组也不炸', () => {
  assert.deepEqual(bookSelectOptions(null, null), [])
})

console.log('')
console.log('== 旧的那套归档机制整套废弃了 ==')

t('连点计数没了（连点手势整套废弃）', () => {
  assert.doesNotMatch(SLOT, /pushTap/)
  assert.doesNotMatch(SLOT, /resetTaps/)
  assert.doesNotMatch(LAYOUT, /pushTap/)
  assert.doesNotMatch(LAYOUT, /resetTaps/)
})

t('归档会话那套接口没了', () => {
  for (const gone of ['listArchivedBooks', 'getArchiveLimits', 'openArchiveSession',
    'closeArchiveSession', 'clearBookArchive']) {
    assert.doesNotMatch(API, new RegExp(gone), '前端还在调 ' + gone)
  }
  assert.doesNotMatch(API, /archive-session/)
  assert.doesNotMatch(API, /archive-limits/)
})

t('store 里不再有归档状态与动作', () => {
  for (const gone of ['archivedMode', 'archivedBooks', 'archiveLimits', 'archiveCount',
    'archiveUntil', 'archiveSessionOpen', 'openArchivedList', 'exitArchivedMode',
    'refreshArchivedBooks', 'checkArchiveSession', 'touchArchiveActivity',
    'loadArchiveLimits', 'setArchiveCount']) {
    assert.doesNotMatch(SESSION, new RegExp(gone), 'store 里还有 ' + gone)
  }
})

t('拦截器不再挂归档钩子', () => {
  assert.doesNotMatch(CLIENT, /onArchiveExpired/)
  assert.doesNotMatch(CLIENT, /onArchiveActivity/)
  assert.doesNotMatch(CLIENT, /archiveBookIdOf/)
  assert.doesNotMatch(CLIENT, /ARCHIVE_SESSION_EXPIRED/)
  assert.doesNotMatch(MAIN, /onArchiveExpired/)
  assert.doesNotMatch(MAIN, /onArchiveActivity/)
})

t('磁贴页不再有「放回列表」那一套', () => {
  assert.doesNotMatch(BOOKS, /archivedMode/)
  assert.doesNotMatch(BOOKS, /restoreBook/)
  assert.doesNotMatch(BOOKS, /store\.archivedBooks/)
})

console.log('')
console.log('== 新机制：内置的「内部账套分组」 ==')

t('接口是 internal-group（放进它 = 归档）', () => {
  assert.match(API, /export const setInternalGroup/)
  assert.match(API, /export const clearInternalGroup/)
  assert.match(API, /\/internal-group/)
  assert.match(API, /internal_group/)
})

t('磁贴上**没有**单独的归入/移出按钮（内部账套走分组下拉）', () => {
  assert.doesNotMatch(BOOKS, /toggleInternalGroup/)
  assert.doesNotMatch(BOOKS, /internal-group-button/)
  assert.doesNotMatch(BOOKS, /归入内部账套分组|移出内部账套分组/)
})

t('分组下拉里有「内部账套」那一项，与个人分组并排', () => {
  assert.match(BOOKS, /:label="INTERNAL_GROUP_NAME" :value="INTERNAL_GROUP_ID"/)
  assert.match(BOOKS, /row\.internal_group \? INTERNAL_GROUP_ID/)
})

t('「新建分组」的标记不与内部账套的 id 撞上', () => {
  assert.match(BOOKS, /const NEW_GROUP = 'new'/)
})

t('放进内部账套**不二次确认**（和选别的组一样）', () => {
  assert.doesNotMatch(BOOKS, /confirmInternal/)
  assert.match(BOOKS, /v === INTERNAL_GROUP_ID[\s\S]*store\.setInternalGroup\(row\.id, true\)/)
})

t('挪出内部账套 = 先取出来，再换个人分组', () => {
  assert.match(BOOKS, /if \(row\.internal_group\) \{[\s\S]{0,200}?await store\.setInternalGroup\(row\.id, false\)/)
  assert.match(SESSION, /async setInternalGroup\(bookId, member\)/)
  assert.match(SESSION, /bookApi\.clearInternalGroup/)
})

t('「内部账套」那一项与那一段**只在壳里**出现', () => {
  // 判据在服务端（启动上下文里的 shell_mode），前端只照着渲染。
  assert.match(SESSION, /shell_mode/)
  assert.match(SESSION, /shellMode/)
  assert.match(BOOKS, /<el-option v-if="store\.shellMode" :label="INTERNAL_GROUP_NAME"/)
  assert.match(BOOKS, /showInternal: store\.shellMode/)
})

t('普通浏览器里放不进去（函数里也挡一道）', () => {
  assert.match(BOOKS, /if \(!store\.shellMode\)/)
})

t('只读账号选不了「内部账套」，也挪不出来', () => {
  assert.match(BOOKS, /:disabled="!store\.canWriteRole\(row\.role\)"/)
  assert.match(BOOKS, /:disabled="[^"]*row\.internal_group && !store\.canWriteRole\(row\.role\)[^"]*"/)
})

t('内置分组那一段不可改名也不可删', () => {
  assert.match(BOOKS, /!sec\.isUngrouped && !sec\.isInternal/)
})

console.log('')
console.log(fail ? `通过 ${pass} / 失败 ${fail}` : `通过 ${pass} / 失败 0`)
process.exit(fail ? 1 : 0)
