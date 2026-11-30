/**
 * 第二阶段（MCP 账务变更提案）的「给人看」视图与确认策略（纯函数）。
 *
 * **一套动作，一种呈现**：首期只改凭证（左右两栏分录对照）；第二阶段的动作
 * 各有各的业务内容 —— 删凭证要看到「释放了什么」，改科目要看到「所属年度与
 * 前后值」，记账要看到「每张凭证现在什么状态」，整理要看到「旧号→新号」，
 * 结转要看到「新分录和金额」，结账要看到「连带哪几个期间」。把它们全塞进
 * 凭证分录那张表里，用户确认的就不是他要确认的东西。
 *
 * 这里的每个动作都产出同一种结构：一串**左右对照的行**（`rows`）加几条
 * 业务说明（`notes`）。页面只管画，判断都在这里，方便直接拿真实形状的
 * 提案去测。
 *
 * **金额全程按字符串/整数分，不经过浮点**（口径与 `utils/proposalDiff.js`
 * 一致）：快照里的金额是两位小数字符串，折成 BigInt 分再比。
 */
import { moneyCents } from './amountGrid'
import { moneyText } from './format'
import { voucherTotals } from './proposalDiff'

/** 动作族 → 页面上的说法。 */
export const FAMILY_LABELS = {
  VOUCHER_EDIT: '凭证新增/修改',
  VOUCHER_DELETE: '删除凭证',
  SUBJECT: '科目维护',
  VOUCHER_STATUS: '凭证记账状态',
  ORGANIZE: '整理凭证',
  CARRY_FORWARD: '结转损益',
  PERIOD_STATUS: '期间结账',
}

/**
 * 动作 → 页面上的说法。
 *
 * **一族里有两个方向相反的动作**（结账/反结账、记账/反记账）—— 只说族，
 * 一条反结账的提案会被写成「期间结账」，说的不是那件事。
 */
export const ACTION_LABELS = {
  delete_voucher: '删除凭证',
  create_subject: '新建科目',
  rename_subject: '科目改名',
  recode_subject: '科目改编码',
  delete_subject: '删除科目',
  post_vouchers: '凭证记账',
  unpost_vouchers: '凭证反记账',
  organize_vouchers: '整理凭证号',
  carry_forward_profit: '结转损益',
  close_period: '结账',
  unclose_period: '反结账',
}

/**
 * 页面上认识的全部动作。
 *
 * **不认识的一律禁确认**：宁可让人问一句「这是什么」，也不要替他猜一个
 * 意思 —— 猜错的那一下是要写进账里的。
 */
export const KNOWN_ACTIONS = new Set([
  // 首期
  'create_voucher', 'update_voucher',
  // 第二阶段
  'delete_voucher', 'create_subject', 'rename_subject', 'recode_subject',
  'delete_subject', 'post_vouchers', 'unpost_vouchers', 'organize_vouchers',
  'carry_forward_profit', 'close_period', 'unclose_period',
])

const CATEGORY_LABELS = {
  ASSET: '资产', LIABILITY: '负债', EQUITY: '权益', COST: '成本', PROFIT: '损益',
}
const DIRECTION_LABELS = { DEBIT: '借方', CREDIT: '贷方' }
const STATUS_LABELS = { POSTED: '已记账', UNPOSTED: '未记账' }

/**
 * 这份提案是不是第二阶段（账务变更）提案。
 *
 * 服务端的 `action_family`：首期固定是 `VOUCHER_EDIT`，第二阶段是动作族名。
 * **更老的回执连这个字段都没有** —— 那按首期走（首期规则更严，不会漏闸）。
 */
export function isAccountingProposal(proposal) {
  const family = String(proposal?.action_family || '')
  if (!family) return false
  return family !== 'VOUCHER_EDIT'
}

/**
 * 这次确认要不要复核当前密码。
 *
 * **服务端没带这个字段就按「要密码」处理**（fail-closed）：旧回执与旧提案
 * 都不能因为新界面上线就悄悄免掉密码。
 */
