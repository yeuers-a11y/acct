/**
 * 账套磁贴的**分组**与**组内序号**的纯判定。
 *
 *  **为什么序号在前端算。**
 *
 *  序号是「这一组里的第几本」，它跟着**当前的顺序**走；而拖动磁贴时，
 *  顺序先在本地变（落库是松手之后的事）。后端此刻给的序号会立刻变旧 ——
 *  磁贴上写着「03」而它其实已经是第 2 本，就是这种「先变旧」的产物。
 *  所以后端只给「这本账归哪一组」（`group_id`），序号在这里算。
 *
 *  **磁贴与顶栏下拉共用这一份。** 两处各算一套的话，同一本账在磁贴上
 *  是 02、在下拉里是 03 —— 用户会以为是两个功能各自有一套号。
 *
 *  **分组是每个人各自一份**（与磁贴排序同源）：组序、组内序号、
 *  「谁在谁前面」都是**布局**，不写进账套本身。
 *
 * **还有一个内置分组，它不是个人的。**放进它就是**归档**（全局生效）：
 * 普通浏览器打开时这些账套哪儿都不出现（后端已经筛掉了），
 * 只有从 exe 壳打开才看得见（一个独立的段）。
 */

/** 未分组。0 而不是 null：下拉框里 null 不好当值用。 */
export const UNGROUPED = 0

/**
 * 内置分组在**分组列表里显示的名字**：用简称「内部账套」（四个字）。
 *
 * 全称是「内部账套分组」（服务端 ``backend/app/accounting/archive.py`` 那一份）；
 * 分段标题、磁贴的分组下拉、顶栏下拉里一律显示简称 —— 它与用户自己建的组
 * 并排出现在同一张列表里，带个「分组」后缀反而像是另一类东西。
 */
export const INTERNAL_GROUP_NAME = '内部账套'

/** 内置分组的 key。它不在「个人分组」那张表里，所以用一段不会撞上的前缀。 */
export const INTERNAL_GROUP_KEY = 'internal'

/** 内置分组的 id。负数：个人分组的 id 是自增正整数，不会碰上。 */
export const INTERNAL_GROUP_ID = -1

/**
 * 这本账是不是在内置「内部账套分组」里（= 归档了）。
 *
 * **判据只有一个字段**（``internal_group``）：放进强制组 = 归档，两者是同一件事。
 */
export const isInternalBook = (book) => !!book?.internal_group

/**
 * 这一本归哪个组（`UNGROUPED` = 未分组）。
 *
 *  **为什么用 0 而不是 null。** 后端那一列可空（NULL = 未分组），
 *  而界面上「未分组」是一个**能选的目标**，得有个值当它。
 *  0 在库里不可能出现（id 是自增正整数），所以不会与真分组撞。
 */
export const groupKeyOf = (book) => Number(book?.group_id) || UNGROUPED

/**
 * 这本账属于**哪一段**（拉动与编号都按这个走）。
 *
 * **个人分组的键是 ``g:<id>``，内置分组的键是另一个前缀**——两者不会碰上。
 */
export const sectionKeyOf = (book) =>
  (isInternalBook(book) ? INTERNAL_GROUP_KEY : 'g:' + groupKeyOf(book))

/** 组内序号：两位数，从 01 起。 */
export const seqText = (n) => String(Number(n) || 0).padStart(2, '0')

/**
 * 给一段组员连号。**跳号的那几本不给号**（`skipSeq`）——
 * 它们不参与这一段的编号（比如刚切账套、刚建的账套）。
 */
function numbered(members, skip) {
  let n = 0
  return members.map((b) => {
    if (skip(b)) return { ...b, seq: null, seqText: '' }
    n += 1
    return { ...b, seq: n, seqText: seqText(n) }
  })
}

