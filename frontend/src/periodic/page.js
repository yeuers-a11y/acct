/**
 * 周期记账 —— 宿主页面。
 *
 * **它从前是插件前端**（``plugins/com.cwq.periodic/frontend/index.js``）：跑在
 * 宿主页面里、靠 ``host`` 拿 Vue 的渲染函数与接口客户端。插件平台撤掉之后，
 * 那层 ``host`` 由宿主自己搭 —— **页面代码一行没改**，只是接口客户端从
 * 「插件命名空间」换成了「宿主自己的 ``/api/periodic``」，账套清单从
 * ``host.services.books()`` 换成宿主自己的 ``GET /api/periodic/books``。
 *
 * 它要的 ``host`` 有八样东西：``h``、``ref``、``computed``、``watch``、
 * ``onMounted``、``onUnmounted``、``api``、``bookId``。
 */
// 前三个是周期规则，后三个是摊销 —— 两组之间拉一道竖线，六个页签才不像是
// 一条平铺的清单。
const TABS = [
  { key: 'rules', label: '周期规则' },
  { key: 'execute', label: '试算与记账' },
  { key: 'runs', label: '执行记录' },
  { key: 'amort', label: '摊销计划', groupStart: true },
  { key: 'amort-execute', label: '摊销记账' },
  { key: 'amort-runs', label: '摊销记录' },
]

// 起始年月默认「上个月」：周期记账记的都是已经发生（或正在过）的月份，
// 从上个月起算，打开表单就能直接记，不用先翻日历找一个值。
const previousMonthLabel = () => {
  const today = new Date()
  const prev = new Date(today.getFullYear(), today.getMonth() - 1, 1)
  return prev.getFullYear() + '-' + String(prev.getMonth() + 1).padStart(2, '0')
}

const blankPlan = () => ({
  id: null,
  name: '',
  total_amount: '',
  period_count: 12,
  start_label: previousMonthLabel(),
  day_of_month: 31,
  debit_code: '',
  credit_code: '',
  summary: '',
  remark: '',
  attachments: 1,
  enabled: true,
  note: '',
})

const blankRule = () => ({
  id: null,
  name: '',
  day_of_month: 31,
  entries: [
    { code: '', direction: 'DEBIT', summary: '', amount: '' },
    { code: '', direction: 'CREDIT', summary: '', amount: '' },
  ],
  remark: '',
  attachments: 1,
  enabled: true,
  start_label: previousMonthLabel(),
  end_label: '',
  note: '',
})

const blankEntry = direction => ({ code: '', direction, summary: '', amount: '' })

// --------------------------------------------------------------------------
// 纯逻辑（导出出来是为了能被用例直接验，不依赖浏览器）
// --------------------------------------------------------------------------

/** 科目筛选：按编码或名称过滤，大小写不敏感。
 *
 *  科目多的账套一次铺开几百行，列表限高滚动即可，不必再截断 ——
 *  截断会让排在后面的科目「搜不到也选不上」。
 */
export function matchSubjectList(subjects, keyword) {
  const needle = String(keyword || '').trim().toLowerCase()
  if (!needle) return subjects
  return subjects.filter(subject =>
    subject.code.toLowerCase().includes(needle)
    || String(subject.name || '').toLowerCase().includes(needle))
}

/** 敲了完整编码、完整「编码 名称」，或「编码 + 空格 + 别的字」时认下的科目。 */
export function exactSubjectCode(subjects, typed) {
  const text = String(typed || '').trim()
  if (!text) return null
  const found = subjects.find(subject =>
    subject.code === text
    || (subject.code + ' ' + subject.name) === text
    || subject.code === text.split(/\s+/)[0])
  return found ? found.code : null
}

/**
 * 回车该选中哪个科目。
 *
 * 1. 敲了完整编码就选它 —— 那是用户明确要的，不该被列表顺序盖过；
 * 2. 否则选高亮的那一条（回车选的是高亮项，不是列表第一行）；
 * 3. 两条都不成立就不选：让用户接着敲，不猜。
 */
export function chooseSubjectCode(subjects, keyword, highlight) {
  const exact = exactSubjectCode(subjects, keyword)
  if (exact) return exact
  const list = matchSubjectList(subjects, keyword)
  if (!list.length) return null
  const index = Math.min(Math.max(Number(highlight) || 0, 0), list.length - 1)
  return list[index].code
}

/** 把变量插进摘要模板：插在光标处，并返回新的光标位置。 */
export function insertVariableText(template, name, caret) {
  const current = String(template || '')
  const pos = Math.min(Math.max(Number(caret) || 0, 0), current.length)
  const token = '{' + name + '}'
  return { text: current.slice(0, pos) + token + current.slice(pos), caret: pos + token.length }
}

/**
 * 变量插到哪条分录的哪个位置。
 *
 * 变量清单只有一份，挂在卡片头部；「插到哪条分录」由清单自己头上的下拉框
 * 决定，光标位置按分录各记一份。这个函数把两件事算清楚，页面只管照做。
 */
export function variableInsertPlan(entries, targetIndex, name, carets = {}) {
  const list = Array.isArray(entries) ? entries : []
  if (!list.length) return null
  const raw = Number(targetIndex)
  // 目标越界（删掉了那条分录之类）就落到第 1 条，不越界、不报错。
  const index = Number.isInteger(raw) && raw >= 0 && raw < list.length ? raw : 0
  const template = String(list[index]?.summary || '')
  const remembered = carets ? carets['entry:' + index] : undefined
  // 没记过光标就插到末尾：插到开头会让人以为是插错了位置。
  const caret = typeof remembered === 'number' ? remembered : template.length
  const inserted = insertVariableText(template, name, caret)
  return { index, key: 'entry:' + index, text: inserted.text, caret: inserted.caret }
}

/**
 * 摊销计划的表单初值。
 *
 * 服务端没给的字段补齐：输入框里渲染出 undefined，用户看不出是漏了还是坏了。
 */
export function planDraftFrom(plan) {
  const row = plan || {}
  const periods = Number(row.period_count)
  const day = Number(row.day_of_month)
  return {
    id: row.id ?? null,
    name: row.name ?? '',
    total_amount: row.total_amount ?? '',
    period_count: Number.isInteger(periods) && periods > 0 ? periods : 12,
    start_label: row.start_label ?? previousMonthLabel(),
    day_of_month: Number.isInteger(day) && day >= 1 ? day : 31,
    debit_code: row.debit_code ?? '',
    credit_code: row.credit_code ?? '',
    summary: row.summary ?? '',
    remark: row.remark ?? '',
    attachments: Number.isInteger(row.attachments) ? row.attachments : 1,
    enabled: row.enabled !== false,
    note: row.note ?? '',
  }
}

/** 月份的文字写法，与后端的「2026年11月」一致 —— 两边对不上就串不到一起。 */
export function amortPeriodLabel(year, month) {
  return Number(year) + '年' + Number(month) + '月'
}

/**
 * 某条计划在目标月份摊多少。
 *
 * **金额由后端算**：摊销每期的金额是（总额、期数、期号）的函数，尾差还落在
 * 最后一期。页面再算一遍必然算不一致 —— 不一致的时候，用户看到的是哪个？
 */
export function amortPeriodAmount(plan, year, month) {
  const missing = Array.isArray(plan?.missing) ? plan.missing : []
  const hit = missing.find(item =>
    Number(item.year) === Number(year) && Number(item.month) === Number(month))
  return hit || null
}

/**
 * 一条计划在目标月份是什么状态。
 *
 * 「已摊」看台账（摊销记录），「不在本期」看待摊清单 —— 两个都是后端算出来
 * 的，页面只做对照。
 */
export function amortMonthState(plan, runs, year, month) {
  const row = plan || {}
  if (row.enabled === false) return '停用'
  const label = amortPeriodLabel(year, month)
  const done = (Array.isArray(runs) ? runs : []).some(item =>
    Number(item.plan_id) === Number(row.id) && item.period_label === label)
  if (done) return '本期已摊'
  const hit = amortPeriodAmount(row, year, month)
  if (!hit) return '不在本期'
  return hit.locked ? '该月已结账' : '待摊销'
}

/** 一条计划的待摊情况，一句话说完：下一期是哪期、还差几期。 */
export function amortPendingText(plan) {
  const row = plan || {}
  const missing = Array.isArray(row.missing) ? row.missing : []
  const next = row.next || missing[0] || null
  if (!next) return '没有待摊的期数'
  const left = Number(row.missing_count) || missing.length
  const tail = left > 1 ? '，还差 ' + left + ' 期' : ''
  const locked = next.locked ? '，该月已结账' : ''
  return '下一期 ' + next.label + '（' + next.amount + ' 元）' + tail + locked
}

/** 摊销状态 → 徽标。状态是后端算好的，页面只挑颜色。 */
export function amortStatusTag(status) {
  if (status === '已摊完') return 'pd-tag pd-tag-success'
  if (status === '进行中') return 'pd-tag pd-tag-warning'
  return 'pd-tag pd-tag-info'
}

