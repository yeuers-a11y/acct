/**
 * 共享卡对账 —— 纯业务逻辑与数据结构变换（零 Vue / DOM 依赖）。
 *
 * 与后端 `app/sharedcard/service.py` 对齐：
 *   - 金额一律按整数分（`amount_cents`）或十进制字符串运算，不碰浮点；
 *   - 银行侧方向：IN（收入）↔ 账面借方 DEBIT，OUT（支出）↔ 账面贷方 CREDIT；
 *   - 核对组快照字段名与顺序严格遵循服务端签名校验契约。
 */
import { moneyText, reportNumber } from '../utils/format.js'

export const DIRECTION_LABEL = {
  IN: '收入',
  OUT: '支出',
  UNKNOWN: '认不出',
}

export const ALLOC_LABEL = {
  ALLOCATED: '已归属',
  PRESCREENED: '初筛',
  VOUCHER_POSTED: '账上已有凭证',
}

/**
 * 6 套低饱和财会柔色，按成员账套顺序循环分配，用于快速分辨跨账套分录与分账。
 */
const BOOK_TONES = [
  { bg: '#eff6ff', color: '#1d4ed8', border: '#bfdbfe' },
  { bg: '#ecfdf5', color: '#047857', border: '#a7f3d0' },
  { bg: '#f5f3ff', color: '#6d28d9', border: '#ddd6fe' },
  { bg: '#fffbeb', color: '#b45309', border: '#fde68a' },
  { bg: '#fdf2f8', color: '#be185d', border: '#fbcfe8' },
  { bg: '#f1f5f9', color: '#334155', border: '#cbd5e1' },
]

export function bookTone(bookId, books = []) {
  const index = books.findIndex(b => Number(b.id ?? b.book_id) === Number(bookId))
  const slot = index >= 0 ? index % BOOK_TONES.length : Math.abs(Number(bookId) || 0) % BOOK_TONES.length
  return BOOK_TONES[slot]
}

/** 金额加千分位（全程字符串，不碰浮点）。 */
export function money(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim()
  if (!raw) return '—'
  return reportNumber(raw)
}

/** 整数分 → 千分位元文字。 */
export function cash(cents) {
  if (cents === null || cents === undefined) return '—'
  return moneyText(cents)
}

/** (2026, 8) -> "2026-08" */
export function monthLabel(year, month) {
  return String(year).padStart(4, '0') + '-' + String(month).padStart(2, '0')
}

/** 上一个月（YYYY-MM）。 */
export function previousMonth(month) {
  const parts = String(month || '').split('-').map(Number)
  if (!parts[0] || !parts[1]) return ''
  const idx = parts[0] * 12 + parts[1] - 2
  return monthLabel(Math.floor(idx / 12), (idx % 12) + 1)
}

/** 对账单月份周围的候选月份。 */
export function monthChoices(center, span = 3) {
  const parts = String(center || '').split('-')
  const year = Number(parts[0])
  const month = Number(parts[1])
  if (!year || !month) return []
  const out = []
  for (let offset = -span; offset <= span; offset += 1) {
    const index = year * 12 + (month - 1) + offset
    out.push(monthLabel(Math.floor(index / 12), (index % 12) + 1))
  }
  return out
}

/** 勾选/取消某个月份后返回按时间排序的新列表。 */
export function toggleMonth(effective, label) {
  const set = new Set(effective || [])
  if (set.has(label)) {
    set.delete(label)
    return Array.from(set).sort()
  }
  set.add(label)
  return Array.from(set).sort()
}

/** 差额样式类：正负一眼可分。 */
export function diffClass(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim()
  if (!raw) return 'sc-muted'
  if (raw.startsWith('-')) return 'sc-danger'
  if (raw === '0.00' || raw === '0') return 'sc-ok'
  return 'sc-warn'
}

/** 导出期间闭区间筛选（start/end 为空或倒置返回空数组）。 */
export function monthsInRange(months, start, end) {
  if (!start || !end || start > end) return []
  return (months || []).filter(month => month >= start && month <= end)
}

/** 十进制元字符串 → 整数分（无效返回 null）。 */
export function toCents(value) {
  if (value === null || value === undefined) return null
  const match = String(value).trim().match(/^(-?)(\d+)(?:\.(\d{1,2}))?$/)
  if (!match) return null
  return (match[1] ? -1 : 1) * (Number(match[2]) * 100 + Number((match[3] || '').padEnd(2, '0')))
}

/** 按策略推算账面查找期间列表。 */
export function inheritedScope(bankMonth, months, policy) {
  const basis = bankMonth ? [bankMonth] : (months || [])
  return [
    ...new Set(
      basis.flatMap(m => {
        if (!m) return []
        if (policy === 'same') return [m]
        if (policy === 'both') return [previousMonth(m), m]
        return [previousMonth(m)]
      }).filter(Boolean),
    ),
  ].sort()
}

export function signedTx(tx) {
  return Number.isSafeInteger(tx?.amount_cents)
    ? tx.amount_cents * (tx.direction === 'IN' ? 1 : -1)
    : 0
}

export function signedEntry(entry) {
  return Number.isSafeInteger(entry?.amount_cents)
    ? entry.amount_cents * (entry.direction === 'DEBIT' ? 1 : -1)
    : 0
}

/** 容缺组 = 流水先对上、账面还差一截（或反之），组内 diff_cents 非零。 */
export function isPartialGroup(group) {
  return Number.isSafeInteger(group?.diff_cents) && group.diff_cents !== 0
}

/**
 * 容缺组还需补入的带符号银行净额（正 = 需补收入 IN，负 = 需补支出 OUT）。
 *
 * 与后端 `_top_up` 同口径：
 * - 有快照时直接用 `entrySigned - oldBankSigned`，无论是少到账、多付待退款
 *   还是 MIXED 收支混组都精确；
 * - 无快照时退回按 `direction` 与 `diff_cents` 推算。
 */