export function proposalRequiresPassword(proposal) {
  return proposal?.requires_password !== false
}

/** 提案里本页不认识的动作（去重后的动作名）。空数组 = 全都认识。 */
export function unknownActions(proposal) {
  const ops = Array.isArray(proposal?.operations) ? proposal.operations : []
  return [...new Set(
    ops.map((op) => String(op?.action || '')).filter((action) => action && !KNOWN_ACTIONS.has(action)),
  )]
}

// --------------------------------------------------------------------- 小工具

function cnDate(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text || ''))
  return m ? `${m[1]}年${Number(m[2])}月${Number(m[3])}日` : String(text || '')
}

/** `2026-11` → `2026年11月`；服务端给的「2026年11月」原样透出。 */
function cnPeriod(text) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(text || ''))
  return m ? `${m[1]}年${Number(m[2])}月` : String(text || '')
}

function statusText(status) {
  return STATUS_LABELS[String(status || '').toUpperCase()] || ''
}

function amountText(value) {
  return moneyText(moneyCents(value))
}

/** 一栏（左右对照的其中一侧）。 */
function cell(value) {
  const out = {
    label: '', text: '', sub: '', items: null, lines: null, empty: '',
    ...(value || {}),
  }
  // 有清单时不再画「没有……」：各动作把 empty 当兜底文案传，两个都画出来
  // 会变成「这 1 张发票会解除关联」下面紧跟「没有占用任何发票」。
  if (out.items?.length || out.lines?.length) out.empty = ''
  return out
}

/** 一行：左边是「现在」，右边是「确认后」。 */
function row(left, right, changed = false) {
  return { left: cell(left), right: cell(right), changed: Boolean(changed) }
}

/** 清单一长就翻不到头：最多列 6 条，其余折成一句「还有 N 个」。 */
const LIST_CAP = 6
function capItems(items, unit) {
  if (items.length <= LIST_CAP) return items
  return [...items.slice(0, LIST_CAP), { main: `还有 ${items.length - LIST_CAP} ${unit}` }]
}

/** 逐张对照的行同样封顶：多出来的折成一行「还有 N 张」。 */
function capRows(rows, unit = '张凭证') {
  if (rows.length <= LIST_CAP) return rows
  const rest = rows.length - LIST_CAP
  return [...rows.slice(0, LIST_CAP), row(
    { label: `还有 ${rest} ${unit}`, text: '按同一规则一起处理' },
    { label: `还有 ${rest} ${unit}`, text: '按同一规则一起处理' },
  )]
}

function linesOf(snapshot) {
  const entries = Array.isArray(snapshot?.entries) ? snapshot.entries : []
  return entries.map((entry) => ({
    subject: entry.subject_name || entry.subject_code || '未指定科目',
    dir: String(entry.direction || '').toUpperCase() === 'CREDIT' ? '贷' : '借',
    amount: amountText(entry.amount),
    red: moneyCents(entry.amount) < 0n,
    summary: entry.summary || '',
  }))
}

function totalOf(snapshot) {
  return voucherTotals(snapshot).debit
}

/** 科目快照里「给人看」的那几项（编码是本动作的业务内容，必须显示）。 */
function subjectFacts(snapshot) {
  return {
    code: snapshot?.code || '',
    name: snapshot?.name || '',
    year: snapshot?.year ?? '',
    category: CATEGORY_LABELS[String(snapshot?.category || '').toUpperCase()] || '',
    direction: DIRECTION_LABELS[String(snapshot?.direction || '').toUpperCase()] || '',
    parent: snapshot?.parent_id ? '挂在上级科目下' : '一级科目',
    carry: snapshot?.carry_forward ? '是结转科目' : '',
  }
}

// --------------------------------------------------------------------- 各动作

