/**
 * 审核页「修改前 / 确认后拟保存」两栏的**对位与差异**（纯函数，不碰 DOM）。
 *
 * 页面只做渲染，判断「这一格变没变」「这一笔是不是新增」全部在这里，
 * 这样同一份规则不会在模板里再写一遍，也方便直接拿真实形状的提案去测。
 *
 * **金额全程按字符串/整数分处理，不经过浮点**：快照里的金额是两位小数字符串
 * （后端口径），折成 BigInt 分再比，`-0.00` 与 `0.00` 视为相等。
 */
import { moneyCents } from './amountGrid'
import { moneyText, reportNumber } from './format'

/** 凭证头字段（左右两栏逐行对照），顺序就是页面上从上到下的顺序。 */
const HEADER_FIELDS = [
  ['voucher_date', '日期'],
  ['voucher_no', '凭证号'],
  ['status', '状态'],
  ['remark', '备注'],
]

/** 分录里参与「变没变」判断的字段。 */
const ENTRY_FIELDS = [
  ['subject_id', '科目'],
  ['subject_code', '科目编码'],
  ['subject_name', '科目名称'],
  ['subject_year', '科目年度'],
  ['direction', '方向'],
  ['amount', '金额'],
  ['summary', '摘要'],
]

/** 金额的显示文字：千分位 + 原样两位小数（不经过浮点）。 */
export function amountText(value) {
  return reportNumber(value)
}

/** 这一笔是不是红字（负数）。与凭证页同一口径：负数 = 红字冲销。 */
export function isRedAmount(value) {
  return moneyCents(value) < 0n
}

function entriesOf(snapshot) {
  return Array.isArray(snapshot?.entries) ? snapshot.entries : []
}

/**
 * 一栏的借贷合计。
 *
 * **按分录累加，不读快照自带的 debit/credit**：快照里的合计是「服务端算的
 * 那一份」，而对照要回答的是「页面上这些分录加起来是多少」—— 两者一旦不一致
 * （服务端合计来自被改之前的版本），页面就会显示一对互相打架的数字。
 * 只有**没有分录**时（纯合计回执）才退回去用快照自带的数。
 */
export function voucherTotals(snapshot) {
  const entries = entriesOf(snapshot)
  if (!entries.length) {
    return snapshot?.debit != null || snapshot?.credit != null
      ? { debit: amountText(snapshot?.debit), credit: amountText(snapshot?.credit) }
      : { debit: '', credit: '' }
  }
  let debit = 0n
  let credit = 0n
  for (const entry of entries) {
    const cents = moneyCents(entry?.amount)
    if (String(entry?.direction || '').toUpperCase() === 'CREDIT') credit += cents
    else debit += cents
  }
  return { debit: moneyText(debit), credit: moneyText(credit) }
}

function headerValue(snapshot, key) {
  const value = snapshot?.[key]
  if (value === null || value === undefined) return ''
  return String(value)
}

function sameEntryField(a, b, key) {
  if (key === 'amount') return moneyCents(a?.amount) === moneyCents(b?.amount)
  const left = a?.[key] === null || a?.[key] === undefined ? '' : String(a[key])
  const right = b?.[key] === null || b?.[key] === undefined ? '' : String(b[key])
  return left === right
}

function sameEntry(a, b) {
  return ENTRY_FIELDS.every(([key]) => sameEntryField(a, b, key))
}

function changedEntryFields(a, b) {
  return ENTRY_FIELDS.filter(([key]) => !sameEntryField(a, b, key)).map(([, label]) => label)
}

/** 快照没有稳定分录 id：先匹配原样行，再匹配唯一科目；有歧义就展示增删，不猜差额。 */
function alignEntries(before, after) {
  const pairs = new Map()
  const used = new Set()
  const bind = (i, j) => { pairs.set(j, i); used.add(i) }
  after.forEach((a, j) => {
    const i = before.findIndex((b, i) => !used.has(i) && sameEntry(b, a))
    if (i >= 0) bind(i, j)
  })
  for (const keys of [['subject_id', 'direction'], ['subject_id']]) {
    after.forEach((a, j) => {
      if (pairs.has(j)) return
      const matches = (b) => keys.every((key) => sameEntryField(b, a, key))
      const candidates = before.map((b, i) => (!used.has(i) && matches(b) ? i : -1))
        .filter((i) => i >= 0)
      const remaining = after.filter((b, k) => !pairs.has(k) && matches(b))
      if (candidates.length === 1 && remaining.length === 1) bind(candidates[0], j)
    })
  }
  // 只有长度不变、已匹配行没有位移，才允许把同位置的换科目视为一次修改。
  if (before.length === after.length && [...pairs].every(([j, i]) => i === j)) {
    after.forEach((a, j) => {
      if (!pairs.has(j) && !used.has(j)) bind(j, j)
    })
  }
  const entries = after.map((a, j) => ({
    before: pairs.has(j) ? before[pairs.get(j)] : null,
    after: a,
  }))
  before.forEach((b, i) => {
    if (!used.has(i)) entries.push({ before: b, after: null })
  })
  const matched = [...pairs].sort(([a], [b]) => a - b).map(([, i]) => i)
  return {
    entries,
    orderChanged: matched.some((i, j) => j > 0 && i < matched[j - 1]),
  }
}