export function partialGroupGapSigned(group) {
  if (!isPartialGroup(group)) return 0
  if (group.entry_snapshot?.length) {
    const oldBankSigned = (group.bank_snapshot || []).reduce((n, t) => n + signedTx(t), 0)
    const entrySigned = group.entry_snapshot.reduce((n, e) => n + signedEntry(e), 0)
    return entrySigned - oldBankSigned
  }
  return group.direction === 'OUT' ? group.diff_cents : -group.diff_cents
}

/**
 * 分录在配对/补缺时的目标带符号金额：
 * 处于有效（非 stale）容缺组时按该组待补缺口算，否则按分录自身借贷金额算。
 */
export function entryTargetSigned(entry, group) {
  if (isPartialGroup(group)) return partialGroupGapSigned(group)
  return signedEntry(entry)
}

/**
 * 勾选/取消勾选账面分录：
 * 若该分录属于某个容缺组，自动连选（或一并取消）同一容缺组的全部其余分录，
 * 确保容缺组作为一个整体显示和补平缺口。
 */
export function toggleEntrySelection(selectedIds, entryId, { entryGroupOf, entryMap } = {}) {
  const next = new Set(selectedIds || [])
  const group = entryGroupOf ? entryGroupOf(entryId) : null
  if (group && isPartialGroup(group)) {
    const groupIds = (group.entries || []).filter(id => !entryMap || entryMap.has(id))
    if (!groupIds.includes(entryId)) groupIds.push(entryId)
    if (next.has(entryId)) {
      for (const id of groupIds) next.delete(id)
    } else {
      for (const id of groupIds) next.add(id)
    }
    return next
  }
  if (next.has(entryId)) next.delete(entryId)
  else next.add(entryId)
  return next
}

export function groupBooks(group, bookMap) {
  const list = (Array.isArray(group?.books) ? group.books : [])
    .filter(b => b && Number.isSafeInteger(b.book_id))
    .map(b => ({
      book_id: b.book_id,
      name: bookMap.get(b.book_id)?.name || String(b.book_id),
      amount_cents: Number.isSafeInteger(b.amount_cents) ? b.amount_cents : null,
    }))
  if (list.length) return list
  if (!group || group.book_id === null || group.book_id === undefined) return []
  return [{
    book_id: group.book_id,
    name: bookMap.get(group.book_id)?.name || String(group.book_id),
    amount_cents: Number.isSafeInteger(group.amount_cents) ? group.amount_cents : null,
  }]
}

export function groupOwnership(group, bookMap) {
  if (!group) return ''
  const books = groupBooks(group, bookMap)
  if (books.length > 1 && books.every(b => b.amount_cents !== null)) {
    return books.map(b => `${b.name} ${cash(b.amount_cents)}`).join(' + ')
  }
  return books[0] ? books[0].name : ''
}

export function ownerConflict(tx, ownerOverrides) {
  return tx?.ownership === 'CONFLICT' && !(ownerOverrides && ownerOverrides.has(tx.id))
}

export function ownerOfTx(tx, group, ownerOverrides) {
  if (group && group.book_id) return group.book_id
  if (ownerOverrides && ownerOverrides.has(tx.id)) return ownerOverrides.get(tx.id)
  return tx?.owner_book_id ?? null
}

export function ownershipLabel(tx, group, bookMap, ownerOverrides) {
  if (ownerConflict(tx, ownerOverrides)) return '归属冲突'
  if (group) {
    const label = groupOwnership(group, bookMap)
    return label ? `${label} · 人工核对` : '归属待定'
  }
  const owner = ownerOverrides && ownerOverrides.has(tx.id)
    ? ownerOverrides.get(tx.id)
    : tx?.owner_book_id
  if (!owner) return '归属待定'
  const source = ownerOverrides && ownerOverrides.has(tx.id)
    ? '人工指定'
    : tx?.ownership === 'MANUAL'
      ? '人工'
      : '初筛'
  return `${bookMap.get(owner)?.name || '原账套'} · ${source}`
}

export function chainGaps(issues, txMap, month) {
  return (issues || [])
    .filter(i => i.kind === 'balance_gap')
    .map(i => ({ issue: i, tx: txMap.get(i.transaction) }))
    .filter(g => g.tx && (!month || String(g.tx.tx_date || '').startsWith(month)))
}

export function computeChainDiff(values) {
  if (!values || values.opening == null || values.debit == null || values.credit == null || values.closing == null) {
    return 0
  }
  return values.closing - (values.opening + values.debit - values.credit)
}

export function exactCandidates(tx, entries, inLedgerScope, entryGroupOf = null) {
  if (
    !tx
    || !Number.isSafeInteger(tx.amount_cents)
    || tx.amount_cents <= 0
    || (tx.direction !== 'IN' && tx.direction !== 'OUT')
  ) {
    return []
  }
  const txSigned = signedTx(tx)
  return (entries || []).filter(e => {
    if (inLedgerScope && !inLedgerScope(e)) return false
    const g = entryGroupOf ? entryGroupOf(e.id) : null
    if (g) {
      if (!isPartialGroup(g) || g.stale) return false
      return partialGroupGapSigned(g) === txSigned
    }
    return Number.isSafeInteger(e.amount_cents)
      && e.amount_cents > 0
      && signedEntry(e) === txSigned
  })
}

/**
 * 计算单笔银行流水在账面侧的等额候选目标数（同一容缺组含多笔分录时只计 1 个候选目标）。
 */
export function exactCandidateTargetCount(tx, entries, inLedgerScope, entryGroupOf = null) {
  const matched = exactCandidates(tx, entries, inLedgerScope, entryGroupOf)
  if (!entryGroupOf) return matched.length
  const seenPartialGroups = new Set()
  let count = 0
  for (const e of matched) {
    const g = entryGroupOf(e.id)
    if (g && isPartialGroup(g)) {
      if (!seenPartialGroups.has(g.id)) {
        seenPartialGroups.add(g.id)
        count += 1
      }
    } else {
      count += 1
    }
  }
  return count
}