function deleteVoucherView(op, done = false) {
  const before = op?.before || {}
  const vouchers = Array.isArray(before.vouchers) ? before.vouchers : []
  const rows = []

  vouchers.forEach((voucher) => {
    const snapshot = voucher?.snapshot || {}
    rows.push(row(
      {
        label: `${voucher.voucher_no || ''} · ${cnDate(voucher.voucher_date)}`,
        total: `合计 ${totalOf(snapshot)} 元`,
        lines: linesOf(snapshot),
      },
      {
        label: `${voucher.voucher_no || ''} · ${cnDate(voucher.voucher_date)}`,
        text: done ? '这张凭证已被删除' : '确认后这张凭证将被删除',
      },
      true,
    ))
  })

  // 发票占用 / 银行流水占用 / 凭证号影响**不在审核页显示**（用户 2026-11-14
  // 定的）。冻结载荷里仍带这些字段 —— 执行前后的回读核对照样要核对占用释放
  // 与断号，只是不再摊给人看。
  return {
    action: op?.action,
    title: vouchers.length > 1 ? `删除 ${vouchers.length} 张凭证` : '删除一张凭证',
    subtitle: '',
    rows,
    notes: [],
  }
}

function createSubjectView(op, done = false) {
  const facts = subjectFacts(op?.after || {})
  return {
    action: op?.action,
    title: '新建一个科目',
    subtitle: `${facts.year} 年度 · ${facts.code} ${facts.name}`,
    rows: [
      row(
        { label: '这个科目', empty: '现在还不存在' },
        {
          label: done ? '新增了这个科目' : '确认后新增这个科目',
          text: `${facts.code} ${facts.name}`,
          sub: [
            `所属年度 ${facts.year} 年`,
            facts.category,
            `余额方向${facts.direction}`,
            facts.parent,
            facts.carry,
          ].filter(Boolean).join(' · '),
        },
        true,
      ),
    ],
    notes: [],
  }
}

function renameSubjectView(op) {
  const before = subjectFacts(op?.before || {})
  const after = subjectFacts(op?.after || {})
  return {
    action: op?.action,
    title: '给一个科目改名',
    subtitle: `${before.code} · ${before.year} 年度`,
    rows: [
      row(
        { label: '科目名称', text: before.name },
        { label: '科目名称', text: after.name },
        before.name !== after.name,
      ),
      row(
        { label: '科目编码', text: before.code },
        { label: '科目编码', text: after.code },
        before.code !== after.code,
      ),
      row(
        { label: '所属年度', text: `${before.year} 年` },
        { label: '所属年度', text: `${after.year} 年` },
        false,
      ),
      row(
        {
          label: '这个科目现在是这样',
          text: [before.category, `余额方向${before.direction}`, before.parent]
            .filter(Boolean).join(' · '),
        },
        { label: '类别与层级', text: '这次不改' },
        false,
      ),
    ],
    notes: [],
  }
}

function recodeSubjectView(op) {
  const before = subjectFacts(op?.before || {})
  const after = subjectFacts(op?.after || {})
  return {
    action: op?.action,
    title: '改一个科目的编码',
    subtitle: `${before.name} · ${before.year} 年度`,
    rows: [
      row(
        { label: '科目编码', text: before.code },
        { label: '科目编码', text: after.code },
        before.code !== after.code,
      ),
      row(
        { label: '科目名称', text: before.name },
        { label: '科目名称', text: after.name },
        false,
      ),
      row(
        { label: '所属年度', text: `${before.year} 年` },
        { label: '所属年度', text: `${after.year} 年` },
        false,
      ),
      row(
        {
          label: '这个科目现在是这样',
          text: [before.category, `余额方向${before.direction}`, before.parent]
            .filter(Boolean).join(' · '),
        },
        { label: '类别与层级', text: '这次不改' },
        false,
      ),
    ],
    notes: [],
  }
}

