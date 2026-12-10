/**
 * 账套的**分组**与**组内序号**（src/utils/bookGroups.js，**线上那份源码**）。
 *
 *  这里钉的是三件事：
 *  1. **组内序号各组从 01 起** —— 两组各三本，两个 01、02、03。
 *  2. **磁贴与顶栏下拉共用同一份** —— 同一本账在两处必须是同一个号。
 *  3. **拖动只管组内** —— 组员在整份列表里不连续时（交错），并回去
 *     仍要保住组内先后，且别的组一动不动。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const server = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const {
  groupKeyOf, groupScope, groupSections, mergeScope, seqText, UNGROUPED
} = await server.ssrLoadModule('/src/utils/bookGroups.js')
const { dropInto, moveBy } = await server.ssrLoadModule('/src/utils/bookOrder.js')

const BOOKS = fs.readFileSync(new URL('../src/views/book/BookManager.vue', import.meta.url), 'utf8')
const LAYOUT = fs.readFileSync(new URL('../src/layouts/MainLayout.vue', import.meta.url), 'utf8')

let pass = 0, fail = 0
const t = (name, fn) => {
  try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ }
}

/** 一本账：id 与它归哪一组。 */
const b = (id, groupId = null) => ({ id, name: '账套' + id, group_id: groupId })
/** 某一段里的账套 id。 */
const ids = (rows) => rows.map((x) => x.id)
/** 某一段里的序号。 */
const seqs = (rows) => rows.map((x) => x.seqText)

console.log('== 序号：两位数，从 01 起 ==')

t('1 → 01，9 → 09，10 → 10', () => {
  assert.equal(seqText(1), '01')
  assert.equal(seqText(9), '09')
  assert.equal(seqText(10), '10')
  assert.equal(seqText(100), '100', '三位数也不能被截掉')
})

console.log('')
console.log('== 分段：每组各自从 01 起 ==')

const GROUPS = [
  { id: 1, name: '自营', sort_order: 0 },
  { id: 2, name: '租金', sort_order: 1 },
]
const LIST = [
  b(10, 1), b(11, 2), b(12, 1), b(13, 2), b(14), b(15, 1),
]

t('每一组各自从 01 起连号', () => {
  const secs = groupSections(LIST, GROUPS)
  const self = secs.find((s) => s.id === 1)
  const rent = secs.find((s) => s.id === 2)
  assert.deepEqual(seqs(self.books), ['01', '02', '03'])
  assert.deepEqual(seqs(rent.books), ['01', '02'])
  assert.deepEqual(ids(self.books), [10, 12, 15], '组内先后按列表顺序')
})

t('没分组的账套落在「未分组」那一段，也从 01 起', () => {
  const secs = groupSections(LIST, GROUPS)
  const none = secs.find((s) => s.isUngrouped)
  assert.deepEqual(ids(none.books), [14])
  assert.deepEqual(seqs(none.books), ['01'])
})

t('「未分组」排在最后 —— 用户整理出来的那几组是**要看的东西**', () => {
  const secs = groupSections(LIST, GROUPS)
  assert.equal(secs[secs.length - 1].isUngrouped, true)
  assert.equal(secs[0].name, '自营')
})

t('一个组都没有：全在「未分组」里，序号照旧从 01 起', () => {
  const secs = groupSections([b(1), b(2), b(3)], [])
  assert.equal(secs.length, 1)
  assert.equal(secs[0].isUngrouped, true)
  assert.deepEqual(seqs(secs[0].books), ['01', '02', '03'])
})

t('空组也要看得见（刚建好还没搬账套进去的组不能凭空消失）', () => {
  const secs = groupSections(LIST, [...GROUPS, { id: 3, name: '空组', sort_order: 2 }])
  const empty = secs.find((s) => s.id === 3)
  assert.ok(empty, '空组不见了')
  assert.equal(empty.books.length, 0)
})

t('组序按 sort_order 排（不是按 id）', () => {
  const secs = groupSections(LIST, [
    { id: 9, name: '后', sort_order: 5 },
    { id: 8, name: '前', sort_order: 1 },
  ])
  assert.deepEqual(secs.slice(0, 2).map((s) => s.name), ['前', '后'])
})

t('不给号的那本不占号（收着的那一本不在公开列表里）', () => {
  const secs = groupSections([b(1, 1), b(2, 1), b(3, 1)], [{ id: 1, name: '自营' }], {
    skipSeq: (x) => x.id === 2,
  })
  const g = secs.find((s) => s.id === 1)
  assert.deepEqual(seqs(g.books), ['01', '', '02'], '跳过去的那本不占号，后面的照连')
})

console.log('')
console.log('== 拖动只管组内 ==')

t('组员在整份列表里不连续时，拿到的是**自己那一组**', () => {
  const scope = groupScope(LIST, 12)
  assert.deepEqual(ids(scope.members), [10, 12, 15], 'B 组那两本不该混进来')
})