/**
 * 筛选工作台银行侧待核对流水（排除已进入有效核对组的行）。
 */
export function filterPendingBankRows(transactions, {
  bankMonth = '',
  direction = 'ALL',
  query = '',
  lane = 'pending',
  bankOrder = 'asc',
  txGroupOf,
  ownerConflictOf,
  exactCandidatesOf,
  ownershipLabelOf,
  latestNewIds = [],
  matchTargetSigned = 0,
} = {}) {
  const normQuery = String(query || '').trim().toLowerCase().replaceAll(',', '')
  const newSet = new Set(latestNewIds)
  const base = (transactions || []).filter(tx => {
    if (txGroupOf && txGroupOf(tx.id)) return false
    if (bankMonth && !String(tx.tx_date || '').startsWith(bankMonth)) return false
    if (direction !== 'ALL' && tx.direction !== direction) return false
    if (!normQuery) return true
    const haystack = [
      tx.purpose,
      tx.summary,
      tx.counterparty,
      tx.amount,
      ownershipLabelOf ? ownershipLabelOf(tx) : '',
    ].join(' ').toLowerCase().replaceAll(',', '')
    return haystack.includes(normQuery)
  })

  const byLane = base.filter(tx => {
    if (lane === 'pending' || lane === 'all') return true
    if (lane === 'conflict') return ownerConflictOf ? ownerConflictOf(tx) : false
    if (lane === 'candidates') return exactCandidatesOf ? exactCandidatesOf(tx).length > 0 : false
    if (lane === 'new') return newSet.has(tx.id)
    if (lane === 'match') return matchTargetSigned !== 0 && signedTx(tx) === matchTargetSigned
    return true
  })

  return bankOrder === 'desc' ? byLane.slice().reverse() : byLane
}

/**
 * 筛选工作台账面侧待核对分录（未入组或处于容缺组的分录），并按匹配度排序。
 */
export function filterPendingLedgerEntries(entries, {
  inLedgerScope,
  entryGroupOf,
  ledgerBook = 'ALL',
  ledgerQuery = '',
  onlyPartial = false,
  selectedEntryIds = new Set(),
  pickedBank = [],
} = {}) {
  const bankTargetSigned = pickedBank.reduce((total, row) => total + signedTx(row), 0)
  const targetAbs = Math.abs(bankTargetSigned)
  const bankAmountSet = new Set(pickedBank.map(t => t.amount_cents))
  const normQuery = String(ledgerQuery || '').trim().toLowerCase().replaceAll(',', '')

  const matchTargetOf = e => {
    const g = entryGroupOf ? entryGroupOf(e.id) : null
    if (g && isPartialGroup(g)) {
      return g.stale ? 0 : partialGroupGapSigned(g)
    }
    return signedEntry(e)
  }

  return (entries || [])
    .filter(e => {
      if (inLedgerScope && !inLedgerScope(e)) return false
      const g = entryGroupOf ? entryGroupOf(e.id) : null
      if (g && !isPartialGroup(g)) return false
      if (onlyPartial && !isPartialGroup(g)) return false
      if (ledgerBook !== 'ALL' && Number(e.book_id) !== Number(ledgerBook)) return false
      if (!normQuery) return true
      const gapText = g && isPartialGroup(g) ? cash(Math.abs(g.diff_cents)) : ''
      const haystack = [e.book_name, e.summary, e.voucher_no, e.subject_code, e.amount, gapText]
        .join(' ')
        .toLowerCase()
        .replaceAll(',', '')
      return haystack.includes(normQuery)
    })
    .slice()
    .sort((a, b) => {
      const targetA = matchTargetOf(a)
      const targetB = matchTargetOf(b)
      return Number(selectedEntryIds.has(b.id)) - Number(selectedEntryIds.has(a.id))
        || Number(bankTargetSigned !== 0 && targetB === bankTargetSigned)
          - Number(bankTargetSigned !== 0 && targetA === bankTargetSigned)
        || Number(targetAbs > 0 && Math.abs(targetB) === targetAbs)
          - Number(targetAbs > 0 && Math.abs(targetA) === targetAbs)
        || Number(bankAmountSet.has(Math.abs(targetB))) - Number(bankAmountSet.has(Math.abs(targetA)))
        || String(a.book_name || '').localeCompare(String(b.book_name || ''), 'zh')
        || String(a.voucher_date || '').localeCompare(String(b.voucher_date || ''))
        || a.id - b.id
    })
}

/**
 * 校验将多个容缺组（或容缺组 + 新凭证/新流水）合并为一个更大核对组。
 * 与后端 `_merge_groups` 保持同一套净额、方向、权限与原因口径。
 */