function deleteSubjectView(op, done = false) {
  const before = subjectFacts(op?.before || {})
  return {
    action: op?.action,
    title: '删除一个科目',
    subtitle: `${before.code} ${before.name} · ${before.year} 年度`,
    rows: [
      row(
        {
          label: '科目',
          text: `${before.code} ${before.name}`,
          sub: [before.category, `余额方向${before.direction}`, before.parent]
            .filter(Boolean).join(' · '),
        },
        { label: '科目', text: done ? '已从本年度科目表里删掉' : '确认后从本年度科目表里删掉' },
        true,
      ),
      row(
        { label: '所属年度', text: `${before.year} 年` },
        { label: '所属年度', text: `${before.year} 年` },
        false,
      ),
    ],
    notes: ['删除只影响这一个科目 —— 不会连带删掉别的凭证或期初。'],
  }
}

function statusView(op, done = false) {
  const before = op?.before || {}
  const after = op?.after || {}
  const target = String(after.target_status || '').toUpperCase()
  const targetLabel = statusText(target) || target
  const vouchers = Array.isArray(before.vouchers) ? before.vouchers : []
  const changed = Array.isArray(after.changed_ids) ? after.changed_ids.length : 0
  const rows = capRows(vouchers.map((voucher) => row(
    {
      label: `${voucher.voucher_no || ''} · ${cnDate(voucher.voucher_date)}`,
      total: `合计 ${amountText(voucher.total_debit)} 元`,
      sub: `现在：${statusText(voucher.status) || voucher.status}`,
    },
    {
      label: `${voucher.voucher_no || ''} · ${cnDate(voucher.voucher_date)}`,
      text: `${done ? '现在' : '确认后'}：${targetLabel}`,
    },
    Boolean(voucher.will_change),
  )), '张凭证')
  rows.push(row(
    {
      label: '影响范围',
      text: `${vouchers.length} 张凭证在清单里`,
    },
    {
      label: '影响范围',
      text: changed
        ? `其中 ${changed} 张的状态${done ? '已' : '会'}变成${targetLabel}`
        : '没有需要变更的凭证',
    },
    Boolean(changed),
  ))
  return {
    action: op?.action,
    title: target === 'POSTED' ? '给凭证记账' : '给凭证反记账',
    subtitle: '',
    rows,
    notes: [],
  }
}

function organizeView(op, done = false) {
  const before = op?.before || {}
  const after = op?.after || {}
  const beforeChanges = Array.isArray(before.changes) ? before.changes : []
  const afterChanges = Array.isArray(after.changes) ? after.changes : []
  const byId = new Map(afterChanges.map((item) => [String(item.voucher_id), item]))
  // 整理提案（尤其超 2 个月需密码确认的）不硬截断为 6 行，确保审核人能看清全部改号对照。
  const rows = beforeChanges.map((item) => {
    const mapped = byId.get(String(item.voucher_id)) || {}
    const changed = Boolean(mapped.changed ?? item.changed)
    return row(
      { label: cnDate(item.voucher_date), text: item.old_no },
      { label: cnDate(item.voucher_date), text: mapped.new_no || item.new_no },
      changed,
    )
  })
  const changedCount = Number(after.changed_count || 0)
  rows.push(row(
    { label: '改号张数', text: `本期共 ${beforeChanges.length} 张凭证` },
    {
      label: '改号张数',
      text: changedCount
        ? `有 ${changedCount} 张的号码${done ? '已' : '会'}变`
        : '号码都不变',
    },
    Boolean(changedCount),
  ))
  const gaps = Array.isArray(before.gaps) ? before.gaps : []
  return {
    action: op?.action,
    title: '整理这个期间的凭证号',
    subtitle: cnPeriod(after.period || before.period),
    rows,
    notes: gaps.length ? [`这个期间本来就有断号：${gaps.join('、')}`] : [],
  }
}