/**
 * 把账套列表按组切开，每段里的账套带**组内序号**。
 *
 *  **段序**：先按用户自己排的组序（`sort_order`），「未分组」排在最后。
 *  「未分组」在最后而不是最前：用户整理出来的那几组是**要看的东西**，
 *  剩下的兜底桶压在末尾更顺眼。
 *
 *  **空组也在**：刚建好还没搬账套进去的组要看得见 ——
 *  不然用户建完组一回头它不见了，以为自己没建成功。
 *
 * @param {Array} books 当前顺序的账套（有序！）
 * @param {Array} groups 分组（`{id, name, sort_order}`）
 *  **「内部账套」那一段只在 ``showInternal`` 为真时出现**（壳模式，
 *  即请求带着壳的标记时）—— 与用户自己建的组一样，空着也在。
 *  普通浏览器里这一段与下拉里的那一项都不出现；万一列表里真有内部账套
 *  （后端本该已经筛掉），也照样单独成段，一本账不会混进别的组。
 *
 * @param {{skipSeq?: (book: object) => boolean, showInternal?: boolean}} [options]
 * @returns {Array} 每一段：`{key, id, name, isUngrouped, books}`
 */
export function groupSections(books, groups, options = {}) {
  const rows = Array.isArray(books) ? books : []
  const skip = options.skipSeq || (() => false)
  const list = (Array.isArray(groups) ? groups : []).slice().sort(
    (a, b) => (Number(a.sort_order) || 0) - (Number(b.sort_order) || 0)
      || (Number(a.id) || 0) - (Number(b.id) || 0)
  )
  // **内置分组的那几本单独成段。**
  //
  // 它们既不在某个个人分组里，也不该在「未分组」里——
  // 一本账只能出现一次。
  //
  // 两个维度不同：个人分组每人一份（写进账套的授权行），
  // 内置分组写进账套本身（**对所有人生效**）。
  const internal = rows.filter(isInternalBook)
  const rest = rows.filter((b) => !isInternalBook(b))
  const sections = []
  for (const g of list) {
    const gid = Number(g.id) || UNGROUPED
    sections.push({
      key: 'g:' + gid,
      id: gid,
      name: g.name || '',
      isUngrouped: false,
      isInternal: false,
      books: numbered(rest.filter((b) => groupKeyOf(b) === gid), skip),
    })
  }
  sections.push({
    key: 'g:' + UNGROUPED,
    id: UNGROUPED,
    name: '未分组',
    isUngrouped: true,
    isInternal: false,
    books: numbered(rest.filter((b) => groupKeyOf(b) === UNGROUPED), skip),
  })
  // **内置分组排在最后**：它是兜底位置（用户自己摆的那些组才是要看的东西）。
  // **只在壳模式下出现**（showInternal）：普通浏览器里后端已经把内部账套
  // 从列表里筛掉了（见 backend/app/core/shellmode.py），这一段也不该露面。
  if (options.showInternal || internal.length) {
    sections.push({
      key: INTERNAL_GROUP_KEY,
      id: INTERNAL_GROUP_ID,
      name: INTERNAL_GROUP_NAME,
      isUngrouped: false,
      isInternal: true,
      books: numbered(internal, skip),
    })
  }
  return sections
}

/**
 * 这本账在**它自己那一组**里的位置：组里的成员按当前列表顺序。
 *
 *  拖动与键盘排序都只在这一段里算 —— **组间移动走磁贴上的分组下拉**，
 *  拖到别的组那一段去不算数（否则「组内序号」立刻乱了）。
 */
export function groupScope(list, id) {
  const rows = Array.isArray(list) ? list : []
  const target = rows.find((b) => b.id === id)
  if (!target) return null
  // **别发现**：内置分组里的那几本不在任何个个人分组里（它们的个人分组可能是空），
  // 而会被当成「未分组」的一员拖进去——拖动会把它当成另一个分组的成员。
  const key = sectionKeyOf(target)
  return { key, members: rows.filter((b) => sectionKeyOf(b) === key) }
}

/**
 * 把组内的新顺序并回整份列表：组员占的那些位置换成新顺序里的对应项。
 *
 *  **按「第几个组员」对位，而不是按位置切片。** 组员在整份列表里
 *  不一定是连续的 —— 分组是**另一个维度**，磁贴的全局先后是另一个维度，
 *  两者不冲突。于是「第 2 个组员」在新顺序里排第 1，落到整份列表里
 *  就该占原来「第 2 个组员」的那个位置。
 */
export function mergeScope(list, scope, nextMembers) {
  const rows = Array.isArray(list) ? list : []
  const members = scope?.members || []
  if (!members.length) return rows
  const memberIds = new Set(members.map((b) => b.id))
  let i = 0
  return rows.map((b) => {
    if (!memberIds.has(b.id)) return b
    const next = nextMembers[i]
    i += 1
    return next ?? b
  })
}