export function evaluateMergeGroups({
  groups = [],
  pickedBank = [],
  newEntries = [],
  allSelectedEntries = [],
  canWriteBooks = [],
  bookMap,
  diffNote = '',
  ownerOf,
  ownerConflictOf,
  txMap = null,
} = {}) {
  const uniqueGroups = []
  const seenGroupIds = new Set()
  for (const g of groups || []) {
    if (g && !seenGroupIds.has(g.id)) {
      seenGroupIds.add(g.id)
      uniqueGroups.push(g)
    }
  }

  const existingBankSnaps = []
  const seenBankIds = new Set()
  const existingEntrySnaps = []
  const seenEntryIds = new Set()
  const inheritedNotes = []

  for (const g of uniqueGroups) {
    const note = String(g.note || '').trim()
    if (note && !inheritedNotes.includes(note)) inheritedNotes.push(note)
    for (const t of g.bank_snapshot || []) {
      if (t && !seenBankIds.has(t.id)) {
        seenBankIds.add(t.id)
        existingBankSnaps.push(t)
      }
    }
    for (const e of g.entry_snapshot || []) {
      if (e && !seenEntryIds.has(e.id)) {
        seenEntryIds.add(e.id)
        existingEntrySnaps.push(e)
      }
    }
  }

  const extraEntries = (newEntries || []).filter(e => e && !seenEntryIds.has(e.id))
  const existingBankSigned = existingBankSnaps.reduce((n, t) => n + signedTx(t), 0)
  const existingEntrySigned = existingEntrySnaps.reduce((n, e) => n + signedEntry(e), 0)
  const newBankSigned = (pickedBank || []).reduce((n, t) => n + signedTx(t), 0)
  const newEntrySigned = extraEntries.reduce((n, e) => n + signedEntry(e), 0)
  const combinedBankSigned = existingBankSigned + newBankSigned
  const combinedEntrySigned = existingEntrySigned + newEntrySigned
  const totalBankCount = existingBankSnaps.length + (pickedBank || []).length
  const totalEntryCount = existingEntrySnaps.length + extraEntries.length
  const inheritedNote = inheritedNotes.join('；').slice(0, 500)

  let diff
  if (totalBankCount === 0) {
    diff = combinedEntrySigned === 0 ? 0 : -Math.abs(combinedEntrySigned)
  } else if (combinedBankSigned !== 0 && combinedEntrySigned !== 0 && Math.sign(combinedBankSigned) === Math.sign(combinedEntrySigned)) {
    diff = Math.abs(combinedBankSigned) - Math.abs(combinedEntrySigned)
  } else if (combinedBankSigned === 0 && combinedEntrySigned === 0) {
    diff = 0
  } else {
    diff = combinedBankSigned - combinedEntrySigned
  }

  const combinedEntries = [...existingEntrySnaps, ...extraEntries]
  const bookIds = [...new Set(combinedEntries.map(e => e.book_id).filter(id => id !== null && id !== undefined))]
  const shares = bookIds
    .map(id => ({
      book_id: id,
      name: bookMap?.get(id)?.name || String(id),
      amount: (totalBankCount === 0 && combinedEntrySigned === 0)
        ? combinedEntries.filter(e => e.book_id === id).reduce((n, e) => n + (e.amount_cents || 0), 0)
        : Math.abs(combinedEntries.filter(e => e.book_id === id).reduce((n, e) => n + signedEntry(e), 0)),
    }))
    .sort((a, b) => b.amount - a.amount || a.book_id - b.book_id)

  const base = {
    bankTotal: combinedBankSigned,
    entryTotal: combinedEntrySigned,
    rawEntryTotal: combinedEntrySigned,
    diff,
    ok: false,
    needsNote: diff !== 0,
    bank: pickedBank || [],
    entries: allSelectedEntries.length ? allSelectedEntries : extraEntries,
    books: shares,
    mergeGroups: uniqueGroups,
    mergeGroupIds: uniqueGroups.map(g => g.id),
    existingBankCount: existingBankSnaps.length,
    totalBankCount,
    totalEntryCount,
    newEntryCount: extraEntries.length,
    inheritedNote,
  }

  if (uniqueGroups.length < 2 && !extraEntries.length) {
    return { ...base, text: '请选择至少两个容缺组，或同时勾选要并入的新凭证。' }
  }
  if (uniqueGroups.some(g => !isPartialGroup(g) || g.direction === 'OFFSET' || !(g.entry_snapshot?.length))) {
    return { ...base, text: '只有含账面分录且未核平的容缺组可以合并。' }
  }
  if (uniqueGroups.some(g => g.stale)) {
    return { ...base, text: '待合并的容缺组来源已变化，请先在「关联对照」核实原组或撤销后重对。' }
  }

  const permBookIds = new Set(bookIds)
  for (const g of uniqueGroups) {
    if (g.book_id !== null && g.book_id !== undefined) permBookIds.add(g.book_id)
    for (const b of groupBooks(g, bookMap)) permBookIds.add(b.book_id)
  }
  if (extraEntries.some(e => e.reference_ok === false) || [...permBookIds].some(b => !canWriteBooks.includes(b))) {
    return { ...base, text: '所选分录缺少唯一标识或没有相关账套的写权限，不能合并。' }
  }

  const liveExistingBanks = existingBankSnaps.map(s => txMap?.get(s.id) || s)
  const allBankCheck = [...liveExistingBanks, ...(pickedBank || [])]
  if (allBankCheck.some(t => t.has_legacy_voucher)) {
    return { ...base, text: '所选项目有历史制证状态，需要先核实既有凭证关联。' }
  }
  if (ownerConflictOf && allBankCheck.some(t => ownerConflictOf(t))) {
    return { ...base, text: '所选交易存在归属冲突，请先查看来源并选择归属。' }
  }
  if (ownerOf && bookIds.length && allBankCheck.some(t => ownerOf(t) && !bookIds.includes(ownerOf(t)))) {
    return { ...base, text: '账面账套与银行交易既有归属不一致，请先核实归属。' }
  }

  const effectiveNote = String(diffNote || '').trim() || inheritedNote
  const groupPrefix = uniqueGroups.length > 1
    ? `合并 ${uniqueGroups.length} 个容缺组`
    : '容缺组并入新凭证'

  if (totalBankCount === 0) {
    if (combinedEntrySigned === 0) {
      return {
        ...base,
        offset: true,
        needsNote: false,
        ok: true,
        text: `${groupPrefix} · 借贷自平转为账面互抵 · 共 ${totalEntryCount} 笔分录 · ${shares.map(b => b.name).join(' + ')}。`,
      }
    }
    if (!effectiveNote) {
      return { ...base, ledgerPartial: true, needsNote: true, text: '合并后仍有容缺差额，请先写明容缺原因。' }
    }
    const needDir = combinedEntrySigned > 0 ? '收入' : '支出'
    return {
      ...base,
      ledgerPartial: true,
      needsNote: true,
      ok: true,
      text: `${groupPrefix} · 账面容缺待补${needDir} ${cash(Math.abs(combinedEntrySigned))} · 共 ${totalEntryCount} 笔分录${extraEntries.length ? `（含新并入 ${extraEntries.length} 笔）` : ''}。`,
    }
  }

  if (combinedBankSigned === 0) {
    if (combinedEntrySigned !== 0) {
      return { ...base, text: '合并后银行流水收支相抵净额为零，无法与非零账面分录配对，请核对后再选。' }
    }
  } else {
    if (!combinedEntrySigned) {
      return { ...base, text: '合并后账面分录借贷抵平净额为零，无法与非零银行净额配对。' }
    }
    if (Math.sign(combinedBankSigned) !== Math.sign(combinedEntrySigned)) {
      return { ...base, text: '合并后银行净额与账面净额方向相反，请核对后再选。' }
    }
  }

  if (diff !== 0 && !effectiveNote) {
    return { ...base, needsNote: true, text: '合并后仍有容缺差额，请先写明容缺原因。' }
  }

  return {
    ...base,
    needsNote: diff !== 0,
    ok: true,
    text: diff === 0
      ? `${groupPrefix}并核平 · 共 ${totalBankCount} 笔银行流水 ↔ ${totalEntryCount} 笔账面分录。`
      : `${groupPrefix}为更大容缺组 · 合并后差额 ${cash(diff)} · 共 ${totalBankCount} 笔银行流水 ↔ ${totalEntryCount} 笔账面分录。`,
  }
}