/**
 * 对照一张操作的前后快照。
 *
 * @param {{action:string, voucher_id?:number, before:object|null, after:object|null}} op
 * @returns {{
 *   create: boolean,
 *   fields: Array<{key,label,before,after,changed}>,
 *   totals: {before:{debit,credit}, after:{debit,credit}},
 *   entries: Array<{index:number,before:object|null,after:object|null,state:string,changedFields:string[]}>
 * }}
 */
export function compareVoucher(op) {
  const before = op?.before || null
  const after = op?.after || null
  const fields = HEADER_FIELDS.map(([key, label]) => ({
    key,
    label,
    before: headerValue(before, key),
    after: headerValue(after, key),
    // 确认后才生成的字段（跨月改日期时的 voucher_no）在 after 里是空的：
    // 那不算「改了」，页面上也不展示这一行，别让它多算成一处改动。
    changed: Boolean(before && after && after[key] !== null && after[key] !== undefined)
      && headerValue(before, key) !== headerValue(after, key),
  }))

  const beforeTotals = voucherTotals(before)
  const afterTotals = voucherTotals(after)
  const totalRows = [
    ['debit_total', '借方合计', 'debit'],
    ['credit_total', '贷方合计', 'credit'],
  ].map(([key, label, side]) => ({
    key,
    label,
    before: beforeTotals[side],
    after: afterTotals[side],
    changed: Boolean(before && after)
      && moneyCents(beforeTotals[side]) !== moneyCents(afterTotals[side]),
  }))

  const aligned = alignEntries(entriesOf(before), entriesOf(after))
  const entries = aligned.entries.map(({ before: b, after: a }, i) => {
    const state = !b ? 'added' : !a ? 'removed' : sameEntry(b, a) ? 'same' : 'changed'
    return {
      index: i + 1,
      before: b,
      after: a,
      state,
      changedFields: state === 'changed' ? changedEntryFields(b, a) : [],
    }
  })

  return {
    create: !before,
    orderChanged: aligned.orderChanged,
    fields: [...fields, ...totalRows],
    totals: { before: beforeTotals, after: afterTotals },
    entries,
  }
}

/**
 * 一条分录在「给人看」的口径下的样子。
 *
 * **为什么另起一套**：原始快照是给机器看的（科目 id、科目编码、科目年度、
 * DEBIT/CREDIT）。原样端到页面上，非专业用户看到的是一堆编号与英文状态值。
 * 这里只挑「科目名 + 借/贷 + 金额」，**编码与年度不上页** —— 看账的人要认的是
 * 科目名，编码只有一个用处：排障时对库。
 */
export function plainEntry(entry) {
  if (!entry) return null
  const direction = String(entry.direction || '').toUpperCase()
  return {
    subject: entry.subject_name || entry.subject_code || '未指定科目',
    dir: direction === 'CREDIT' ? '贷' : '借',
    amount: amountText(entry.amount),
    red: isRedAmount(entry.amount),
    summary: entry.summary || '',
  }
}

/** 有符号的差额（确认后 - 现在）。正数带 + 号。 */
function deltaText(before, after) {
  const diff = moneyCents(after) - moneyCents(before)
  if (diff === 0n) return ''
  return `${diff > 0n ? '+' : ''}${moneyText(diff)}`
}

/**
 * 一张操作在「给人看」的口径下的一行分录。
 *
 * `subjectChanged` / `amountChanged` / `summaryChanged` 说的是**这一处变没变**。
 * 页面上每个变了的字段都带一个文字标记 —— 一张凭证里「换了科目」和
 * 「金额改了」在屏幕上长得几乎一样，只靠左边那条颜色标记读不出来
 * （色弱用户更是完全读不出来）。
 */