t('拖动只动本组，别的组一动不动', () => {
  const scope = groupScope(LIST, 10)
  // 把 10 拖到 12 后面（组内往后挪一格）
  const moved = dropInto(scope.members, 10, 1, true)
  assert.deepEqual(ids(moved), [12, 10, 15])
  const next = mergeScope(LIST, scope, moved)
  const sec = groupSections(next, GROUPS).find((s) => s.id === 1)
  assert.deepEqual(ids(sec.books), [12, 10, 15], '组内先后变了')
  const rent = groupSections(next, GROUPS).find((s) => s.id === 2)
  assert.deepEqual(ids(rent.books), [11, 13], '别的组被动了')
  assert.deepEqual(ids(next), [12, 11, 10, 13, 14, 15], '整份列表的槽位没乱')
})

t('键盘挪一格也只在本组里', () => {
  const scope = groupScope(LIST, 10)
  const moved = moveBy(scope.members, 10, 1)
  assert.deepEqual(ids(moved), [12, 10, 15])
  const next = mergeScope(LIST, scope, moved)
  const sec = groupSections(next, GROUPS).find((s) => s.id === 1)
  assert.deepEqual(seqs(sec.books), ['01', '02', '03'], '序号跟着组内先后走')
})

t('组内到头了：动不了（返回 null，不发请求）', () => {
  const scope = groupScope(LIST, 15)
  assert.equal(moveBy(scope.members, 15, 1), null)
})

t('不在列表里的 id 不许动', () => {
  assert.equal(groupScope(LIST, 999), null)
})

console.log('')
console.log('== 组件确实用上了（源码级断言） ==')

t('磁贴页按组分段，序号显示在磁贴左上角那个方块里', () => {
  assert.match(BOOKS, /groupSections\(/)
  assert.match(BOOKS, /v-for="sec in sections"/)
  assert.match(BOOKS, /class="book-tile-icon"[^>]*>\{\{ row\.seqText \}\}/,
    '磁贴左上角没有显示组内序号')
  assert.doesNotMatch(BOOKS, /<Folder \/>/, '那个位置还放文件夹图标')
})

t('磁贴上有分组下拉（换组 / 新建组）', () => {
  assert.match(BOOKS, /book-group-select/)
  assert.match(BOOKS, /onPickGroup/)
})

t('拖动与键盘排序都走组内（不越组）', () => {
  assert.match(BOOKS, /groupScope\(/)
  assert.match(BOOKS, /mergeScope\(/)
})

t('顶栏下拉按组分段，选项带组内序号', () => {
  assert.match(LAYOUT, /el-option-group/)
  assert.match(LAYOUT, /groupSections\(/)
  assert.match(LAYOUT, /book-opt-seq/)
  assert.match(LAYOUT, /bookSelectOptions\(store\.books, store\.currentBook\)/)
})

console.log('')
console.log('== 内置的「内部账套分组」 ==')

const INTERNAL_ONE = { id: 20, name: '甲', group_id: null, internal_group: true }
const INTERNAL_TWO = { id: 21, name: '乙', group_id: null, internal_group: true }
const MIXED = [b(10, 1), b(11, 2), b(12, 1), INTERNAL_ONE, b(13, 2)]

t('归档的那本单独成一段，排在最后', () => {
  const secs = groupSections(MIXED, GROUPS)
  const last = secs[secs.length - 1]
  // 分组列表里显示**简称**
  assert.equal(last.name, '内部账套')
  assert.equal(last.isInternal, true)
  assert.deepEqual(ids(last.books), [20])
})

t('归档的那本不再出现在个人分组或未分组里', () => {
  const secs = groupSections(MIXED, GROUPS)
  for (const sec of secs) {
    if (sec.isInternal) continue
    assert.ok(!ids(sec.books).includes(20), '归档的那本在 ' + sec.name + ' 里又出现了一次')
  }
})

t('内置分组自己也是从 01 起连号', () => {
  const secs = groupSections([INTERNAL_ONE, INTERNAL_TWO], GROUPS)
  const last = secs[secs.length - 1]
  assert.deepEqual(seqs(last.books), ['01', '02'])
})

t('普通浏览器里（没有 showInternal）一个都没有时那一段不出现', () => {
  const secs = groupSections(LIST, GROUPS)
  assert.equal(secs.some((x) => x.isInternal), false)
})

t('壳模式下（showInternal）那一段空着也在，和自己建的空组一样', () => {
  const secs = groupSections(LIST, GROUPS, { showInternal: true })
  const last = secs[secs.length - 1]
  assert.equal(last.isInternal, true)
  assert.equal(last.name, '内部账套')
  assert.deepEqual(ids(last.books), [])
})

t('内置分组里的账与别的不算一组（拖动不越段）', () => {
  const scope = groupScope(MIXED, 20)
  assert.deepEqual(ids(scope.members), [20])
})

t('内置分组那一段不是「未分组」，也不可改名/删除', () => {
  const secs = groupSections(MIXED, GROUPS)
  const last = secs[secs.length - 1]
  assert.equal(last.isUngrouped, false)
  assert.equal(last.isInternal, true)
})

console.log('')
console.log(fail ? `通过 ${pass} / 失败 ${fail}` : `通过 ${pass} / 失败 0`)
process.exit(fail ? 1 : 0)