export default function createPeriodic(host) {
  const h = host.h
  const text = value => (value === null || value === undefined ? '' : String(value))

  return {
    name: 'PeriodicVoucher',
    setup() {
      const tab = host.ref('rules')
      const books = host.ref([])
      // 账套就是**顶栏正在看的那一本**，这一页不再自己摆一个下拉 ——
      // 两个下拉意味着「现在在哪本账」有两种答案，而顶栏那个切换按钮
      // 本来就把整页的数据都换掉了。books 仍然要读：写权限（can_write）
      // 与只读标记都在这份清单里。
      const bookId = host.computed(() => Number(host.bookId()) || 0)
      // 执行记录只列**顶栏正在看的这一年**：记录按年攒，翻到别的年度时
      // 上面那一堆往年的月份不该还挂着。
      const currentYear = host.computed(() => Number(host.year?.() ?? 0) || 0)
      const rules = host.ref([])
      const runs = host.ref([])
      const subjects = host.ref([])
      const draft = host.ref(blankRule())
      const editingId = host.ref(null)
      const year = host.ref(new Date().getFullYear())
      const month = host.ref(new Date().getMonth() + 1)
      const preview = host.ref(null)
      const result = host.ref(null)
      const picked = host.ref({})
      // 摊销：计划、台账、试算结果各一份，与周期规则那边平行。
      const plans = host.ref([])
      const amortRuns = host.ref([])
      const planDraft = host.ref(blankPlan())
      const editingPlanId = host.ref(null)
      const amortPreview = host.ref(null)
      const amortResult = host.ref(null)
      const amortPicked = host.ref({})
      // 删除和撤销都用页面内二次确认，不用全局 confirm：插件运行在宿主页面里，
      // 全局 confirm 不保证存在，且会被宿主的安全策略拦下。宁可让用户多点一次。
      const confirmText = host.ref('')
      const askConfirm = (key, text) => { confirmText.value = { key, text } }
      const busy = host.ref(false)
      const message = host.ref('')
      let alive = true
      // 同一条提示位既要报成功也要报错：报错时换成红色，不然「保存失败」和
      // 「已保存」长得一模一样。
      const messageBad = host.ref(false)

      const current = () => books.value.find(book => book.id === bookId.value) || null
      const writable = () => Boolean(current()?.can_write)
      const ruleName = id => rules.value.find(rule => rule.id === id)?.name || ('规则 ' + id)
      const planName = id => plans.value.find(plan => plan.id === id)?.name || ('计划 ' + id)

      const errorText = error => {
        const detail = error?.response?.data?.detail
        if (typeof detail === 'string') return detail
        if (Array.isArray(detail) && detail[0]?.msg) return detail.map(item => item.msg).join('；')
        if (detail?.message) return detail.message
        if (detail?.problems?.length) return detail.message + '：' + detail.problems.slice(0, 3).join('；')
        return detail?.message || '操作失败，请检查插件授权与账套写权限'
      }
      async function act(work) {
        if (busy.value) return
        busy.value = true
        message.value = ''
        messageBad.value = false
        try {
          await work()
        } catch (error) {
          message.value = errorText(error)
          messageBad.value = true
        } finally {
          busy.value = false
        }
      }

      async function loadSubjects() {
        if (!bookId.value || subjects.value.length) return
        const list = (await host.api.get('/chart', { book_id: bookId.value }))
          .filter(subject => subject.active && subject.is_leaf)
        subjects.value = list
      }
      async function loadBook() {
        if (!bookId.value) return
        const data = await host.api.get('/rules', { book_id: bookId.value })
        rules.value = data.rules || []
        runs.value = data.runs || []
        preview.value = null
        result.value = null
        await loadSubjects()
        await loadPlans()
      }
      async function loadPlans() {
        if (!bookId.value) return
        const data = await host.api.get('/plans', { book_id: bookId.value })
        plans.value = data.plans || []
        amortRuns.value = data.runs || []
      }
      async function loadBooks() {
        books.value = await host.api.get('/books')
      }
      // 顶栏换了账套：这一页上所有属于「那本账」的东西都得换掉 ——
      // 规则、计划、台账、科目、编辑到一半的表单。留着旧账的草稿比空白更危险：
      // 看着像新账的规则，一保存就记到新账上去了。
      async function resetForBook() {
        subjects.value = []
        draft.value = blankRule()
        editingId.value = null
        planDraft.value = blankPlan()
        editingPlanId.value = null
        preview.value = null
        result.value = null
        amortPreview.value = null
        amortResult.value = null
        picked.value = {}
        amortPicked.value = {}
        rules.value = []
        runs.value = []
        plans.value = []
        amortRuns.value = []
        resetVariablePreviewState(0, false, true)
      }
      async function switchBook() {
        await resetForBook()
        await loadBooks()
        await loadBook()
      }

      function editRule(rule) {
        editingId.value = rule.id
        draft.value = JSON.parse(JSON.stringify({
          id: rule.id,
          name: rule.name,
          day_of_month: rule.day_of_month,
          // 每条分录补齐四个字段再进表单：老规则的分录里没有 amount，
          // 直接摊到输入框上会渲染成 undefined，保存时又被后端判为金额缺失。
          entries: (rule.entries?.length ? rule.entries : blankRule().entries)
            .map(entry => ({
              code: entry.code ?? '',
              direction: entry.direction || 'DEBIT',
              summary: entry.summary ?? '',
              amount: entry.amount ?? '',
            })),
          remark: rule.remark,
          attachments: rule.attachments,
          enabled: rule.enabled,
          start_label: rule.start_label,
          end_label: rule.end_label,
          note: rule.note,
        }))
        tab.value = 'rules'
        resetVariablePreviewState(0, true, true)
      }
      function resetDraft() {
        editingId.value = null
        draft.value = blankRule()
        resetVariablePreviewState(0, true, true)
      }
      function addEntry(direction) {
        draft.value = { ...draft.value, entries: [...draft.value.entries, blankEntry(direction)] }
      }
      function patchEntry(index, patch) {
        const entries = draft.value.entries.map((entry, i) => (i === index ? { ...entry, ...patch } : entry))
        draft.value = { ...draft.value, entries }
      }
      function dropEntry(index) {
        const previousTarget = varTargetIndex.value
        const nextTarget = previousTarget > index ? previousTarget - 1 : previousTarget
        const nextCarets = {}
        Object.entries(varCarets.value || {}).forEach(([key, caret]) => {
          const match = /^entry:(\d+)$/.exec(key)
          if (!match) return
          const oldIndex = Number(match[1])
          if (oldIndex === index) return
          const nextIndex = oldIndex > index ? oldIndex - 1 : oldIndex
          nextCarets['entry:' + nextIndex] = caret
        })
        varCarets.value = nextCarets
        const entries = draft.value.entries.filter((_entry, i) => i !== index)
        draft.value = { ...draft.value, entries: entries.length ? entries : blankRule().entries }
        resetVariablePreviewState(nextTarget, true)
      }
      async function saveRule() {
        const saved = await host.api.post('/rules', { ...draft.value, book_id: bookId.value })
        message.value = saved.id ? '规则「' + saved.name + '」已保存' : '规则已保存'
        resetDraft()
        await loadBook()
      }
      async function removeRule(rule) {
        await host.api.post('/rules/' + rule.id + '/delete', { book_id: bookId.value })
        message.value = '规则「' + rule.name + '」已删除'
        if (editingId.value === rule.id) resetDraft()
        await loadBook()
      }

      // ------------------------------------------------------------- 摊销
      function patchPlan(patch) {
        planDraft.value = { ...planDraft.value, ...patch }
      }
      function editPlan(plan) {
        editingPlanId.value = plan.id
        planDraft.value = planDraftFrom(plan)
        tab.value = 'amort'
      }
      function resetPlan() {
        editingPlanId.value = null
        planDraft.value = blankPlan()
      }
      async function savePlan() {
        const saved = await host.api.post('/plans', { ...planDraft.value, book_id: bookId.value })
        message.value = saved.id ? '摊销计划「' + saved.name + '」已保存' : '摊销计划已保存'
        resetPlan()
        await loadPlans()
      }
      async function removePlan(plan) {
        await host.api.post('/plans/' + plan.id + '/delete', { book_id: bookId.value })
        message.value = '摊销计划「' + plan.name + '」已删除'
        if (editingPlanId.value === plan.id) resetPlan()
        await loadPlans()
      }
      async function doAmortPreview() {
        const result0 = await host.api.post('/amort/preview', {
          book_id: bookId.value,
          year: Number(year.value) || undefined,
          month: Number(month.value) || undefined,
          plan_ids: Object.keys(amortPicked.value).filter(key => amortPicked.value[key]).map(Number),
        })
        amortPreview.value = result0
        amortResult.value = null
      }
      async function doAmortRun() {
        const ids = Object.keys(amortPicked.value).filter(key => amortPicked.value[key]).map(Number)
        const done = await host.api.post('/amort/run', {
          book_id: bookId.value,
          year: Number(year.value) || undefined,
          month: Number(month.value) || undefined,
          plan_ids: ids.length ? ids : undefined,
        })
        amortResult.value = done
        message.value = done.created.length
          ? '已生成 ' + done.created.length + ' 张摊销凭证：' + done.created.map(item => item.name).join('、')
          : '没有生成新凭证'
        if (done.failed?.length) {
          message.value += '；' + done.failed.length + ' 条失败，请看下面的原因'
        }
        await loadPlans()
      }
      async function undoAmortRun(row) {
        await host.api.post('/amort/runs/' + row.id + '/undo', { book_id: bookId.value })
        message.value = row.voucher_no
          ? '已撤销「' + row.period_label + ' ' + planName(row.plan_id) + '」的摊销记录（凭证 ' + row.voucher_no + ' 仍在，请到凭证页自行处理）'
          : '已撤销摊销记录'
        await loadPlans()
      }

      async function doPreview() {
        const result0 = await host.api.post('/preview', {
          book_id: bookId.value,
          year: Number(year.value) || undefined,
          month: Number(month.value) || undefined,
          rule_ids: Object.keys(picked.value).filter(key => picked.value[key]).map(Number),
        })
        preview.value = result0
        result.value = null
      }
      async function doRun() {
        const runIds = Object.keys(picked.value).filter(key => picked.value[key]).map(Number)
        const done = await host.api.post('/run', {
          book_id: bookId.value,
          year: Number(year.value) || undefined,
          month: Number(month.value) || undefined,
          rule_ids: runIds.length ? runIds : undefined,
        })
        result.value = done
        message.value = done.created.length
          ? '已生成 ' + done.created.length + ' 张凭证：' + done.created.map(item => item.voucher_no).join('、')
          : '没有生成新凭证'
        if (done.failed?.length) {
          message.value += '；' + done.failed.length + ' 条失败，请看下面的原因'
        }
        await loadBook()
      }
      async function undoRun(row) {
        await host.api.post('/runs/' + row.id + '/undo', { book_id: bookId.value })
        message.value = row.voucher_no
          ? '已撤销「' + row.period_label + ' ' + ruleName(row.rule_id) + '」的记账记录（凭证 ' + row.voucher_no + ' 仍在，请到凭证页自行处理）'
          : '已撤销记账记录'
        await loadBook()
      }

      host.onMounted(() => act(async () => {
        await loadBooks()
        await loadBook()
      }))
      // 顶栏换账套（含从「没选账」变成选了一本）：整页按新账重来。
      host.watch(bookId, () => { act(switchBook) })

      // ------------------------------------------------------------- 控件
      // primary 是这块里真正要点的那个动作；其余一律描边。
      const button = (label, handler, disabled, primary) => h('button', {
        type: 'button',
        class: 'pd-btn' + (primary ? ' pd-primary' : ''),
        disabled: busy.value || Boolean(disabled),
        onClick: () => act(handler),
      }, label)
      // 表格里的行内动作：无边框的小字按钮。一列方框按钮会把表格压得比数字还重。
      const linkButton = (label, handler, disabled, danger) => h('button', {
        type: 'button',
        class: 'pd-btn pd-link' + (danger ? ' pd-danger' : ''),
        disabled: busy.value || Boolean(disabled),
        onClick: () => act(handler),
      }, label)
      const field = (label, control) => h('label', { class: 'pd-field' }, [label, ' ', control])
      // 表单项：标签在上、控件在下、说明垫底 —— 宿主表单的排法。行内排布在
      // 四个字段挤在一行时，标签长短不一，控件就对不齐了。
      const formItem = (label, control, hint) => h('div', { class: 'pd-form-item' }, [
        h('label', { class: 'pd-form-label' }, label),
        h('div', { class: 'pd-form-control' }, control),
        hint ? h('p', { class: 'pd-form-hint' }, hint) : null,
      ])
      const input = (label, value, onChange, options = {}) => h('input', Object.assign({
        type: 'text',
        value,
        'aria-label': label,
        disabled: busy.value || Boolean(options.locked),
        // 第二个参数把原始事件也交给调用方：要拿光标位置（插入变量）时用得上。
        onInput: event => onChange(event.target.value, event),
      }, options.attrs || {}))
      const select = (label, value, onChange, options = {}) => h('select', {
        value,
        'aria-label': label,
        disabled: busy.value || Boolean(options.locked),
        onChange: event => onChange(event.target.value),
      }, options.options || [])
      // 科目选择器。原生 <select> 到了几十个科目就只能拖着滚动条找，改为可输入
      // 的组合框：打字按编码或名称过滤，点选项选上；直接敲完整编码或
      // 「编码 名称」失焦也能认。同一时刻只展开一个，避免多行分录的下拉互相盖住。
      //
      // **一份实现，多处用**：分录科目与摊销计划的借贷科目共用它（用 key 区分
      // 是谁展开的）。两份实现必然走偏 —— 而摊销那边要的正是分录那边那套
      // 「敲编码回车就选中」的手感。
      const openSubject = host.ref(null)
      const subjectKeyword = host.ref('')
      // 高亮项：回车选的是它，不是列表第一行。上下键移动它，鼠标移上去也跟着。
      const subjectHighlight = host.ref(0)
      // 下拉容器的 DOM 引用：方向键往下走时要把高亮项滚进可视区。
      const pickerBox = host.ref(null)
      const subjectLabel = code => {
        const found = subjects.value.find(subject => subject.code === code)
        return found ? found.code + ' ' + found.name : (code || '')
      }
      const matchSubjects = () => matchSubjectList(subjects.value, subjectKeyword.value)
      // 敲完整编码、完整「编码 名称」，或「编码 + 空格 + 别的字」都算认下了这个科目。
      const findExact = typed => exactSubjectCode(subjects.value, typed)
      // 高亮项滚进可视区：科目多的时候列表要滚，不滚就看不见选中的那一条。
      const scrollHighlight = () => {
        const root = pickerBox.value
        if (!root || typeof root.querySelector !== 'function') return
        const node = root.querySelector('.pd-subject-opt.on')
        if (node && typeof node.scrollIntoView === 'function') node.scrollIntoView({ block: 'nearest' })
      }

      /**
       * 一个科目选择器。
       *
       * key 区分是哪个字段展开的，value 是当前选中的编码，commit 负责把选中的
       * 编码写回去 —— 选择器本身不关心写到哪儿去。
       */
      const subjectPicker = (key, value, commit, ariaLabel) => {
        const opened = () => openSubject.value === key
        const reset = () => {
          openSubject.value = null
          subjectKeyword.value = ''
          subjectHighlight.value = 0
        }
        // 选定并收起。回车和点选项走同一条路，不各写一套，免得两边行为不一样。
        const choose = code => {
          commit(code)
          reset()
        }
        const close = () => {
          // 延迟一拍再收：选项的 click 是在 mousedown 之后触发的，立刻关会把那一下
          // 点击连同它要选的科目一起丢掉。
          setTimeout(() => {
            if (!opened()) return
            const typed = subjectKeyword.value.trim()
            reset()
            if (!typed) return
            // 直接敲完整编码或「编码 名称」也算选上了，不必回列表里点。
            const exact = findExact(typed)
            if (exact) commit(exact.code)
          }, 120)
        }
        return h('div', {
          class: 'pd-picker',
          // 引用只挂在展开的那一个上：同时展开多个时，引用指向最后渲染的那个。
          ref: opened() ? pickerBox : undefined,
        }, [
          h('input', {
            type: 'text',
            class: 'pd-subject',
            value: opened() ? subjectKeyword.value : subjectLabel(value),
            placeholder: '搜科目编码或名称',
            'aria-label': ariaLabel,
            disabled: busy.value,
            onFocus: () => { openSubject.value = key; subjectKeyword.value = ''; subjectHighlight.value = 0 },
            onInput: event => {
              openSubject.value = key
              subjectKeyword.value = event.target.value
              subjectHighlight.value = 0
            },
            onBlur: () => close(),
            onKeydown: event => {
              const list = matchSubjects()
              const last = Math.max(list.length - 1, 0)
              if (event.key === 'ArrowDown') {
                event.preventDefault()
                subjectHighlight.value = Math.min(subjectHighlight.value + 1, last)
                setTimeout(scrollHighlight, 0)
                return
              }
              if (event.key === 'ArrowUp') {
                event.preventDefault()
                subjectHighlight.value = Math.max(subjectHighlight.value - 1, 0)
                setTimeout(scrollHighlight, 0)
                return
              }
              if (event.key === 'Escape') {
                // Esc 是「不选」：关掉下拉，但已经敲进去的字留在框里由用户改。
                event.preventDefault()
                reset()
                return
              }
              if (event.key !== 'Enter') return
              // 回车选中。敲了完整编码就选它，否则选高亮的那一条 ——
              // 「敲 1001 然后回车」不必再伸手去点下拉。
              event.preventDefault()
              const code = chooseSubjectCode(subjects.value, subjectKeyword.value, subjectHighlight.value)
              if (code) choose(code)
            },
          }),
          opened() ? h('div', {
            class: 'pd-subject-menu',
            // 阻止默认行为才点得到选项：不然指针按下的一瞬间输入框先失焦，
            // 下拉会被关掉，第一下点击永远选不中。
            onMousedown: event => event.preventDefault(),
          }, [matchSubjects().map((subject, i) => h('button', {
            key: subject.code, type: 'button',
            class: 'pd-subject-opt' + (i === subjectHighlight.value ? ' on' : ''),
            onMouseEnter: () => { subjectHighlight.value = i },
            onClick: () => choose(subject.code),
          }, subject.code + ' ' + subject.name))]) : null,
        ])
      }

      // ------------------------------------------------------------- 摘要变量
      // 变量表由后端算：清单、实时预览、最后写进凭证的摘要是**同一处**算出来的，
      // 页面上的取值不会和凭证里的对不上。
      //
      // 清单是**卡片级**的：整块常驻在卡片头部下面，每条分录旁边不再挂一个
      // 「变量」按钮。按钮留着的结果是每行都杵着一个开关，而清单只有一处 ——
      // 用户会以为是两个功能，点了才知道点的是哪一个。
      // 「插到哪条分录」改由清单自己头上的下拉框决定。
      const varCatalog = host.ref([])      // [{ name, value, desc }]
      const varPreviews = host.ref({})     // { 目标键: { text, unknown } }
      const varCarets = host.ref({})       // { 目标键: 光标位置 }（按分录各记一份）
      const varTargetIndex = host.ref(0)   // 清单插到第几条分录（0 基）
      const varOpen = host.ref(false)      // 清单默认收起
      let varTimer = null
      const varSeq = {}                    // 每个目标各自记版本号，旧的响应直接丢

      const entryVarTarget = index => ({ key: 'entry:' + index, index })
      const varTarget = () => entryVarTarget(varTargetIndex.value)
      const entrySummary = index => text(draft.value.entries[index]?.summary)

      function refreshDraftVariables() {
        if (!alive) return
        const entries = draft.value.entries || []
        const wanted = new Set()
        const current = Number(varTargetIndex.value)
        if (Number.isInteger(current) && current >= 0 && current < entries.length) {
          wanted.add(current)
        }
        entries.forEach((entry, index) => {
          if (String(entry.summary || '').includes('{')) wanted.add(index)
        })
        wanted.forEach(index => {
          refreshVariables(entryVarTarget(index), entrySummary(index))
        })
      }

      function resetVariablePreviewState(nextTargetIndex = null, refresh = false, clearCarets = false) {
        if (varTimer) {
          clearTimeout(varTimer)
          varTimer = null
        }
        Object.keys(varSeq).forEach(key => { varSeq[key] += 1 })
        varPreviews.value = {}
        if (clearCarets) varCarets.value = {}
        const entries = draft.value.entries || []
        const lastIndex = Math.max(0, entries.length - 1)
        if (nextTargetIndex !== null) {
          varTargetIndex.value = Number.isInteger(nextTargetIndex)
            ? Math.min(Math.max(nextTargetIndex, 0), lastIndex)
            : 0
        } else if (varTargetIndex.value < 0 || varTargetIndex.value > lastIndex) {
          varTargetIndex.value = lastIndex
        }
        if (refresh) refreshDraftVariables()
      }

      const loadVariables = async (target, template) => {
        if (!alive) return
        const seq = (varSeq[target.key] || 0) + 1
        varSeq[target.key] = seq
        try {
          const data = await host.api.post('/variables', {
            year: Number(year.value) || undefined,
            month: Number(month.value) || undefined,
            template: template || '',
            day_of_month: draft.value.day_of_month,
            rule_name: draft.value.name,
          })
          if (!alive || varSeq[target.key] !== seq) return
          varCatalog.value = data.variables || []
          varPreviews.value = {
            ...varPreviews.value,
            [target.key]: { text: data.resolved || '', unknown: data.unknown || [] },
          }
        } catch (error) {
          if (!alive || varSeq[target.key] !== seq) return
          throw error
        }
      }
      const refreshVariables = async (target, template) => {
        try {
          await loadVariables(target, template)
        } catch (error) {
          if (alive) message.value = errorText(error)
        }
      }
      // 每敲一个字就问一次后端太吵，攒一停再问。
      const scheduleVariables = (target, template) => {
        if (!alive) return
        if (varTimer) clearTimeout(varTimer)
        varTimer = setTimeout(() => {
          varTimer = null
          if (alive) refreshVariables(target, template)
        }, 300)
      }
      // 光标按分录各记一份：清单插到第 2 条时，不该拿第 1 条的光标位置去插。
      const rememberCaret = (index, caret) => {
        const key = entryVarTarget(index).key
        varCarets.value = { ...varCarets.value, [key]: caret }
      }
      // 清单的目标跟着「用户正在动的那条分录」走：点进第 2 条的摘要框，上面的
      // 清单就自动改成插到第 2 条，不用再去下拉框里选一次。
      const focusEntry = index => {
        if (varTargetIndex.value !== index) varTargetIndex.value = index
      }
      const insertVariable = name => {
        const plan = variableInsertPlan(draft.value.entries, varTargetIndex.value, name, varCarets.value)
        if (!plan) return
        patchEntry(plan.index, { summary: plan.text })
        rememberCaret(plan.index, plan.caret)
        scheduleVariables(entryVarTarget(plan.index), plan.text)
      }

      // 清单常驻卡片头部：进页面就得有内容，不能等用户去点哪个按钮。
      host.onMounted(() => {
        refreshDraftVariables()
      })
      // 记账月份改了，变量取值跟着改（清单、预览、最后写进凭证的摘要同源）。
      host.watch([() => year.value, () => month.value], () => {
        refreshDraftVariables()
      })
      host.onUnmounted(() => {
        alive = false
        if (varTimer) {
          clearTimeout(varTimer)
          varTimer = null
        }
        Object.keys(varSeq).forEach(key => { varSeq[key] += 1 })
      })

      const confirmBar = () => {
        const state = confirmText.value
        if (!state) return null
        const finish = () => { confirmText.value = '' }
        const yes = () => {
          const key = state.key
          finish()
          if (key.startsWith('rule:')) {
            const rule = rules.value.find(item => item.id === Number(key.slice(5)))
            if (rule) act(() => removeRule(rule))
          } else if (key.startsWith('plan:')) {
            const plan = plans.value.find(item => item.id === Number(key.slice(5)))
            if (plan) act(() => removePlan(plan))
          } else if (key.startsWith('amortrun:')) {
            const row = amortRuns.value.find(item => item.id === Number(key.slice(9)))
            if (row) act(() => undoAmortRun(row))
          } else {
            const row = runs.value.find(item => item.id === Number(key.slice(4)))
            if (row) act(() => undoRun(row))
          }
        }
        return h('div', { class: 'pd-confirm', role: 'alert', 'data-testid': 'pd-confirm' }, [
          h('span', {}, state.text),
          ' ',
          h('button', {
            type: 'button', class: 'pd-btn pd-mini pd-danger', disabled: busy.value, onClick: yes,
          }, '确定'),
          ' ',
          h('button', {
            type: 'button', class: 'pd-btn pd-mini', disabled: busy.value, onClick: finish,
          }, '取消'),
        ])
      }

      // 顶栏那本账是只读的：只说明「能看不能改」，账套名不用再写一遍 ——
      // 顶栏和页首各写一次，读的人还得自己确认两处说的是不是同一本。
      const readOnlyTag = () => (current() && !writable()
        ? h('span', { class: 'pd-tag pd-tag-warning' }, '只读账套')
        : null)

      // 页签是**每次渲染都重新造**的：写成建好的 VNode 常量，Vue 会把它当成
      // 同一个节点复用，`on` 那个高亮就永远停在第一次渲染的那一项上
      // （内容切了、页签还亮着旧的）。
      const tabBar = () => h('nav', { class: 'pd-tabs', role: 'tablist', 'data-testid': 'pd-tabs' }, TABS.map(item => [
        item.groupStart ? h('span', { key: 'sep-' + item.key, class: 'pd-tab-sep', 'aria-hidden': 'true' }) : null,
        h('button', {
          key: item.key,
          type: 'button',
          role: 'tab',
          'aria-selected': tab.value === item.key ? 'true' : 'false',
          class: 'pd-tab' + (tab.value === item.key ? ' on' : ''),
          disabled: busy.value,
          onClick: () => { tab.value = item.key },
        }, item.label),
      ]))

      // ------------------------------------------------------------- 规则页
      const ruleTable = () => {
        if (!rules.value.length) {
          return h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '这个账套还没有周期规则'),
            h('p', { class: 'pd-hint' }, '用下面的表单加一条，比如「办公室租金」：每月 25 号，借 管理费用，贷 银行存款。'),
          ])
        }
        return h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
          h('thead', {}, h('tr', {}, ['规则', '每月', '金额', '分录', '起止年月', '状态', '操作']
            .map(title => h('th', { scope: 'col', class: title === '金额' ? 'pd-num' : undefined }, title)))),
          h('tbody', {}, rules.value.map(rule => {
            const entries = rule.entries || []
            return h('tr', { key: rule.id, class: rule.enabled ? '' : 'pd-off' }, [
              h('td', {}, h('span', { class: 'pd-strong' }, rule.name)),
              h('td', {}, '第 ' + rule.day_of_month + ' 天'),
              h('td', { class: 'pd-num' }, Number(rule.amount || 0).toFixed(2)),
              h('td', {}, h('div', {}, entries.map((entry, index) => h('div', { key: index, class: 'pd-entry-line' },
                h('span', { class: 'pd-dir' }, entry.direction === 'DEBIT' ? '借' : '贷'),
                ' ',
                entry.code,
                ' ',
                h('span', { class: 'pd-num' }, Number(entry.amount || 0).toFixed(2)),
                entry.summary
                  ? h('span', { class: 'pd-summary-text', title: entry.summary }, '（' + entry.summary + '）')
                  : null))),
                h('span', { class: 'pd-sub' }, '共 ' + entries.length + ' 条')),
              h('td', {}, [rule.start_label, rule.end_label].filter(Boolean).join(' ~ ') || '不限'),
              h('td', {}, rule.enabled
                ? h('span', { class: 'pd-tag pd-tag-success' }, '启用')
                : h('span', { class: 'pd-tag pd-tag-info' }, '停用')),
              h('td', { class: 'pd-actions' }, [
                linkButton('编辑', () => editRule(rule)),
                linkButton('删除', () => askConfirm('rule:' + rule.id,
                  '删除规则「' + rule.name + '」？已记过账的规则要先撤销执行记录。'), !writable(), true),
              ]),
            ])
          })),
        ]))
      }

      // 借贷合计直接算给用户看。分录各自带金额之后，「平不平」不再一眼看得出来，
      // 而等到下月自动记账跑完才在执行记录里看到失败就太晚了 —— 保存前就说清楚。
      const balanceOf = () => {
        let debit = 0
        let credit = 0
        for (const entry of draft.value.entries) {
          const value = Number(text(entry.amount).replace(/[,\s¥￥]/g, ''))
          if (!Number.isFinite(value)) continue
          if (entry.direction === 'DEBIT') debit += value
          else credit += value
        }
        const cents = value => Math.round(value * 100)
        return { debit, credit, ok: debit > 0 && cents(debit) === cents(credit) }
      }

      // 借贷合计直接算给用户看。分录各自带金额之后，「平不平」不再一眼看得出来，
      // 而等到下月自动记账跑完才在执行记录里看到失败就太晚了 —— 保存前就说清楚。
      // 差额摆成一个数，而不是一句话：平不平看颜色和「差 12.00」就够了。
      const balanceLine = () => {
        const { debit, credit, ok } = balanceOf()
        // 一分钱都还没填时不摆这块：新表单一进来就挂一条琥珀色的「还差 0.00」，
        // 像是哪里错了。
        if (!debit && !credit) return null
        const gap = Math.abs(debit - credit)
        return h('div', { class: 'pd-balance ' + (ok ? 'ok' : 'bad') }, [
          h('span', {}, '借方 ', h('b', {}, debit.toFixed(2))),
          h('span', {}, '贷方 ', h('b', {}, credit.toFixed(2))),
          h('span', {}, ok ? '借贷平衡' : '还差 ' + gap.toFixed(2)),
        ])
      }

      // 摘要框下方的实时提示：这条摘要最后会写成什么。
      const summaryHint = index => {
        const preview = varPreviews.value[entryVarTarget(index).key]
        if (!preview) return null
        if (preview.unknown && preview.unknown.length) {
          return h('span', { class: 'pd-var-warn' },
            '未知变量 ' + preview.unknown.map(name => '{' + name + '}').join('、') + '，会原样写进凭证')
        }
        if (!preview.text) return null
        return h('span', { class: 'pd-var-preview' }, '→ ' + preview.text)
      }

      // 变量清单：按钮跟着卡片标题走（「新增规则」同一行、贴右边），清单本身
      // 展开在标题下面。之前按钮自己占一行，卡片顶上多出一条空横条。
      //
      // 清单整块放在卡片层级，不做分录行里的浮层：分录表有 overflow:hidden
      // （给表头圆角用），浮层会被裁掉一大截，列表根本显示不全。
      //
      // 默认收起：清单有三十多行，常驻展开会把整个表单压得很长，而多数时候
      // 用户只是写摘要、不用变量。
      const varToggle = () => h('button', {
        type: 'button',
        class: 'pd-var-toggle',
        'aria-expanded': varOpen.value ? 'true' : 'false',
        'aria-label': varOpen.value ? '收起变量清单' : '展开变量清单',
        disabled: busy.value,
        onClick: () => { varOpen.value = !varOpen.value },
      }, [
        h('span', {}, '变量清单'),
        h('span', { class: 'pd-var-caret' }, varOpen.value ? '▾' : '▸'),
      ])

      const variablePanel = () => {
        if (!varOpen.value) return null
        const entries = draft.value.entries
        return h('div', { class: 'pd-var-panel', 'data-testid': 'pd-var-panel' }, [
          h('div', { class: 'pd-var-head' }, [
            // 清单只有一处，「插到哪条分录」就得由清单自己说清楚：下拉框列出
            // 全部分录，用户点一行变量，就插到选中的那条摘要里。
            h('label', { class: 'pd-var-field' }, [
              '插到',
              h('select', {
                class: 'pd-var-target-select',
                value: String(varTargetIndex.value),
                'aria-label': '变量插到第几条分录',
                disabled: busy.value,
                onChange: event => {
                  const index = Number(event.target.value)
                  if (!Number.isInteger(index) || index < 0 || index >= entries.length) return
                  varTargetIndex.value = index
                  const next = entryVarTarget(index)
                  refreshVariables(next, entrySummary(index))
                },
              }, entries.map((entry, i) => h('option', {
                key: i, value: String(i), selected: i === varTargetIndex.value,
              }, (i + 1) + ' 号分录（' + (entry.direction === 'CREDIT' ? '贷方' : '借方') + '）'))),
              '的摘要',
            ]),
          ]),
          // 变量有二十来条，列表自己滚动，表头吸顶。
          h('div', { class: 'pd-var-scroll' }, h('table', { class: 'pd-var-table' }, [
            h('thead', {}, h('tr', {}, ['变量', '取值', '说明'].map(title => h('th', { scope: 'col' }, title)))),
            h('tbody', {}, varCatalog.value.map(item => h('tr', {
              key: item.name, class: 'pd-var-row', title: '点击插入 {' + item.name + '}',
              onClick: () => insertVariable(item.name),
            }, [
              h('td', {}, '{' + item.name + '}'),
              h('td', {}, item.value),
              h('td', {}, item.desc),
            ]))),
          ])),
        ])
      }

      const entryRows = () => draft.value.entries.map((entry, index) => h('div', {
        key: index, class: 'pd-entry',
      }, [
        h('div', { class: 'pd-cell pd-cell-dir' }, select('分录 ' + (index + 1) + ' 方向', entry.direction,
          value => patchEntry(index, { direction: value }), {
            options: [h('option', { value: 'DEBIT' }, '借方'), h('option', { value: 'CREDIT' }, '贷方')],
          })),
        h('div', { class: 'pd-cell pd-cell-subject' }, subjectPicker('entry:' + index, entry.code,
          code => patchEntry(index, { code }), '分录 ' + (index + 1) + ' 科目')),
        h('div', { class: 'pd-cell pd-cell-summary' }, h('div', { class: 'pd-summary' }, [
          h('div', { class: 'pd-summary-row' }, [
            input('分录 ' + (index + 1) + ' 摘要', entry.summary,
              (value, event) => {
                patchEntry(index, { summary: value })
                if (event && typeof event.target.selectionStart === 'number') {
                  rememberCaret(index, event.target.selectionStart)
                }
                // 正在改哪条，变量清单就插到哪条：不用再去清单里选一次。
                focusEntry(index)
                const target = entryVarTarget(index)
                // 只有真的写了变量才去问后端要解析结果：纯文字摘要不必打扰后端。
                // 但清单正在显示这条时例外 —— 面板上要跟着显示解析结果。
                if (value.indexOf('{') >= 0 || varTargetIndex.value === index) {
                  scheduleVariables(target, value)
                }
              },
              { attrs: {
                placeholder: '留空自动写「月份 + 规则名」',
                class: 'pd-summary-input',
                // 点进哪条摘要，清单就跟着切到哪条；光标位置也按条记下，
                // 点变量时插在光标处而不是从头插。
                onFocus: event => {
                  focusEntry(index)
                  if (typeof event.target.selectionStart === 'number') {
                    rememberCaret(index, event.target.selectionStart)
                  }
                },
                onClick: event => {
                  focusEntry(index)
                  if (typeof event.target.selectionStart === 'number') {
                    rememberCaret(index, event.target.selectionStart)
                  }
                },
              } }),
          ]),
          summaryHint(index),
        ])),
        h('div', { class: 'pd-cell pd-cell-amount' }, input('分录 ' + (index + 1) + ' 金额', entry.amount,
          value => patchEntry(index, { amount: value }),
          { attrs: { placeholder: '金额', inputmode: 'decimal', class: 'pd-amount' } })),
        h('div', { class: 'pd-cell pd-cell-action' }, linkButton('删除', () => dropEntry(index), false, true)),
      ]))

      const ruleForm = () => h('section', { class: 'pd-card' }, [
        h('header', { class: 'pd-card-head' }, [
          h('h2', {}, editingId.value ? '编辑规则' : '新增规则'),
          editingId.value ? h('span', { class: 'pd-tag pd-tag-info' }, '编辑中') : null,
          h('div', { class: 'pd-var-bar', 'data-testid': 'pd-var-bar' }, [varToggle()]),
        ]),
        // 展开的清单接在卡片头部下面：整块展开，列表自带滚动，不会被裁。
        variablePanel(),
        h('div', { class: 'pd-section' }, [
          h('h3', { class: 'pd-section-title' }, '基本信息'),
          h('div', { class: 'pd-form-grid' }, [
            formItem('规则名称', input('规则名称', draft.value.name,
              value => { draft.value = { ...draft.value, name: value } },
              { attrs: { placeholder: '如 办公室租金' } })),
            formItem('凭证日期', h('input', {
              type: 'number', min: 1, max: 31, value: draft.value.day_of_month,
              'aria-label': '凭证日期', disabled: busy.value,
              onInput: event => { draft.value = { ...draft.value, day_of_month: Number(event.target.value) || 1 } },
            }), '当月没有这一天就落在最后一天。'),
            formItem('起始年月', h('input', {
              type: 'month', value: draft.value.start_label, required: true,
              'aria-label': '起始年月', disabled: busy.value,
              onInput: event => { draft.value = { ...draft.value, start_label: event.target.value } },
            })),
            formItem('结束年月', h('input', {
              type: 'month', value: draft.value.end_label,
              'aria-label': '结束年月', disabled: busy.value,
              onInput: event => { draft.value = { ...draft.value, end_label: event.target.value } },
            }), '留空长期有效。'),
          ]),
        ]),
        h('div', { class: 'pd-section' }, [
          h('h3', { class: 'pd-section-title' }, '分录明细'),
          h('div', { class: 'pd-entry-table' }, [
            h('div', { class: 'pd-entry-head' }, [
              h('span', {}, '方向'), h('span', {}, '科目'), h('span', {}, '摘要'),
              h('span', { class: 'pd-num' }, '金额'), h('span', {}, ''),
            ]),
            entryRows(),
          ]),
          h('div', { class: 'pd-entry-tools' }, [
            button('加一条借方', () => addEntry('DEBIT')),
            button('加一条贷方', () => addEntry('CREDIT')),
          ]),
          balanceLine(),
        ]),
        h('footer', { class: 'pd-card-foot' }, [
          h('label', { class: 'pd-check' }, [
            h('input', {
              type: 'checkbox', checked: draft.value.enabled,
              'aria-label': '启用这条规则', disabled: busy.value,
              onChange: event => { draft.value = { ...draft.value, enabled: event.target.checked } },
            }),
            ' 启用这条规则',
          ]),
          h('div', { class: 'pd-card-actions' }, [
            editingId.value ? button('取消编辑', resetDraft) : null,
            button(editingId.value ? '保存修改' : '添加规则', saveRule, !writable(), true),
          ]),
        ]),
      ])

      const rulesPane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-rules' }, [
        ruleTable(),
        ruleForm(),
      ])

      // ------------------------------------------------------------- 执行页
      const monthPicker = () => h('div', { class: 'pd-month' }, [
        field('年份', h('input', {
          type: 'number', value: year.value, min: 1970, max: 2999,
          'aria-label': '目标年份', disabled: busy.value,
          onInput: event => { year.value = Number(event.target.value) || year.value },
        })),
        field('月份', h('select', {
          value: month.value, 'aria-label': '目标月份', disabled: busy.value,
          onChange: event => { month.value = Number(event.target.value) },
        }, Array.from({ length: 12 }, (_item, i) => h('option', { key: i + 1, value: i + 1 }, (i + 1) + ' 月')))),
      ])

      const pickPane = () => h('section', { class: 'pd-card' }, [
        h('header', { class: 'pd-card-head' }, [
          h('h2', {}, '选择月份与规则'),
          h('div', { class: 'pd-toolbar' }, [
            monthPicker(),
            h('span', { class: 'pd-grow' }),
            button('试算', doPreview, !bookId.value),
            button('按选中规则记账', doRun, !writable() || !bookId.value, true),
          ]),
        ]),
        h('div', { class: 'pd-section' }, [
          h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['选', '规则', '每月', '凭证日期', '状态']
              .map(title => h('th', { scope: 'col' }, title)))),
            h('tbody', {}, rules.value.length ? rules.value.map(rule => {
              const done = runs.value.some(row => row.rule_id === rule.id
                && row.period_label === year.value + '年' + month.value + '月')
              return h('tr', { key: rule.id, class: done ? 'pd-off' : '' }, [
                h('td', {}, h('input', {
                  type: 'checkbox', checked: Boolean(picked.value[rule.id]),
                  disabled: busy.value || done,
                  'aria-label': '选择 ' + rule.name,
                  onChange: event => { picked.value = { ...picked.value, [rule.id]: event.target.checked } },
                })),
                h('td', {}, h('span', { class: 'pd-strong' }, rule.name)),
                h('td', {}, '第 ' + rule.day_of_month + ' 天'),
                h('td', {}, rule.day_of_month > 28
                  ? year.value + '-' + String(month.value).padStart(2, '0') + '（当月最后一天）'
                  : year.value + '-' + String(month.value).padStart(2, '0') + '-' + String(rule.day_of_month).padStart(2, '0')),
                h('td', {}, done
                  ? h('span', { class: 'pd-tag pd-tag-info' }, '本月已记账')
                  : (rule.enabled
                    ? h('span', { class: 'pd-tag pd-tag-success' }, '待记账')
                    : h('span', { class: 'pd-tag pd-tag-info' }, '规则已停用'))),
              ])
            }) : [h('tr', { key: 'empty' }, h('td', { colspan: 5 }, '这个账套还没有规则，先到「周期规则」添加。'))]),
          ])),
          h('p', { class: 'pd-hint' },
            '不勾选时，按当月全部到期的规则记账。同一规则每月只记一次，重复点不会多记。'),
        ]),
      ])

      const previewPane = () => {
        const data = preview.value
        if (!data) return null
        const rows = data.plans || []
        // 变量名写错时试算页要说出来：等到真的记了账才发现摘要里留着一个
        // {xxx}，那笔账已经进明细账了。
        const warnings = rows.flatMap(row => (row.warnings || []).map(item => row.name + '：' + item))
        return h('div', { class: 'pd-result', 'data-testid': 'pd-preview' }, [
          h('h3', {}, '试算结果（' + data.year + '年' + data.month + '月）'),
          data.problems?.length ? h('ul', { class: 'pd-err' }, data.problems.map((item, i) => h('li', { key: i }, item))) : null,
          warnings.length ? h('ul', { class: 'pd-var-warn pd-warn-list' },
            warnings.map((item, i) => h('li', { key: i }, item))) : null,
          rows.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['规则', '凭证日期', '借方合计', '凭证摘要', '分录摘要']
              .map(title => h('th', { scope: 'col', class: title === '借方合计' ? 'pd-num' : undefined }, title)))),
            h('tbody', {}, rows.map(row => h('tr', { key: row.rule_id }, [
              h('td', {}, h('span', { class: 'pd-strong' }, row.name)),
              h('td', {}, row.voucher_date),
              h('td', { class: 'pd-num' }, Number(row.debit_total).toFixed(2)),
              h('td', {}, row.remark || '—'),
              h('td', {}, h('div', {}, (row.entries || []).map(entry => h('div', {
                key: entry.direction + '|' + (entry.code || '') + '|' + entry.amount,
                class: 'pd-entry-line',
              }, h('span', { class: 'pd-dir' }, entry.direction === 'DEBIT' ? '借' : '贷'),
                ' ', entry.code || '',
                ' ', h('span', { class: 'pd-num' }, Number(entry.amount).toFixed(2)),
                entry.summary
                  ? h('span', { class: 'pd-summary-text', title: entry.summary }, '（' + entry.summary + '）')
                  : null)))),
            ]))),
          ])) : h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '没有需要生成的凭证'),
            h('p', { class: 'pd-hint' }, '这个月没有到期且没记过账的规则。'),
          ]),
          data.skipped?.length ? h('details', { class: 'pd-skip' }, [
            h('summary', {}, '跳过 ' + data.skipped.length + ' 条'),
            h('ul', {}, data.skipped.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
        ])
      }

      const resultPane = () => {
        const data = result.value
        if (!data) return null
        return h('div', { class: 'pd-result', 'data-testid': 'pd-result' }, [
          h('h3', {}, '记账结果'),
          data.created?.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['规则', '凭证号', '凭证日期', '金额']
              .map(title => h('th', { scope: 'col', class: title === '金额' ? 'pd-num' : undefined }, title)))),
            h('tbody', {}, data.created.map(item => h('tr', { key: item.voucher_id || item.name }, [
              h('td', {}, h('span', { class: 'pd-strong' }, item.name)),
              h('td', {}, item.voucher_no || '—'),
              h('td', {}, item.voucher_date),
              h('td', { class: 'pd-num' }, Number(item.amount).toFixed(2)),
            ]))),
          ])) : h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '这次没有生成新凭证'),
            h('p', { class: 'pd-hint' }, '没有到期且没记过账的规则，或这些规则本月已经记过了。'),
          ]),
          data.failed?.length ? h('div', { class: 'pd-err' }, [
            h('p', {}, data.failed.length + ' 条没有记上：'),
            h('ul', {}, data.failed.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
          data.skipped?.length ? h('details', { class: 'pd-skip' }, [
            h('summary', {}, '跳过 ' + data.skipped.length + ' 条'),
            h('ul', {}, data.skipped.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
        ])
      }

      const executePane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-execute' }, [
        pickPane(),
        previewPane(),
        resultPane(),
      ])

      // ------------------------------------------------------------- 记录页
      const runsOfYear = list => list.filter(row =>
        !currentYear.value || Number(row.period_year) === currentYear.value)
      const visibleRuns = host.computed(() => runsOfYear(runs.value))
      const visibleAmortRuns = host.computed(() => runsOfYear(amortRuns.value))
      const runsPane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-runs' }, [
        visibleRuns.value.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
          h('thead', {}, h('tr', {}, ['月份', '规则', '凭证号', '凭证日期', '金额', '触发方式', '操作']
            .map(title => h('th', { scope: 'col', class: title === '金额' ? 'pd-num' : undefined }, title)))),
          h('tbody', {}, visibleRuns.value.map(row => h('tr', { key: row.id }, [
            h('td', {}, row.period_label),
            h('td', {}, h('span', { class: 'pd-strong' }, ruleName(row.rule_id))),
            h('td', {}, row.voucher_no || '—'),
            h('td', {}, row.voucher_date),
            h('td', { class: 'pd-num' }, Number(row.amount || 0).toFixed(2)),
            h('td', {}, ({ catchup: '结账补记', scheduled: '定时任务', manual: '手动执行' })[row.trigger] || row.trigger),
            h('td', { class: 'pd-actions' }, linkButton('撤销记录', () => askConfirm('run:' + row.id,
              '撤销「' + row.period_label + ' ' + ruleName(row.rule_id) + '」的记账记录？凭证 ' + (row.voucher_no || '') + ' 不会被删除。'), !writable())),
          ]))),
        ])) : h('div', { class: 'pd-empty' }, [
          h('p', { class: 'pd-empty-title' },
            currentYear.value ? currentYear.value + ' 年还没有执行记录' : '还没有执行记录'),
          h('p', { class: 'pd-hint' }, '记账之后，这里会列出每条规则每个月是否记过账。撤销只删除这条记录，凭证本身仍在，需要请到凭证页自行处理。'),
        ]),
      ])

      // ------------------------------------------------------------- 摊销页
      const amortPlanTable = () => {
        if (!plans.value.length) {
          return h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '这个账套还没有摊销计划'),
            h('p', { class: 'pd-hint' }, '用下面的表单加一条，比如「软件使用费 3600 元分 12 期」：'
              + '借 管理费用，贷 长期待摊费用，每期一张凭证。'),
          ])
        }
        return h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
          h('thead', {}, h('tr', {}, ['计划', '总额', '期数', '已摊', '剩余', '状态', '操作']
            .map(title => h('th', {
              scope: 'col',
              class: ['总额', '期数', '已摊', '剩余'].includes(title) ? 'pd-num' : undefined,
            }, title)))),
          h('tbody', {}, plans.value.map(plan => h('tr', { key: plan.id, class: plan.enabled ? '' : 'pd-off' }, [
            h('td', {}, [
              h('span', { class: 'pd-strong' }, plan.name),
              h('div', { class: 'pd-sub' }, amortPendingText(plan)),
            ]),
            h('td', { class: 'pd-num' }, Number(plan.total_amount || 0).toFixed(2)),
            h('td', { class: 'pd-num' }, plan.period_count),
            h('td', { class: 'pd-num' }, Number(plan.amortized || 0).toFixed(2)),
            h('td', { class: 'pd-num' }, Number(plan.remaining || 0).toFixed(2)),
            h('td', {}, h('span', { class: amortStatusTag(plan.status) }, plan.status)),
            h('td', { class: 'pd-actions' }, [
              linkButton('编辑', () => editPlan(plan)),
              linkButton('删除', () => askConfirm('plan:' + plan.id, '删除摊销计划「' + plan.name + '」？已摊过的计划要先撤销摊销记录。'), !writable(), true),
            ]),
          ]))),
        ]))
      }

      const planForm = () => h('section', { class: 'pd-card' }, [
        h('header', { class: 'pd-card-head' }, [
          h('h2', {}, editingPlanId.value ? '编辑摊销计划' : '新增摊销计划'),
          editingPlanId.value ? h('span', { class: 'pd-tag pd-tag-info' }, '编辑中') : null,
        ]),
        h('div', { class: 'pd-section' }, [
          h('h3', { class: 'pd-section-title' }, '基本信息'),
          h('div', { class: 'pd-form-grid pd-form-grid-5' }, [
            formItem('计划名称', input('摊销计划名称', planDraft.value.name,
              value => patchPlan({ name: value }), { attrs: { placeholder: '如 软件使用费' } })),
            formItem('摊销总额', input('摊销总额', planDraft.value.total_amount,
              value => patchPlan({ total_amount: value }),
              { attrs: { placeholder: '如 3600', inputmode: 'decimal' } })),
            formItem('摊销期数', input('摊销期数', planDraft.value.period_count,
              // 存原文不转数字：转成 Number 之后清空输入框会弹回 1，
              // 想改期数就得先删再打，反而别扭。校验在后端做。
              value => patchPlan({ period_count: value }),
              { attrs: { type: 'number', min: 1, max: 120, inputmode: 'numeric' } }),
            '尾差补到最后一期。'),
            formItem('起始年月', h('input', {
              type: 'month', value: planDraft.value.start_label,
              'aria-label': '摊销起始年月', disabled: busy.value,
              onInput: event => patchPlan({ start_label: event.target.value }),
            }), '首期在起始月，每月一期。'),
            formItem('凭证日期', h('input', {
              type: 'number', min: 1, max: 31, value: planDraft.value.day_of_month,
              'aria-label': '摊销凭证日期', disabled: busy.value,
              onInput: event => patchPlan({ day_of_month: Number(event.target.value) || 1 }),
            }), '没有这一天就记月末。'),
          ]),
        ]),
        h('div', { class: 'pd-section' }, [
          h('h3', { class: 'pd-section-title' }, '分录'),
          h('div', { class: 'pd-form-grid pd-form-grid-3' }, [
            formItem('借方科目', subjectPicker('amort:debit', planDraft.value.debit_code,
              code => patchPlan({ debit_code: code }), '摊销借方科目'),
            '当期摊销计入的费用科目，如 5602 管理费用。'),
            formItem('贷方科目', subjectPicker('amort:credit', planDraft.value.credit_code,
              code => patchPlan({ credit_code: code }), '摊销贷方科目'),
            '被摊销掉的资产科目，如 1801 长期待摊费用。'),
            formItem('摘要', input('摊销摘要', planDraft.value.summary,
              value => patchPlan({ summary: value }),
              { attrs: { placeholder: '留空自动写「月份 + 计划名」' } }),
            '可以用 {本月区间}、{上月区间} 这样的变量，按摊销月份算。'),
          ]),
        ]),
        h('footer', { class: 'pd-card-foot' }, [
          h('label', { class: 'pd-check' }, [
            h('input', {
              type: 'checkbox', checked: planDraft.value.enabled,
              'aria-label': '启用这条摊销计划', disabled: busy.value,
              onChange: event => patchPlan({ enabled: event.target.checked }),
            }),
            ' 启用这条摊销计划',
          ]),
          h('div', { class: 'pd-card-actions' }, [
            editingPlanId.value ? button('取消编辑', resetPlan) : null,
            button(editingPlanId.value ? '保存修改' : '添加计划', savePlan, !writable(), true),
          ]),
        ]),
      ])

      const amortPickPane = () => h('section', { class: 'pd-card' }, [
        h('header', { class: 'pd-card-head' }, [
          h('h2', {}, '选择月份与计划'),
          h('div', { class: 'pd-toolbar' }, [
            monthPicker(),
            h('span', { class: 'pd-grow' }),
            button('试算', doAmortPreview, !bookId.value),
            button('按选中计划摊销', doAmortRun, !writable() || !bookId.value, true),
          ]),
        ]),
        h('div', { class: 'pd-section' }, [
          h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['选', '计划', '期数', '本期金额', '凭证日期', '状态']
              .map(title => h('th', { scope: 'col', class: title === '本期金额' ? 'pd-num' : undefined }, title)))),
            h('tbody', {}, plans.value.length ? plans.value.map(plan => {
              const hit = amortPeriodAmount(plan, year.value, month.value)
              const state = amortMonthState(plan, amortRuns.value, year.value, month.value)
              return h('tr', { key: plan.id, class: state === '待摊销' ? '' : 'pd-off' }, [
                h('td', {}, h('input', {
                  type: 'checkbox', checked: Boolean(amortPicked.value[plan.id]),
                  // 只有「这个月该摊这一期」才能勾：已摊过的重复勾了也摊不动，
                  // 结账封住的月份写不进凭证。
                  disabled: busy.value || state !== '待摊销',
                  'aria-label': '选择 ' + plan.name,
                  onChange: event => { amortPicked.value = { ...amortPicked.value, [plan.id]: event.target.checked } },
                })),
                h('td', {}, h('span', { class: 'pd-strong' }, plan.name)),
                h('td', {}, plan.period_count + ' 期'),
                h('td', { class: 'pd-num' }, hit ? Number(hit.amount || 0).toFixed(2) : '—'),
                h('td', {}, plan.day_of_month + ' 号'),
                h('td', {}, h('span', {
                  class: state === '待摊销' ? 'pd-tag pd-tag-success' : 'pd-tag pd-tag-info',
                }, state)),
              ])
            }) : [h('tr', { key: 'empty' }, h('td', { colspan: 6 }, '这个账套还没有摊销计划，先到「摊销计划」添加。'))]),
          ])),
          h('p', { class: 'pd-hint' },
            '不勾选时，把这个月到期的计划都摊一遍。同一条计划同一期只摊一次，重复点不会多摊。'),
        ]),
      ])

      const amortPreviewPane = () => {
        const data = amortPreview.value
        if (!data) return null
        const rows = data.plans || []
        const warnings = rows.flatMap(row => (row.warnings || []).map(item => row.name + '：' + item))
        return h('div', { class: 'pd-result', 'data-testid': 'pd-amort-preview' }, [
          h('h3', {}, '试算结果（' + data.year + '年' + data.month + '月）'),
          data.problems?.length ? h('ul', { class: 'pd-err' }, data.problems.map((item, i) => h('li', { key: i }, item))) : null,
          warnings.length ? h('ul', { class: 'pd-var-warn pd-warn-list' },
            warnings.map((item, i) => h('li', { key: i }, item))) : null,
          rows.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['计划', '期次', '凭证日期', '摊销金额', '分录']
              .map(title => h('th', { scope: 'col', class: title === '摊销金额' ? 'pd-num' : undefined }, title)))),
            h('tbody', {}, rows.map(row => h('tr', { key: row.plan_id }, [
              h('td', {}, h('span', { class: 'pd-strong' }, row.name)),
              h('td', {}, '第 ' + row.index + ' 期'),
              h('td', {}, row.voucher_date),
              h('td', { class: 'pd-num' }, Number(row.amount || 0).toFixed(2)),
              h('td', {}, h('div', {}, (row.entries || []).map(entry => h('div', {
                key: entry.direction + '|' + (entry.code || ''),
                class: 'pd-entry-line',
              }, h('span', { class: 'pd-dir' }, entry.direction === 'DEBIT' ? '借' : '贷'),
                ' ', entry.code || '',
                ' ', h('span', { class: 'pd-num' }, Number(entry.amount).toFixed(2)),
                entry.summary
                  ? h('span', { class: 'pd-summary-text', title: entry.summary }, '（' + entry.summary + '）')
                  : null)))),
            ]))),
          ])) : h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '这个月没有要摊的期数'),
            h('p', { class: 'pd-hint' }, '没有到期的摊销期数，或这一期已经摊过了。'),
          ]),
          data.skipped?.length ? h('details', { class: 'pd-skip' }, [
            h('summary', {}, '跳过 ' + data.skipped.length + ' 条'),
            h('ul', {}, data.skipped.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
        ])
      }

      const amortResultPane = () => {
        const data = amortResult.value
        if (!data) return null
        return h('div', { class: 'pd-result', 'data-testid': 'pd-amort-result' }, [
          h('h3', {}, '摊销结果'),
          data.created?.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
            h('thead', {}, h('tr', {}, ['计划', '凭证号', '凭证日期', '金额']
              .map(title => h('th', { scope: 'col', class: title === '金额' ? 'pd-num' : undefined }, title)))),
            h('tbody', {}, data.created.map(item => h('tr', { key: item.voucher_id || item.name }, [
              h('td', {}, h('span', { class: 'pd-strong' }, item.name)),
              h('td', {}, item.voucher_no || '—'),
              h('td', {}, item.voucher_date),
              h('td', { class: 'pd-num' }, Number(item.amount).toFixed(2)),
            ]))),
          ])) : h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '这次没有生成新凭证'),
            h('p', { class: 'pd-hint' }, '这个月没有到期的摊销期数，或这些期数已经摊过了。'),
          ]),
          data.failed?.length ? h('div', { class: 'pd-err' }, [
            h('p', {}, data.failed.length + ' 条没有摊上：'),
            h('ul', {}, data.failed.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
          data.skipped?.length ? h('details', { class: 'pd-skip' }, [
            h('summary', {}, '跳过 ' + data.skipped.length + ' 条'),
            h('ul', {}, data.skipped.map((item, i) => h('li', { key: i }, item.name + '：' + item.reason))),
          ]) : null,
        ])
      }

      const amortRunsPane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-amort-runs' }, [
        visibleAmortRuns.value.length ? h('div', { class: 'pd-table-wrap' }, h('table', { class: 'pd-table' }, [
          h('thead', {}, h('tr', {}, ['月份', '计划', '凭证号', '凭证日期', '金额', '触发方式', '操作']
            .map(title => h('th', { scope: 'col', class: title === '金额' ? 'pd-num' : undefined }, title)))),
          h('tbody', {}, visibleAmortRuns.value.map(row => h('tr', { key: row.id }, [
            h('td', {}, row.period_label),
            h('td', {}, h('span', { class: 'pd-strong' }, planName(row.plan_id))),
            h('td', {}, row.voucher_no || '—'),
            h('td', {}, row.voucher_date),
            h('td', { class: 'pd-num' }, Number(row.amount || 0).toFixed(2)),
            h('td', {}, ({ catchup: '结账补记', scheduled: '定时任务', manual: '手动执行' })[row.trigger] || row.trigger),
            h('td', { class: 'pd-actions' }, linkButton('撤销记录', () => askConfirm('amortrun:' + row.id,
              '撤销「' + row.period_label + ' ' + planName(row.plan_id) + '」的摊销记录？凭证 ' + (row.voucher_no || '') + ' 不会被删除。'), !writable())),
          ]))),
        ])) : h('div', { class: 'pd-empty' }, [
          h('p', { class: 'pd-empty-title' },
            currentYear.value ? currentYear.value + ' 年还没有摊销记录' : '还没有摊销记录'),
          h('p', { class: 'pd-hint' }, '摊销之后，这里会列出每条计划每一期是否摊过。撤销只删除这条记录，凭证本身仍在，需要请到凭证页自行处理。'),
        ]),
      ])

      const amortPane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-amort' }, [
        amortPlanTable(),
        planForm(),
      ])

      const amortExecutePane = () => h('section', { class: 'pd-pane', 'data-testid': 'pd-amort-execute' }, [
        amortPickPane(),
        amortPreviewPane(),
        amortResultPane(),
      ])

      return () => h('section', { class: 'pd-root', 'data-testid': 'periodic' }, [
        // 页首不再重复「周期记账」四个字：侧栏和顶栏的模块条已经把页面名说清楚了。
        // 只读账套的标记跟着页签那一行，不单独占一行。
        h('div', { class: 'pd-topbar' }, [tabBar(), readOnlyTag()]),
        message.value
          ? h('p', { role: 'alert', class: 'pd-msg' + (messageBad.value ? ' pd-msg-bad' : '') }, message.value)
          : null,
        confirmBar(),
        !bookId.value
          // 顶栏还没选账（账套全被归档、或者刚登录）：这时候铺一张空规则表
          // 会让人以为「这本账没有规则」，而不是「还没有账」。
          ? h('div', { class: 'pd-empty' }, [
            h('p', { class: 'pd-empty-title' }, '先在顶栏选择一本账'),
            h('p', { class: 'pd-hint' }, '周期规则与摊销计划都是按账套配的。'),
          ])
          : tab.value === 'rules' ? rulesPane()
            : tab.value === 'execute' ? executePane()
            : tab.value === 'amort' ? amortPane()
            : tab.value === 'amort-execute' ? amortExecutePane()
            : tab.value === 'amort-runs' ? amortRunsPane()
            : runsPane(),
      ])
    },
  }
}