export function plainEntryRow(row) {
  const changed = row.state === 'changed'
  return {
    index: row.index,
    state: row.state,
    before: plainEntry(row.before),
    after: plainEntry(row.after),
    subjectChanged: changed && ['subject_id', 'subject_code', 'subject_name', 'subject_year']
      .some((key) => !sameEntryField(row.before, row.after, key)),
    directionChanged: changed && !sameEntryField(row.before, row.after, 'direction'),
    amountChanged: changed && !sameEntryField(row.before, row.after, 'amount'),
    summaryChanged: changed && !sameEntryField(row.before, row.after, 'summary'),
    delta: changed && sameEntryField(row.before, row.after, 'subject_id')
      && sameEntryField(row.before, row.after, 'direction')
      ? deltaText(row.before.amount, row.after.amount) : '',
  }
}

/**
 * 一张操作在「给人看」的口径下的全貌（页面上那张对照表的数据源）。
 *
 * 与 {@link compareVoucher} 的关系：那是**逐字段**的机器视图（页面原来照着
 * 它把每个字段都印两遍）；这里是**给人看的**视图 —— 只留日期、凭证号、
 * 备注、分录与合计，状态/科目编码与年度一概不上页。
 *
 * **AI 能改的头字段只有两个**（日期、备注），凭证号与状态由服务端给。
 * 这两个里凡是真的变了，都得在两栏里显出来 —— 看不见的改动等于让人确认一份
 * 没看过的内容。
 *
 * 附单据张数不上页（小公司不看张数），AI 那边也不再接受这个字段，
 * 所以这里连字段都不用留。
 *
 * @returns {{
 *   create: boolean, title: string, date: string, dateBefore: string,
 *   dateChanged: boolean, voucherNo: string,
 *   remark: {before:string, after:string, changed:boolean},
 *   rows: Array<object>, total: {before:string, after:string, changed:boolean, delta:string},
 *   changed: boolean,
 * }}
 */
export function plainVoucher(op) {
  const diff = compareVoucher(op)
  const field = (key) => diff.fields.find((item) => item.key === key)
    || { before: '', after: '', changed: false }
  const remarkField = field('remark')
  const dateField = field('voucher_date')
  const noField = field('voucher_no')
  const rows = diff.entries.map(plainEntryRow)
  const beforeDebit = diff.totals.before.debit
  const afterDebit = diff.totals.after.debit
  const total = {
    before: beforeDebit,
    after: afterDebit,
    changed: Boolean(beforeDebit !== afterDebit),
    delta: deltaText(beforeDebit, afterDebit),
    /** 借贷两边是不是一样多（按**确认后**的那一份算）。 */
    balanced: moneyCents(diff.totals.after.debit) === moneyCents(diff.totals.after.credit),
  }
  return {
    create: diff.create,
    orderChanged: diff.orderChanged,
    title: op?.action === 'create_voucher' ? '新增一张凭证' : '修改一张凭证',
    date: dateField.after,
    dateBefore: dateField.before,
    dateChanged: dateField.changed,
    voucherNo: noField.after,
    remark: {
      before: remarkField.before,
      after: remarkField.after,
      changed: remarkField.changed,
    },
    rows,
    total,
    /**
     * 一共改了几处（凭证头字段 + 分录行）。
     *
     * **合计那两行不算**：合计是分录加出来的，把它算进去等于同一处改动数两次
     * （改一行金额，页面上会说「改了 2 处」）。
     */
    changedCount: diff.create ? 0 : diff.fields.filter((item) => item.changed && !item.key.endsWith('_total')).length
      + rows.filter((row) => row.state !== 'same').length,
    changed: diff.fields.some((item) => item.changed) || rows.some((row) => row.state !== 'same'),
  }
}

/** 一张操作在标题上怎么称呼。 */
export function operationLabel(op) {
  if (op?.action === 'create_voucher') return '新增凭证'
  if (op?.action === 'update_voucher') return '修改凭证'
  return '凭证操作'
}

/** 提案里一共有多少张凭证、几张新增几张修改（顶部摘要用）。 */
export function proposalCounts(proposal) {
  const ops = Array.isArray(proposal?.operations) ? proposal.operations : []
  return {
    total: ops.length,
    create: ops.filter((op) => op?.action === 'create_voucher').length,
    update: ops.filter((op) => op?.action === 'update_voucher').length,
  }
}