function carryForwardView(op, done = false) {
  const before = op?.before || {}
  const after = op?.after || {}
  const existing = Array.isArray(before.existing_vouchers) ? before.existing_vouchers : []
  const drafts = Array.isArray(after.vouchers) ? after.vouchers : []
  const income = Array.isArray(after.income) ? after.income : []
  const expense = Array.isArray(after.expense) ? after.expense : []
  // 结转会生成**两张**凭证：一张收入类、一张成本费用类。只画第一张，
  // 用户确认的就是半份东西。
  const lines = drafts.flatMap((draft) => (
    Array.isArray(draft.entries) ? draft.entries : []
  ).map((entry) => ({
    subject: entry.subject_name || entry.subject_code || '未指定科目',
    dir: String(entry.direction || '').toUpperCase() === 'CREDIT' ? '贷' : '借',
    amount: amountText(entry.amount),
    red: moneyCents(entry.amount) < 0n,
    summary: entry.summary || '',
  })))
  const rows = [
    row(
      {
        label: '现在的结转凭证',
        items: capItems(existing.map((item) => ({
          main: item.voucher_no || '（没有凭证号）',
          sub: `合计 ${totalOf(item.snapshot)} 元`,
        })), '张凭证'),
        empty: '本期还没有结转凭证',
      },
      {
        label: done ? '生成的结转凭证' : '确认后生成的结转凭证',
        items: capItems(drafts.map((draft) => ({
          main: `${cnDate(draft.voucher_date)} · ${draft.remark || '结转凭证'}`,
          sub: `合计 ${totalOf(draft)} 元`,
        })), '张凭证'),
        empty: done ? '没有结转损益' : '没有要结转的损益',
      },
      // 原来没有结转凭证时，这一行同样是「确认后会出现」—— 别只看左边有没有。
      Boolean(existing.length || drafts.length),
    ),
    row(
      {
        label: '要结转的收入与费用',
        items: capItems([
          ...income.map((item) => ({ main: item[1] || item[0], sub: `${amountText(item[2])} 元` })),
          ...expense.map((item) => ({ main: item[1] || item[0], sub: `${amountText(item[2])} 元` })),
        ], '个科目'),
        empty: '本期没有要结转的损益',
      },
      {
        label: '新凭证的分录',
        lines: lines.slice(0, LIST_CAP),
        empty: '没有新的分录',
      },
      Boolean(lines.length),
    ),
  ]
  const notes = []
  if (lines.length > LIST_CAP) notes.push(`还有 ${lines.length - LIST_CAP} 条分录未列出。`)
  if (after.profit_subject?.name) notes.push(`结到「${after.profit_subject.name}」。`)
  return {
    action: op?.action,
    title: '结转这个期间的损益',
    subtitle: cnPeriod(after.period || before.period),
    rows,
    notes,
  }
}

function closePeriodView(op, done = false) {
  const before = op?.before || {}
  const after = op?.after || {}
  const chain = Array.isArray(before.period_chain) ? before.period_chain : []
  const autoPosts = chain.flatMap((item) => (
    Array.isArray(item.will_auto_post) ? item.will_auto_post : []
  ))
  const rows = capRows(chain.map((item) => row(
    {
      label: cnPeriod(item.period),
      text: item.locked ? '已结账' : '未结账',
      sub: `本期 ${Number(item.voucher_total || 0)} 张凭证`,
    },
    {
      label: cnPeriod(item.period),
      text: item.will_lock
        ? `${done ? '一起' : '确认后一起'}结账（锁定）`
        : '保持原样',
    },
    Boolean(item.will_lock),
  )), '个期间')
  rows.push(row(
    {
      label: '自动记账',
      items: autoPosts.map((item) => ({ main: item.voucher_no || '' })),
      empty: after.auto_post ? '没有需要自动记账的凭证' : '这次结账不自动记账',
    },
    {
      label: '自动记账',
      text: after.auto_post
        ? `${Number(after.auto_posted_count || 0)} 张凭证${done ? '已' : '会'}在结账时一起记账`
        : '不会动任何凭证的记账状态',
    },
    Boolean(after.auto_post && autoPosts.length),
  ))
  return {
    action: op?.action,
    title: '结账',
    subtitle: cnPeriod(after.period || before.period),
    rows,
    notes: [],
  }
}