/**
 * 校验当前双侧勾选状态，返回可否确认及精确提示。
 */
export function evaluateVerdict({
  pickedBank = [],
  pickedEntries = [],
  txGroupOf,
  entryGroupOf,
  canWriteBooks = [],
  bookMap,
  diffNote = '',
  ownerOf,
  ownerConflictOf,
  txMap = null,
} = {}) {
  const bankTotal = pickedBank.reduce((n, t) => n + signedTx(t), 0)
  const rawEntryTotal = pickedEntries.reduce((n, e) => n + signedEntry(e), 0)
  // 与后端 `_confirm` 一致：同向双侧差额 = |银行净额| - |账面净额|（负 = 银行少于账面，正 = 银行多于账面）。
  let diff
  if (bankTotal !== 0 && rawEntryTotal !== 0 && Math.sign(bankTotal) === Math.sign(rawEntryTotal)) {
    diff = Math.abs(bankTotal) - Math.abs(rawEntryTotal)
  } else if (bankTotal === 0 && rawEntryTotal !== 0) {
    diff = -Math.abs(rawEntryTotal)
  } else {
    diff = bankTotal - rawEntryTotal
  }
  const base = {
    bankTotal,
    entryTotal: rawEntryTotal,
    rawEntryTotal,
    diff,
    ok: false,
    needsNote: false,
    bank: pickedBank,
    entries: pickedEntries,
  }

  if (!pickedEntries.length && !pickedBank.length) {
    return { ...base, text: '选择账面分录；银行流水留空时可做账面互抵或账面容缺核对。' }
  }
  if (
    pickedBank.some(t => !Number.isSafeInteger(t.amount_cents) || t.amount_cents <= 0)
    || pickedEntries.some(e => !Number.isSafeInteger(e.amount_cents) || e.amount_cents <= 0)
  ) {
    return { ...base, text: '含金额不明或非正金额，请先核实原始数据。' }
  }
  if (
    pickedBank.some(t => t.direction !== 'IN' && t.direction !== 'OUT')
    || pickedEntries.some(e => e.direction !== 'DEBIT' && e.direction !== 'CREDIT')
  ) {
    return { ...base, text: '含方向不明的流水或分录，请先核实原始数据。' }
  }

  const held = pickedEntries.map(e => entryGroupOf(e.id)).filter(Boolean)
  if (pickedBank.some(t => txGroupOf(t.id)) || held.some(g => !isPartialGroup(g))) {
    return { ...base, text: '已有有效核对组占用了所选项目，请先撤销原核对。' }
  }

  // 银行收支自平（不选账面分录，银行收入与支出等额抵平）
  if (!pickedEntries.length) {
    if (pickedBank.some(t => t.has_legacy_voucher)) {
      return { ...base, text: '所选项目有历史制证状态，需要先核实既有凭证关联。' }
    }
    if (pickedBank.some(t => ownerConflictOf(t))) {
      return { ...base, text: '所选交易存在归属冲突，请先查看来源并选择归属。' }
    }
    const bankDirs = new Set(pickedBank.map(t => t.direction))
    if (bankDirs.size < 2 || bankTotal !== 0) {
      return { ...base, text: '选择账面分录；或勾选等额的收入与支出流水做银行收支互抵。' }
    }
    if (!canWriteBooks.length || pickedBank.some(t => ownerOf(t) && !canWriteBooks.includes(ownerOf(t)))) {
      return { ...base, text: '没有所选流水归属账套的写权限，不能确认。' }
    }
    const inTotal = pickedBank.filter(t => t.direction === 'IN').reduce((n, t) => n + t.amount_cents, 0)
    return {
      ...base,
      books: [],
      bankOffset: true,
      mixed: true,
      ok: true,
      text: `银行收支互抵 · 收入 ${cash(inTotal)} = 支出 ${cash(inTotal)} · ${pickedBank.length} 笔银行流水（不涉及账面分录）。`,
    }
  }

  // 容缺组补流水 / 多容缺组合并（含并入新凭证）
  if (held.length) {
    const uniqueGroups = []
    const seenGroupIds = new Set()
    for (const g of held) {
      if (!seenGroupIds.has(g.id)) {
        seenGroupIds.add(g.id)
        uniqueGroups.push(g)
      }
    }
    const newEntries = pickedEntries.filter(e => !entryGroupOf(e.id))
    if (uniqueGroups.length > 1 || newEntries.length > 0) {
      return evaluateMergeGroups({
        groups: uniqueGroups,
        pickedBank,
        newEntries,
        allSelectedEntries: pickedEntries,
        canWriteBooks,
        bookMap,
        diffNote,
        ownerOf,
        ownerConflictOf,
        txMap,
      })
    }
    const target = uniqueGroups[0]
    const gapSigned = partialGroupGapSigned(target)
    const topupBase = {
      ...base,
      topup: target,
      entryTotal: gapSigned,
      gapSigned,
      diff: target.diff_cents,
      needsNote: false,
    }
    if (target.direction === 'OFFSET') {
      return { ...topupBase, text: '账面互抵组不能补流水。' }
    }
    if (target.stale) {
      return { ...topupBase, text: '这个容缺组的来源已变化，请先在「关联对照」核实原组或撤销后重对。' }
    }
    const targetBookIds = [
      ...new Set([
        ...groupBooks(target, bookMap).map(b => b.book_id),
        ...(target.book_id !== null && target.book_id !== undefined ? [target.book_id] : []),
      ]),
    ]
    const permBooks = targetBookIds.length
      ? targetBookIds
      : [...new Set(pickedEntries.map(e => e.book_id))]
    if (permBooks.some(b => !canWriteBooks.includes(b))) {
      return { ...topupBase, text: '没有这个容缺组所属账套的写权限，不能补流水。' }
    }
    if (!pickedBank.length) {
      const needDir = gapSigned > 0 ? '收入' : '支出'
      const needAmt = cash(Math.abs(gapSigned))
      const actionHint = target.diff_cents > 0 ? '冲平多出差额' : '补平缺口'
      return {
        ...topupBase,
        text: `容缺组待补 · 需补${needDir} ${needAmt} ${actionHint}，请在左侧勾选对应流水；也可继续勾选其他容缺组或新凭证合并为更大的组。`,
      }
    }
    if (pickedBank.some(t => t.has_legacy_voucher)) {
      return { ...topupBase, text: '所选项目有历史制证状态，需要先核实既有凭证关联。' }
    }
    if (pickedBank.some(t => ownerConflictOf(t))) {
      return { ...topupBase, text: '所选交易存在归属冲突，请先查看来源并选择归属。' }
    }
    if (targetBookIds.length && pickedBank.some(t => ownerOf(t) && !targetBookIds.includes(ownerOf(t)))) {
      return { ...topupBase, text: '账面账套与既有归属不一致，请先核实归属。' }
    }
    let after
    if (target.entry_snapshot?.length) {
      const oldBankSigned = (target.bank_snapshot || []).reduce((n, t) => n + signedTx(t), 0)
      const entrySigned = target.entry_snapshot.reduce((n, e) => n + signedEntry(e), 0)
      const newBankSigned = oldBankSigned + bankTotal
      if (!newBankSigned || (entrySigned !== 0 && Math.sign(newBankSigned) !== Math.sign(entrySigned))) {
        return { ...topupBase, text: '补入流水后银行净额与账面方向相反或为零，请核对后再选。' }
      }
      after = Math.abs(newBankSigned) - Math.abs(entrySigned)
    } else {
      const sign = target.direction === 'OUT' ? -1 : 1
      const addInDir = pickedBank.reduce((n, t) => n + signedTx(t) * sign, 0)
      after = target.diff_cents + addInDir
    }
    const addLabel = cash(Math.abs(bankTotal))
    return {
      ...topupBase,
      diff: after,
      ok: true,
      text: `补流水到容缺组 · 本次净补 ${addLabel} · 补后差额 ${cash(after)} · ${pickedBank.length} 笔银行流水${after === 0 ? '；差额归零，这一组已核平。' : '。'}`,
    }
  }

  const books = [...new Set(pickedEntries.map(e => e.book_id))]
  if (pickedEntries.some(e => !e.reference_ok) || books.some(b => !canWriteBooks.includes(b))) {
    return { ...base, text: '所选分录缺少唯一标识或没有账套写权限，不能确认。' }
  }

  // 无银行流水：借贷等额做账面互抵；借贷净额非零时写明原因可做账面侧容缺核对（先归组、待补流水）
  if (!pickedBank.length) {
    const debit = pickedEntries.filter(e => e.direction === 'DEBIT').reduce((n, e) => n + e.amount_cents, 0)
    const credit = pickedEntries.filter(e => e.direction === 'CREDIT').reduce((n, e) => n + e.amount_cents, 0)
    if (debit > 0 && credit > 0 && debit === credit) {
      const shares = books
        .map(id => ({
          book_id: id,
          name: bookMap.get(id)?.name || String(id),
          amount: pickedEntries.filter(e => e.book_id === id).reduce((n, e) => n + e.amount_cents, 0),
        }))
        .sort((a, b) => b.amount - a.amount || a.book_id - b.book_id)
      return {
        ...base,
        books: shares,
        offset: true,
        ok: true,
        text: `账面互抵 · 借方 ${cash(debit)} = 贷方 ${cash(credit)} · ${pickedEntries.length} 笔分录 · ${shares.map(b => b.name).join(' + ')}。`,
      }
    }
    const shares = books
      .map(id => ({
        book_id: id,
        name: bookMap.get(id)?.name || String(id),
        amount: Math.abs(pickedEntries.filter(e => e.book_id === id).reduce((n, e) => n + signedEntry(e), 0)),
      }))
      .sort((a, b) => b.amount - a.amount || a.book_id - b.book_id)
    if (!String(diffNote || '').trim()) {
      return {
        ...base,
        books: shares,
        ledgerPartial: true,
        needsNote: true,
        text: '未选银行流水且借贷净额不为零：账面互抵要求借贷相等；若做账面容缺核对，请先写明容缺原因。',
      }
    }
    const needDir = rawEntryTotal > 0 ? '收入' : '支出'
    return {
      ...base,
      books: shares,
      ledgerPartial: true,
      needsNote: true,
      ok: true,
      text: `账面容缺核对 · 待补${needDir} ${cash(Math.abs(rawEntryTotal))} · ${pickedEntries.length} 笔账面分录 · ${shares.map(b => b.name).join(' + ')}。`,
    }
  }

  if (pickedBank.some(t => t.has_legacy_voucher)) {
    return { ...base, text: '所选项目有历史制证状态，需要先核实既有凭证关联。' }
  }
  if (pickedBank.some(t => ownerConflictOf(t))) {
    return { ...base, text: '所选交易存在归属冲突，请先查看来源并选择归属。' }
  }

  const isMixed = new Set(pickedBank.map(t => t.direction)).size > 1
  if (bankTotal === 0) {
    if (rawEntryTotal !== 0) {
      return { ...base, text: '所选银行流水收支相抵后净额为零，无法与非零账面分录配对。' }
    }
  } else {
    if (!rawEntryTotal) {
      return { ...base, text: '所选账面分录借贷抵平后净额为零，无法与非零银行净额配对。' }
    }
    if (Math.sign(rawEntryTotal) !== Math.sign(bankTotal)) {
      return { ...base, text: '所选账面净额与收付方向相反，请核对后再选。' }
    }
  }
  if (pickedBank.some(t => ownerOf(t) && !books.includes(ownerOf(t)))) {
    return { ...base, text: '账面账套与既有归属不一致，请先核实归属。' }
  }
  if (diff !== 0 && !String(diffNote || '').trim()) {
    return { ...base, needsNote: true, text: '两侧金额有差额。可以容缺对应，请先写明差额原因。' }
  }

  const shares = books
    .map(id => ({
      book_id: id,
      name: bookMap.get(id)?.name || String(id),
      amount: Math.abs(pickedEntries.filter(e => e.book_id === id).reduce((n, e) => n + signedEntry(e), 0)),
    }))
    .sort((a, b) => b.amount - a.amount || a.book_id - b.book_id)

  const summaryPrefix = isMixed
    ? (diff === 0 ? '收支净额核平' : `收支净额容缺对应 · 差额 ${cash(diff)}`)
    : (diff === 0 ? '两侧合计一致' : `容缺对应 · 差额 ${cash(diff)}`)

  return {
    ...base,
    books: shares,
    mixed: isMixed,
    needsNote: diff !== 0,
    ok: true,
    text: `${summaryPrefix} · ${pickedBank.length} 笔银行流水 ↔ ${pickedEntries.length} 笔账面分录 · ${shares.map(b => b.name).join(' + ')}。`,
  }
}