function unclosePeriodView(op, done = false) {
  const before = op?.before || {}
  const after = op?.after || {}
  const chain = Array.isArray(before.period_chain) ? before.period_chain : []
  const unposts = chain.flatMap((item) => (
    Array.isArray(item.will_unpost) ? item.will_unpost : []
  ))
  const rows = capRows(chain.map((item) => row(
    {
      label: cnPeriod(item.period),
      text: '已结账（锁定）',
      sub: `本期 ${Number(item.voucher_total || 0)} 张凭证`,
    },
    {
      label: cnPeriod(item.period),
      text: done ? '已解锁，可以再改账' : '确认后解锁，可以再改账',
    },
    true,
  )), '个期间')
  rows.push(row(
    {
      label: '退回未记账',
      items: unposts.map((item) => ({ main: item.voucher_no || '' })),
      empty: '没有需要退回的凭证',
    },
    {
      label: '退回未记账',
      text: `${Number(after.will_unpost_vouchers || 0)} 张凭证${done ? '已' : '会'}退回未记账`,
    },
    Boolean(unposts.length),
  ))
  return {
    action: op?.action,
    title: '反结账',
    subtitle: cnPeriod(after.period || before.period),
    rows,
    notes: [],
  }
}

/** 动作 → 视图。认不出来的动作返回空视图（确认会被禁掉）。 */
const VIEWS = {
  delete_voucher: deleteVoucherView,
  create_subject: createSubjectView,
  rename_subject: renameSubjectView,
  recode_subject: recodeSubjectView,
  delete_subject: deleteSubjectView,
  post_vouchers: statusView,
  unpost_vouchers: statusView,
  organize_vouchers: organizeView,
  carry_forward_profit: carryForwardView,
  close_period: closePeriodView,
  unclose_period: unclosePeriodView,
}

/**
 * 一个动作在页面上的样子。
 *
 * @param {object} op 服务端冻结的那条操作（`{action, before, after, impact}`）
 * @returns {{action:string,title:string,subtitle:string,rows:object[],notes:string[]}}
 */
export function plainAction(op, done = false) {
  const action = String(op?.action || '')
  const build = VIEWS[action]
  if (!build) {
    return {
      action,
      title: '这一条改动本页不认识',
      subtitle: '',
      rows: [],
      notes: ['不认识的动作一律不确认 —— 请让 AI 重新提交。'],
    }
  }
  return build(op, done)
}

/** 一份提案里所有动作的视图。 */
export function plainActions(proposal) {
  const ops = Array.isArray(proposal?.operations) ? proposal.operations : []
  // **已经执行过**：右栏别再写「确认后…」。同一张表两种状态，别说反了。
  const done = String(proposal?.status || '').toUpperCase() === 'APPLIED'
  return ops.map((op) => plainAction(op, done))
}

/**
 * 执行回执 → 一句话（「删了 2 张凭证」）。
 *
 * 第二阶段的回执**不是凭证快照**，是「做了什么」的结构：按动作说，不塞
 * 编号、id 这类技术字段。
 */
export function plainResult(result) {
  const action = String(result?.action || '')
  const count = (list) => (Array.isArray(list) ? list.length : 0)
  switch (action) {
    case 'delete_voucher':
      return `删除了 ${count(result?.deleted_voucher_ids)} 张凭证`
    case 'create_subject':
      return `新建了科目「${result?.subject?.name || ''}」`
    case 'rename_subject':
      return `科目「${result?.subject?.name || ''}」已改名`
    case 'recode_subject':
      return `科目「${result?.subject?.name || ''}」的编码已改`
    case 'delete_subject':
      return '删除了 1 个科目'
    case 'post_vouchers':
      return `${count(result?.changed_ids)} 张凭证已记账`
    case 'unpost_vouchers':
      return `${count(result?.changed_ids)} 张凭证退回未记账`
    case 'organize_vouchers':
      return `整理了 ${Number(result?.changed_count || 0)} 张凭证的号码`
    case 'carry_forward_profit':
      return `生成了 ${count(result?.vouchers)} 张结转凭证`
    case 'close_period':
      return `结账了 ${count(result?.locked_periods)} 个期间，自动记账 ${Number(result?.auto_posted || 0)} 张`
    case 'unclose_period':
      return `解锁了 ${count(result?.unlocked_periods)} 个期间，${Number(result?.unposted_vouchers || 0)} 张凭证退回未记账`
    default:
      return '已执行'
  }
}