export function buildBankSnapshot(t) {
  return Object.fromEntries(
    ['id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents']
      .map(k => [k, t[k] ?? null]),
  )
}

export function buildEntrySnapshot(e) {
  return Object.fromEntries(
    ['id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period', 'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status']
      .map(k => [k, e[k] ?? null]),
  )
}

export function resolveExportDefaultMonths(imports = []) {
  const latest = [...imports].sort((a, b) => String(b.period_end || '').localeCompare(String(a.period_end || '')))[0]
  if (!latest) return []
  const declared = String(latest.declared_match_months || '')
    .split(/[,，;]/)
    .map(x => x.trim())
    .filter(x => /^\d{4}-\d{2}$/.test(x))
    .sort()
  if (declared.length) return declared
  const out = []
  let m = String(latest.period_start || '').slice(0, 7)
  const last = String(latest.period_end || '').slice(0, 7)
  for (let i = 0; i < 120 && m && m <= last; i += 1) {
    out.push(m)
    const [y, mm] = m.split('-').map(Number)
    const n = y * 12 + mm
    m = `${Math.floor(n / 12)}-${String((n % 12) + 1).padStart(2, '0')}`
  }
  return out
}

/**
 * 组装「关联对照」页所需的富化核对组数据。
 * 两侧均以组内 snapshot 为主，若实时数据仍在则补充对方户名、用途、来源数、科目名称与本账余额。
 */
export function enrichReconciliationGroups(groups = [], { txMap, entryMap, bookMap, active = true } = {}) {
  return (groups || []).map(g => {
    const books = groupBooks(g, bookMap)
    const bankItems = (g.bank_snapshot && g.bank_snapshot.length
      ? g.bank_snapshot
      : (g.bank || []).map(id => txMap?.get(id)).filter(Boolean)
    ).map(snap => {
      const live = txMap?.get(snap.id) || null
      return {
        id: snap.id,
        tx_date: snap.tx_date || live?.tx_date || '',
        tx_time: snap.tx_time || live?.tx_time || '',
        direction: snap.direction || live?.direction || '',
        amount_cents: snap.amount_cents ?? live?.amount_cents ?? null,
        balance_cents: snap.balance_cents ?? live?.balance_cents ?? null,
        amount: live?.amount || (Number.isSafeInteger(snap.amount_cents) ? cash(snap.amount_cents).replaceAll(',', '') : ''),
        counterparty: live?.counterparty || '',
        purpose: live?.purpose || '',
        summary: live?.summary || '',
        sources: live?.sources || [],
        live,
      }
    })

    const entryItems = (g.entry_snapshot && g.entry_snapshot.length
      ? g.entry_snapshot
      : (g.entries || []).map(id => entryMap?.get(id)).filter(Boolean)
    ).map(snap => {
      const live = entryMap?.get(snap.id) || null
      const bid = snap.book_id ?? live?.book_id
      return {
        id: snap.id,
        book_id: bid,
        book_name: bookMap?.get(bid)?.name || live?.book_name || String(bid ?? ''),
        voucher_id: snap.voucher_id ?? live?.voucher_id ?? null,
        voucher_no: snap.voucher_no || live?.voucher_no || '',
        voucher_date: snap.voucher_date || live?.voucher_date || '',
        period: snap.period || live?.period || '',
        subject_code: snap.subject_code || live?.subject_code || '',
        subject_name: live?.subject_name || '',
        summary: snap.summary || live?.summary || '',
        direction: snap.direction || live?.direction || '',
        amount_cents: snap.amount_cents ?? live?.amount_cents ?? null,
        voucher_status: snap.voucher_status || live?.voucher_status || '',
        book_balance_cents: live?.book_balance_cents ?? null,
        missingLive: entryMap ? !live : false,
        live,
      }
    })

    const gap = Number.isSafeInteger(g.diff_cents) ? g.diff_cents : 0
    const isOffset = g.direction === 'OFFSET' || (!bankItems.length && entryItems.length > 0 && gap === 0)
    const isMixed = g.direction === 'MIXED'
    const kind = !active
      ? 'revoked'
      : g.stale
        ? 'stale'
        : isOffset
          ? 'offset'
          : gap !== 0
            ? 'partial'
            : isMixed
              ? 'mixed'
              : 'balanced'

    const bankMonths = [...new Set(bankItems.map(t => String(t.tx_date || '').slice(0, 7)).filter(Boolean))].sort()
    const ledgerPeriods = [...new Set(entryItems.map(e => e.period).filter(Boolean))].sort()
    const bookIds = new Set([
      ...books.map(b => Number(b.book_id)),
      ...entryItems.map(e => Number(e.book_id)),
    ].filter(Boolean))

    return {
      ...g,
      active,
      kind,
      gap,
      books,
      bookIds,
      bankItems,
      entryItems,
      bankMonths,
      ledgerPeriods,
    }
  })
}