/** 一份提案的执行回执（一行一条）。 */
export function plainResults(proposal) {
  const result = Array.isArray(proposal?.result) ? proposal.result : []
  return result.map((item) => ({ text: plainResult(item) }))
}

const periodOf = (op) => cnPeriod(op?.after?.period || op?.before?.period || '')

// --------------------------------------------------------------------- 摘要文案

/**
 * 动作 → 「这次要做什么」的一句话（标题、按钮、影响）。
 *
 * `done` 是**已经做完**时用的那一句（标题）：待审时说「要…」，执行后说
 * 「已经…」。不区分的话，一张直接执行完的提案页上会写着「这次 AI 要结转
 * 2026年11月的损益」—— 明明已经转完了。
 */
const SUMMARIES = {
  delete_voucher: (n) => ({
    title: `这次 AI 要删除 ${n} 张凭证`,
    done: `已经删除了 ${n} 张凭证`,
    confirm: `确认删除这 ${n} 张凭证`,
    effect: `这 ${n} 张凭证会被删除，它们占用的发票与流水会解除关联`,
  }),
  create_subject: (n) => ({
    title: `这次 AI 要新建 ${n} 个科目`,
    done: `已经新建了 ${n} 个科目`,
    confirm: `确认新建这 ${n} 个科目`,
    effect: `这 ${n} 个科目会加入本年度的科目表`,
  }),
  rename_subject: (n) => ({
    title: `这次 AI 要给 ${n} 个科目改名`,
    done: `已经给 ${n} 个科目改名`,
    confirm: `确认这 ${n} 处改名`,
    effect: `${n} 个科目的名称会改掉，金额与凭证不变`,
  }),
  recode_subject: (n) => ({
    title: `这次 AI 要改 ${n} 个科目的编码`,
    done: `已经改了 ${n} 个科目的编码`,
    confirm: `确认这 ${n} 处编码改动`,
    effect: `${n} 个科目的编码会改掉`,
  }),
  delete_subject: (n) => ({
    title: `这次 AI 要删除 ${n} 个科目`,
    done: `已经删除了 ${n} 个科目`,
    confirm: `确认删除这 ${n} 个科目`,
    effect: `${n} 个科目会从本年度科目表里删掉`,
  }),
  post_vouchers: (n) => ({
    title: `这次 AI 要给 ${n} 张凭证记账`,
    done: `已经给 ${n} 张凭证记了账`,
    confirm: `确认给这 ${n} 张凭证记账`,
    effect: `这 ${n} 张凭证会变成已记账`,
  }),
  unpost_vouchers: (n) => ({
    title: `这次 AI 要给 ${n} 张凭证反记账`,
    done: `已经给 ${n} 张凭证反了记账`,
    confirm: `确认给这 ${n} 张凭证反记账`,
    effect: `这 ${n} 张凭证会退回未记账`,
  }),
  organize_vouchers: (n, op) => (n > 1 ? {
    title: `这次 AI 要整理 ${n} 个期间的凭证号`,
    done: `已经整理了 ${n} 个期间的凭证号`,
    confirm: `确认整理这 ${n} 个期间的凭证号`,
    effect: `这 ${n} 个期间的凭证号会重新编号`,
  } : {
    title: `这次 AI 要整理 ${periodOf(op)} 的凭证号`,
    done: `已经整理了 ${periodOf(op)} 的凭证号`,
    confirm: `确认整理 ${periodOf(op)} 的凭证号`,
    effect: `${periodOf(op)} 的凭证号会重新编号`,
  }),
  carry_forward_profit: (n, op) => ({
    title: `这次 AI 要结转 ${periodOf(op)} 的损益`,
    done: `已经结转了 ${periodOf(op)} 的损益`,
    confirm: `确认结转 ${periodOf(op)} 的损益`,
    effect: `${periodOf(op)} 会生成结转凭证`,
  }),
  close_period: (n, op) => ({
    title: `这次 AI 要结账 ${periodOf(op)}`,
    done: `已经结账了 ${periodOf(op)}`,
    confirm: `确认结账 ${periodOf(op)}`,
    effect: `${periodOf(op)} 及其连带期间会被锁定`,
  }),
  unclose_period: (n, op) => ({
    title: `这次 AI 要反结账 ${periodOf(op)}`,
    done: `已经反结账了 ${periodOf(op)}`,
    confirm: `确认反结账 ${periodOf(op)}`,
    effect: `${periodOf(op)} 及其之后的已结账期间会被解锁`,
  }),
}