/**
 * 筛选富化后的核对组（支持按凭证号、分录摘要、银行对方/用途、金额、账套、月份与状态搜索）。
 */
export function filterReconciliationGroups(enriched = [], {
  query = '',
  bookId = 'ALL',
  bankMonth = '',
  ledgerMonth = '',
  status = 'all_active',
} = {}) {
  const normQuery = String(query || '').trim().toLowerCase().replaceAll(',', '')
  return (enriched || []).filter(g => {
    if (status === 'all_active' && !g.active) return false
    if (status === 'revoked' && g.active) return false
    if (status !== 'all_active' && status !== 'revoked') {
      if (!g.active || g.kind !== status) return false
    }
    if (bookId !== 'ALL' && !g.bookIds.has(Number(bookId))) return false
    if (bankMonth && !g.bankMonths.includes(bankMonth)) return false
    if (ledgerMonth && !g.ledgerPeriods.includes(ledgerMonth)) return false
    if (!normQuery) return true

    const parts = [
      g.note,
      cash(g.amount_cents),
      cash(g.entry_amount_cents),
      cash(g.gap),
      ...g.books.map(b => b.name),
      ...g.bankItems.flatMap(t => [
        t.tx_date,
        t.counterparty,
        t.purpose,
        t.summary,
        cash(t.amount_cents),
      ]),
      ...g.entryItems.flatMap(e => [
        e.book_name,
        e.voucher_no,
        e.voucher_date,
        e.period,
        e.subject_code,
        e.subject_name,
        e.summary,
        cash(e.amount_cents),
      ]),
    ]
    const haystack = parts.join(' ').toLowerCase().replaceAll(',', '')
    return haystack.includes(normQuery)
  })
}

/**
 * 当前用户是否拥有该核对组涉及全部账套的写权限。
 */
export function canWriteReconciliationGroup(group, canWriteBooks = []) {
  if (!group || !Array.isArray(canWriteBooks) || !canWriteBooks.length) return false
  const writable = new Set(canWriteBooks.map(Number))
  const required = new Set()
  if (group.bookIds) {
    for (const bid of group.bookIds) {
      if (Number(bid)) required.add(Number(bid))
    }
  }
  if (Array.isArray(group.books)) {
    for (const b of group.books) {
      if (b && Number(b.book_id)) required.add(Number(b.book_id))
    }
  }
  if (Number(group.book_id)) required.add(Number(group.book_id))
  if (!required.size) return writable.size > 0
  return [...required].every(bid => writable.has(bid))
}

/**
 * 解析某会计期间的账面资金线四项指标（全部账套合计或单账套）。
 * 当顶层合计字段为空但 books 中已有可读成员账套锚点时，按已覆盖账套照常汇总显示。
 */
export function resolveLedgerPeriodValues(period, ledgerBook = 'ALL') {
  if (!period) return null
  if (ledgerBook === 'ALL') {
    const opening = toCents(period.opening)
    const debit = toCents(period.debit)
    const credit = toCents(period.credit)
    const closing = toCents(period.closing)
    if (opening !== null || debit !== null || credit !== null || closing !== null) {
      return { opening, debit, credit, closing }
    }
    const books = (period.books || []).filter(
      item => Number.isSafeInteger(item?.opening_cents)
        && Number.isSafeInteger(item?.debit_cents)
        && Number.isSafeInteger(item?.credit_cents)
        && Number.isSafeInteger(item?.closing_cents),
    )
    if (!books.length) return { opening: null, debit: null, credit: null, closing: null }
    return {
      opening: books.reduce((sum, b) => sum + b.opening_cents, 0),
      debit: books.reduce((sum, b) => sum + b.debit_cents, 0),
      credit: books.reduce((sum, b) => sum + b.credit_cents, 0),
      closing: books.reduce((sum, b) => sum + b.closing_cents, 0),
    }
  }
  const b = (period.books || []).find(item => item.book_id === Number(ledgerBook))
  return b ? {
    opening: b.opening_cents,
    debit: b.debit_cents,
    credit: b.credit_cents,
    closing: b.closing_cents,
  } : null
}