/** 统计某类动作实际影响的业务对象数量（如删凭证按凭证张数，而不是按 operation 条数）。 */
function actionObjectCount(action, list) {
  if (action === 'delete_voucher') {
    return list.reduce((sum, op) => sum + (
      (Array.isArray(op?.after?.deleted_voucher_ids) && op.after.deleted_voucher_ids.length)
      || (Array.isArray(op?.before?.vouchers) && op.before.vouchers.length)
      || 1
    ), 0)
  }
  if (action === 'post_vouchers' || action === 'unpost_vouchers') {
    return list.reduce((sum, op) => sum + (
      (Array.isArray(op?.after?.changed_ids) && op.after.changed_ids.length)
      || (Array.isArray(op?.before?.vouchers) && op.before.vouchers.length)
      || 1
    ), 0)
  }
  return list.length
}

const SHORT_PHRASE = {
  create_subject: (n) => `新建 ${n} 个科目`,
  rename_subject: (n) => `改名 ${n} 个科目`,
  recode_subject: (n) => `改编码 ${n} 个科目`,
  delete_subject: (n) => `删除 ${n} 个科目`,
  post_vouchers: (n) => `记账 ${n} 张凭证`,
  unpost_vouchers: (n) => `反记账 ${n} 张凭证`,
}

/**
 * 一份提案的摘要（页面标题、按钮文字、确认框里的那两行）。
 *
 * 首期提案不在这里算 —— 它有自己的一套（按凭证张数说）。
 */
export function actionSummary(proposal) {
  const ops = Array.isArray(proposal?.operations) ? proposal.operations : []
  const byAction = new Map()
  for (const op of ops) {
    const action = String(op?.action || '')
    if (!byAction.has(action)) byAction.set(action, [])
    byAction.get(action).push(op)
  }
  const applied = String(proposal?.status || '').toUpperCase() === 'APPLIED'
  if (byAction.size > 1) {
    const parts = [...byAction.entries()].map(([action, list]) => {
      const n = actionObjectCount(action, list)
      return SHORT_PHRASE[action] ? SHORT_PHRASE[action](n) : `${ACTION_LABELS[action] || action} ${n} 项`
    })
    const joined = parts.join('、')
    return {
      title: applied ? `已经完成：${joined}` : `这次 AI 要${joined}`,
      confirm: `确认执行这 ${ops.length} 项改动`,
      effect: `将按下面列出的内容执行（${joined}）`,
    }
  }
  const first = ops[0] || {}
  const action = String(first.action || '')
  const list = byAction.get(action) || []
  const n = actionObjectCount(action, list)
  const build = SUMMARIES[action]
  if (!build) {
    return {
      title: '这次 AI 提了一条改动',
      confirm: '确认这次改动',
      effect: '按下面列出的内容改动',
    }
  }
  const summary = build(n, first)
  return applied && summary.done ? { ...summary, title: summary.done } : summary
}
