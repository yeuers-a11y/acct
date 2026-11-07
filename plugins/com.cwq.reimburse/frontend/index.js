const CONFIG_TABLE = 'plugin_f869d8c6ad46_sheetmap'
const MARK = 'cwq_reimburse'
const TABS = [
  { key: 'dispatch', label: '识别与分发' },
  { key: 'preview', label: '预览与记账' },
  { key: 'rules', label: '科目规则' },
  { key: 'sheetmap', label: '表页与账套' },
]

// ─────────────────────────────────────────────────────────────────────────
// 纯函数：规则标识、覆盖读写、科目存在性。
// 导出出来是为了能单测 —— 覆盖是按「哪条规则」存的，标识算错就串账。
// ─────────────────────────────────────────────────────────────────────────

/** 与后端 _norm 对齐：全角转半角、去空格、转小写。 */
export function normTerm(value) {
  return String(value === null || value === undefined ? '' : value)
    .replace(/[\r\n]/g, ' ')
    .trim()
    .replace(/[\u3000]/g, '')
    .replace(/[\uFF01-\uFF5E]/g, ch => String.fromCharCode(ch.charCodeAt(0) - 0xFEE0))
    .replace(/ /g, '')
    .toLowerCase()
}

/** 规则的关键词分组（去重、归一化），与后端 _rule_terms 一致。 */
export function ruleTerms(rule) {
  const pick = raw => {
    const list = Array.isArray(raw) ? raw : (raw === null || raw === undefined ? [] : [raw])
    const out = []
    for (const item of list) {
      const value = normTerm(item)
      if (value && !out.includes(value)) out.push(value)
    }
    return out
  }
  return { all: pick(rule && rule.all), any: pick(rule && rule.any), not: pick(rule && rule.not) }
}

/**
 * 规则的稳定标识：关键词组合。
 * 覆盖按它存，不按行号存 —— 用户在前面插一条规则，按行号存的覆盖就全错位了。
 * 关键词改了就是另一条规则，旧覆盖自然作废。
 */
export function ruleKey(rule) {
  const { all, any, not } = ruleTerms(rule)
  return all.join('+') + '|' + any.join('+') + '|' + not.join('+')
}

/** 这条规则在某本账上生效的科目编码：账套覆盖优先，其次共用规则。 */
export function effectiveCode(rule, override) {
  const own = override && override.subject_codes ? override.subject_codes[ruleKey(rule)] : ''
  if (own) return own
  return (rule && rule.code) || ''
}

/** 写入/清除一条账套覆盖；留空表示沿用共用规则。 */
export function withOverrideCode(override, key, code) {
  const next = { ...(override || {}) }
  const codes = { ...(next.subject_codes || {}) }
  if (code) codes[key] = code
  else delete codes[key]
  if (Object.keys(codes).length) next.subject_codes = codes
  else delete next.subject_codes
  return next
}

/** 本账套里没有的科目编码：共用规则里的编码未必每本账都一模一样。 */
export function missingSubjectCodes(chart, codes) {
  const have = new Set((chart || []).map(item => item.code))
  return (codes || []).filter(code => code && !have.has(code))
}

export default function createReimburse(host) {
  const h = host.h
  const text = value => (value === null || value === undefined ? '' : String(value))

  return {
    name: 'ReimburseVoucher',
    setup() {
      const tab = host.ref('dispatch')
      const books = host.ref([])
      // 科目规则：一份共用的，个别账套再单独覆盖。
      // 共用的那份放全局表（key=rules），覆盖跟它存在一起，一次保存。
      const config = host.ref(null)
      const configVersion = host.ref(0)
      // 规则页当前在编辑哪本账：'shared' = 全部账套共用，否则是账套 id。
      const ruleScope = host.ref('shared')
      // 共用规则里挑科目时，候选来自哪本账的科目表。
      const refBook = host.ref(null)
      // 科目表按账套缓存：一次分发会同时命中多本账，预览时每本账的
      // subject_id 都要用自己那张表换算编码，不能共用当前打开的那一本。
      const subjectsByBook = host.ref({})
      const keywordFilter = host.ref('')
      const sheetRules = host.ref([])
      const newKeyword = host.ref('')
      const newBook = host.ref('')
      const file = host.ref(null)
      const analysis = host.ref(null)
      const picked = host.ref({})
      const voucherDate = host.ref('')
      const batches = host.ref({})
      const openBook = host.ref(null)
      const drafts = host.ref([])
      const busy = host.ref(false)
      const message = host.ref('')
      const messageKind = host.ref('info')
      const dirty = host.ref(false)

      // 规则存在全局表里，宿主 SDK 不把用户身份交给插件，前端无法预判是否管理员，
      // 所以这里不预先置灰；非管理员点保存会收到后端 403「全局配置写入需要管理员」。
      const canWrite = () => true
      const subjectsOf = bookId => subjectsByBook.value[bookId] || []
      const bookById = bookId => books.value.find(book => book.id === bookId)
      const bookLabel = book => book
        ? book.name + (book.company_name ? '（' + book.company_name + '）' : '')
        : '（未选择账套）'

      const notice = (value, kind) => {
        message.value = value
        messageKind.value = kind || 'info'
      }

      const errorText = error => {
        const detail = error?.response?.data?.detail
        if (typeof detail === 'string') return detail
        if (detail?.problems?.length) return detail.message + '：' + detail.problems.slice(0, 3).join('；')
        return detail?.message || '操作失败，请检查插件授权与账套权限'
      }
      async function act(work) {
        if (busy.value) return
        busy.value = true
        message.value = ''
        try {
          await work()
        } catch (error) {
          notice(errorText(error), 'error')
        } finally {
          busy.value = false
        }
      }
      const editing = () => {
        const batch = batches.value[openBook.value]
        return batch && !['SUBMITTED', 'CANCELLED'].includes(batch.status)
      }
      const pendingOf = entry => Boolean(entry.aux_ref && entry.aux_ref[MARK] && entry.aux_ref[MARK].pending)
      const clearPending = entry => {
        if (entry.aux_ref && entry.aux_ref[MARK]) entry.aux_ref[MARK].pending = false
      }
      const reasonOf = entry => (entry.aux_ref?.[MARK]?.reasons || []).join('；')
      const entryTotal = entries => entries.filter(e => e.direction === 'DEBIT')
        .reduce((sum, e) => sum + Number(e.amount || 0), 0)
      const creditTotal = entries => entries.filter(e => e.direction === 'CREDIT')
        .reduce((sum, e) => sum + Number(e.amount || 0), 0)

      async function loadChart(bookId) {
        if (!bookId) return []
        if (subjectsByBook.value[bookId]) return subjectsByBook.value[bookId]
        const list = (await host.api.get('/chart', { book_id: bookId }))
          .filter(subject => subject.active && subject.is_leaf)
        subjectsByBook.value = { ...subjectsByBook.value, [bookId]: list }
        return list
      }
      // 预览页用当前打开的那本账的科目表；规则页用正在编辑的那本账的。
      const chartBook = () => books.value.find(book => book.id === host.bookId())
        || books.value.find(book => book.can_write)
        || books.value[0]
      async function loadBooks() {
        books.value = await host.services.books()
        const book = chartBook()
        if (!book) return
        const data = await host.api.get('/rules')
        config.value = data.config
        configVersion.value = data.config_version
        sheetRules.value = JSON.parse(JSON.stringify(data.sheetmap.rules || []))
        voucherDate.value = voucherDate.value || text(data.config.default_date)
        refBook.value = refBook.value || book.id
        await loadChart(book.id)
      }
      async function saveRules() {
        const saved = await host.api.post('/rules', { config: config.value })
        configVersion.value = saved.version
        config.value = saved.value
        notice('科目规则已保存；已有预览需要重新解析并确认', 'ok')
      }

      async function saveSheetmap() {
        const saved = await host.api.post('/sheetmap', { rules: sheetRules.value })
        sheetRules.value = saved.sheetmap.rules
        notice('表页映射已保存（' + saved.count + ' 条），重新识别后生效', 'ok')
      }
      function addSheetRule() {
        const keyword = newKeyword.value.trim()
        const book = newBook.value
        if (!keyword || !book) {
          notice('请填写表页关键词并选择账套', 'error')
          return
        }
        if (sheetRules.value.some(rule => rule.keyword === keyword)) {
          notice('这个关键词已经配过了', 'error')
          return
        }
        sheetRules.value = [...sheetRules.value, { keyword, book, enabled: true }]
        newKeyword.value = ''
      }
      function dropSheetRule(index) {
        sheetRules.value = sheetRules.value.filter((_rule, i) => i !== index)
      }

      async function analyze() {
        if (!file.value) {
          notice('请先选择报销明细工作簿', 'error')
          return
        }
        const result = await host.api.upload('/analyze', [file.value], {})
        analysis.value = result
        const next = {}
        result.sheets.forEach(sheet => {
          if (sheet.status === 'matched' && sheet.can_write) next[sheet.name] = true
        })
        picked.value = next
        const matched = result.sheets.filter(s => s.status === 'matched').length
        const unmatched = result.sheets.filter(s => s.status === 'unmatched')
        const readonly = result.sheets.filter(s => s.status === 'matched' && !s.can_write)
        let summary = '识别完成：' + matched + ' 个表页可生成凭证'
        if (unmatched.length) {
          summary += '；' + unmatched.length + ' 个表页没匹配到账套，请到「表页与账套」补关键词后重新识别'
        }
        if (readonly.length) {
          summary += '；' + readonly.length + ' 个表页对应的账套是只读，不能记账'
        }
        notice(summary, unmatched.length || readonly.length ? 'warn' : 'ok')
      }
      function grouped() {
        const groups = {}
        analysis.value.sheets.forEach(sheet => {
          if (!picked.value[sheet.name] || sheet.status !== 'matched') return
          if (!groups[sheet.book_id]) groups[sheet.book_id] = []
          groups[sheet.book_id].push(sheet.name)
        })
        return groups
      }
      async function dispatch() {
        if (!voucherDate.value) {
          notice('请先填写本次统一的凭证日期', 'error')
          return
        }
        const groups = grouped()
        if (!Object.keys(groups).length) {
          notice('请至少勾选一个表页', 'error')
          return
        }
        const done = []
        for (const bookId of Object.keys(groups)) {
          const book = books.value.find(item => item.id === Number(bookId))
          const batch = await host.services.imports.upload(Number(bookId), [file.value])
          if (['SUBMITTED', 'CANCELLED'].includes(batch.status)) {
            notice('「' + book.name + '」已有' + batch.status + '的批次，未重复解析', 'warn')
            continue
          }
          const parsed = await host.api.post('/parse/' + batch.id, {
            revision: batch.revision,
            sheets: groups[bookId],
            voucher_date: voucherDate.value,
          })
          batches.value = { ...batches.value, [bookId]: parsed }
          done.push(book.name)
        }
        if (done.length) {
          notice('已为 ' + done.join('、') + ' 生成预览', 'ok')
        }
      }
      async function refresh(key) {
        const current = batches.value[key]
        const batch = await host.services.imports.read(current.id)
        batches.value = { ...batches.value, [key]: batch }
        showDraft()
        return batch
      }
      function showDraft() {
        const batch = batches.value[openBook.value]
        drafts.value = batch ? JSON.parse(JSON.stringify(batch.preview || [])) : []
        dirty.value = false
      }
      const bookNameOf = bookId => books.value.find(book => book.id === bookId)?.name || ('账套 ' + bookId)
      async function open(bookId) {
        openBook.value = bookId
        await loadChart(bookId)
        return refresh(bookId)
      }
      async function saveDraft() {
        const batch = await host.services.imports.edit(batches.value[openBook.value].id,
          batches.value[openBook.value].revision, drafts.value)
        batches.value = { ...batches.value, [openBook.value]: batch }
        showDraft()
        notice('预览已保存', 'ok')
      }
      async function confirmBatch() {
        const current = batches.value[openBook.value]
        const batch = await host.services.imports.confirm(current.id, current.revision)
        batches.value = { ...batches.value, [openBook.value]: batch }
        showDraft()
        notice('已确认，可以记账', 'ok')
      }
      async function submitBatch() {
        const current = batches.value[openBook.value]
        const batch = await host.services.imports.submit(current.id, current.revision)
        batches.value = { ...batches.value, [openBook.value]: batch }
        showDraft()
        notice('已生成凭证：' + (batch.result || []).map(item => item.voucher_no).join('、'), 'ok')
      }
      async function cancelBatch() {
        const current = batches.value[openBook.value]
        const batch = await host.services.imports.cancel(current.id, current.revision)
        batches.value = { ...batches.value, [openBook.value]: batch }
        showDraft()
      }

      host.onMounted(() => act(loadBooks))

      // ------------------------------------------------------------- 控件
      const button = (label, handler, disabled, variant) => h('button', {
        type: 'button',
        class: 'rb-btn' + (variant ? ' rb-' + variant : ''),
        disabled: busy.value || Boolean(disabled),
        onClick: () => act(handler),
      }, label)
      const linkButton = (label, handler, disabled, variant) => h('button', {
        type: 'button',
        class: 'rb-link' + (variant ? ' rb-' + variant : ''),
        disabled: busy.value || Boolean(disabled),
        onClick: () => act(handler),
      }, label)
      const textInput = (label, value, onChange, options = {}) => h('input', Object.assign({
        type: 'text',
        value,
        'aria-label': label,
        disabled: busy.value || Boolean(options.locked),
        onInput: event => onChange(event.target.value),
      }, options.attrs || {}))
      // 原生 <select> 自己画不出宿主那种下拉框，套一层 .rb-select 用 ::after
      // 画箭头：不用内联 SVG，也就不跟 CSP 打架。
      const select = (label, value, options, onChange) => h('label', { class: 'rb-select' }, [
        h('select', {
          value,
          'aria-label': label,
          disabled: busy.value || Boolean(options.locked),
          onChange: event => onChange(event.target.value),
        }, options.items),
        h('span', { class: 'rb-select-arrow', 'aria-hidden': 'true' }),
      ])

      // 科目选择器。原生 <select> 到了几十个科目就只能拖着滚动条找，改为可输入
      // 的组合框：打字按编码或名称过滤，点选项选上；直接敲完整编码或
      // 「编码 名称」失焦也能认。
      //
      // 同一时刻只展开一个，所以「当前开着哪个」只需要一份状态；key 区分是
      // 科目规则那屏里的哪一个，不给每个选择器都挂 ref —— 那一屏能有几十行。
      //
      // 科目表由调用方传入而不是在这里取：预览页用的是**当前打开**的那本账，
      // 规则页用的是**正在编辑**的那本账，两者在多账套场景下不是同一张表。
      const subjectOpen = host.ref(null)   // { key, onChange } 或 null
      const subjectKeyword = host.ref('')
      const labelOf = (list, code) => {
        const found = (list || []).find(subject => subject.code === code)
        return found ? found.code + ' ' + found.name : (code || '')
      }
      // 延迟一拍再收：选项的 click 在 mousedown 之后触发，立刻关会把那一下
      // 点击连同它要选的科目一起丢掉。
      function settleSubject(key, onChange, list) {
        setTimeout(() => {
          if (!subjectOpen.value || subjectOpen.value.key !== key) return
          const typed = subjectKeyword.value.trim()
          subjectOpen.value = null
          subjectKeyword.value = ''
          if (!typed) return
          const exact = (list || []).find(subject =>
            subject.code === typed
            || (subject.code + ' ' + subject.name) === typed
            || subject.code === typed.split(/\s+/)[0])
          if (exact) onChange(exact.code)
        }, 120)
      }
      // tone: 'missing' = 这本账没有这个科目（红框）；'empty' = 还没配（虚线框）
      const subjectField = (key, code, onChange, locked, label, list, tone) => {
        const items = list || []
        const opened = () => Boolean(subjectOpen.value && subjectOpen.value.key === key)
        const matches = () => {
          const needle = subjectKeyword.value.trim().toLowerCase()
          if (!needle) return items
          return items.filter(subject =>
            subject.code.toLowerCase().includes(needle)
            || String(subject.name || '').toLowerCase().includes(needle))
        }
        const toneClass = tone === 'missing' ? ' rb-invalid' : tone === 'empty' ? ' rb-empty' : ''
        return h('div', { class: 'rb-picker' + toneClass }, [
          h('input', {
            type: 'text',
            class: 'rb-subject',
            value: opened() ? subjectKeyword.value : labelOf(items, code),
            placeholder: '搜科目编码或名称',
            'aria-label': label,
            disabled: busy.value || Boolean(locked),
            onFocus: () => { subjectOpen.value = { key, onChange }; subjectKeyword.value = '' },
            onInput: event => {
              subjectOpen.value = { key, onChange }
              subjectKeyword.value = event.target.value
            },
            onBlur: () => settleSubject(key, onChange, items),
          }),
          opened() ? h('div', {
            class: 'rb-subject-menu',
            // 阻止默认行为才点得到选项：否则指针按下的一瞬间输入框先失焦，
            // 下拉被关掉，第一下点击永远选不中。
            onMousedown: event => event.preventDefault(),
          }, [matches().map(subject => h('button', {
            key: subject.code, type: 'button', class: 'rb-subject-opt',
            onClick: () => {
              onChange(subject.code)
              subjectOpen.value = null
              subjectKeyword.value = ''
            },
          }, subject.code + ' ' + subject.name))]) : null,
        ])
      }

      // -------------------------------------------------- 规则范围（共用/单账）
      const scopeIsShared = () => ruleScope.value === 'shared'
      const scopeBookId = () => (scopeIsShared() ? null : Number(ruleScope.value))
      const scopeOverrides = () => {
        const bookId = scopeBookId()
        if (!bookId) return null
        return (config.value?.book_overrides || {})[String(bookId)] || null
      }
      // 覆盖优先、其次共用规则 —— 界面上显示的就是这个值。
      const scopeCode = field => {
        const own = scopeOverrides()
        const value = own ? text(own[field]) : ''
        return value || text(config.value ? config.value[field] : '')
      }
      const writeScopeCode = (field, value) => {
        if (scopeIsShared()) {
          config.value[field] = value
          return
        }
        const bookId = String(scopeBookId())
        const overrides = { ...(config.value.book_overrides || {}) }
        const own = { ...(overrides[bookId] || {}) }
        if (value) own[field] = value
        else delete own[field]
        if (Object.keys(own).length) overrides[bookId] = own
        else delete overrides[bookId]
        config.value.book_overrides = overrides
      }
      const ruleCode = rule => scopeIsShared()
        ? text(rule.code)
        : effectiveCode(rule, scopeOverrides())
      const writeRuleCode = (rule, code) => {
        if (scopeIsShared()) {
          rule.code = code
          return
        }
        const bookId = String(scopeBookId())
        const overrides = { ...(config.value.book_overrides || {}) }
        const own = withOverrideCode(overrides[bookId], ruleKey(rule), code)
        if (Object.keys(own).length) overrides[bookId] = own
        else delete overrides[bookId]
        config.value.book_overrides = overrides
      }
      // 候选科目表：共用时取「参考账套」那本，单账时取该账套自己的。
      const chartForScope = () => {
        const bookId = scopeIsShared() ? refBook.value : scopeBookId()
        return subjectsOf(bookId)
      }
      const scopeChartBook = () => scopeIsShared() ? refBook.value : scopeBookId()

      // 标签栏要**每次渲染都重画**：vnode 只建一次的话，选中态会被冻在
      // 第一次那一项上 —— 切了标签，界面上还是原来那个高亮。
      const tabBar = () => h('nav', { class: 'rb-tabs', 'data-testid': 'rb-tabs' }, TABS.map(item =>
        h('button', {
          key: item.key,
          type: 'button',
          class: 'rb-tab' + (tab.value === item.key ? ' on' : ''),
          disabled: busy.value,
          onClick: () => { tab.value = item.key },
        }, item.label)))

      // ------------------------------------------------------- 识别与分发
      const sheetRow = sheet => {
        const labels = {
          matched: '已关联', unmatched: '未关联账套', skipped: '跳过', empty: '无金额',
        }
        const canPick = sheet.status === 'matched' && sheet.can_write
        return h('tr', { key: sheet.name, class: 'rb-' + sheet.status }, [
          h('td', { class: 'rb-td-check' }, h('input', {
            type: 'checkbox',
            checked: Boolean(picked.value[sheet.name]),
            disabled: busy.value || !canPick,
            'aria-label': '选择 ' + sheet.name,
            onChange: event => picked.value = { ...picked.value, [sheet.name]: event.target.checked },
          })),
          h('td', {}, sheet.name),
          h('td', {}, text(sheet.title)),
          h('td', {}, sheet.layout === 'packed' ? '摘要型' : sheet.layout === 'item' ? '明细型' : '—'),
          h('td', { class: 'rb-td-num' }, sheet.status === 'ready' || sheet.status === 'matched'
            ? sheet.count + ' 条 / ' + sheet.total : '—'),
          h('td', {}, sheet.book_name || '—'),
          h('td', {}, h('span', { class: 'rb-tag rb-' + sheet.status },
            (labels[sheet.status] || sheet.status) + (sheet.reason ? '：' + sheet.reason : ''))),
        ])
      }
      const dispatchPane = () => {
        const rows = analysis.value ? analysis.value.sheets : []
        const warnings = rows.flatMap(sheet => (sheet.warnings || []).map(w => ({
          sheet: sheet.name, line: w.line, text: w.text, message: w.message,
        })))
        return h('section', { class: 'rb-pane', 'data-testid': 'rb-dispatch' }, [
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '第 1 步 · 选择工作簿'),
              h('span', { class: 'rb-card-hint' }, '不用选目标账套：每个表页按「表页与账套」里的关键词自动归账套'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('p', { class: 'rb-hint' },
                '支持「品名/金额/备注」和「日期/摘要/合计」两种表头，隐藏表页、没有金额的表页和系统表页会自动跳过。'),
              h('div', { class: 'rb-row' }, [
                h('label', { class: 'rb-file' }, [
                  h('input', {
                    type: 'file',
                    accept: '.xlsx',
                    'aria-label': '报销明细工作簿',
                    disabled: busy.value,
                    onChange: event => { file.value = event.target.files[0] || null },
                  }),
                  h('span', { class: 'rb-file-name' }, file.value ? file.value.name : '选择工作簿'),
                ]),
                button('识别工作簿', analyze, !file.value, 'primary'),
              ]),
            ]),
          ]),
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '第 2 步 · 统一凭证日期'),
              h('span', { class: 'rb-card-hint' }, '本次生成的所有凭证都用这个日期'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('div', { class: 'rb-row' }, [
                h('label', { class: 'rb-field' }, ['凭证日期 ',
                  h('input', {
                    type: 'date',
                    value: voucherDate.value,
                    'aria-label': '凭证日期',
                    disabled: busy.value,
                    onInput: event => { voucherDate.value = event.target.value },
                  })]),
              ]),
            ]),
          ]),
          rows.length ? h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '第 3 步 · 确认表页归属并分发'),
              h('span', { class: 'rb-card-hint' }, '勾选要生成凭证的表页'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('div', { class: 'rb-table-wrap' }, [
                h('table', { class: 'rb-table' }, [
                  h('thead', {}, h('tr', {}, ['选', '表页', '标题', '版式', '明细', '账套', '状态']
                    .map(title => h('th', { scope: 'col', class: title === '明细' ? 'rb-th-num' : '' },
                      title)))),
                  h('tbody', {}, rows.map(sheetRow)),
                ]),
              ]),
              warnings.length ? h('div', { class: 'rb-warn' }, [
                h('p', {}, '解析提示（不影响记账，请知悉）：'),
                h('ul', {}, warnings.slice(0, 30).map((item, index) => h('li', { key: index },
                  item.sheet + (item.line ? ' 第 ' + item.line + ' 行 ' : ' ') + item.message))),
              ]) : null,
              h('div', { class: 'rb-actions' }, [
                button('生成预览凭证', dispatch, !voucherDate.value || !file.value, 'primary'),
              ]),
            ]),
          ]) : null,
        ])
      }

      // --------------------------------------------------------- 预览与记账
      const entryTable = (voucher, voucherIndex) => h('div', { class: 'rb-voucher' }, [
        h('div', { class: 'rb-voucher-head' }, [
          h('span', { class: 'rb-voucher-title' }, '凭证 ' + (voucherIndex + 1)),
          h('span', { class: 'rb-voucher-meta' }, voucher.voucher_date + ' · ' + voucher.remark),
        ]),
        h('div', { class: 'rb-table-wrap' }, [
          h('table', { class: 'rb-table rb-entries' }, [
            h('thead', {}, h('tr', {}, ['方向', '摘要', '科目', '金额', '提示']
              .map(title => h('th', { scope: 'col' }, title)))),
            h('tbody', {}, (voucher.entries || []).map((entry, entryIndex) => {
              const locked = !editing()
              const chart = subjectsOf(openBook.value)
              const code = chart.find(subject => subject.id === entry.subject_id)
              return h('tr', {
                key: entryIndex,
                class: pendingOf(entry) ? 'rb-pending' : '',
              }, [
                h('td', {}, h('span', { class: 'rb-dir rb-' + entry.direction.toLowerCase() },
                  entry.direction === 'DEBIT' ? '借' : '贷')),
                h('td', {}, text(entry.summary)),
                h('td', {}, locked
                  ? text(code ? code.code + ' ' + code.name : entry.subject_id)
                  : subjectField('entry:' + voucherIndex + ':' + entryIndex,
                    code ? code.code : '',
                    picked => {
                      const pickedSubject = chart.find(s => s.code === picked)
                      entry.subject_id = pickedSubject ? pickedSubject.id : entry.subject_id
                      if (pickedSubject) clearPending(entry)
                      dirty.value = true
                    }, false,
                    '科目 ' + (voucherIndex + 1) + ' 行 ' + (entryIndex + 1), chart)),
                h('td', { class: 'rb-td-num' }, locked ? text(entry.amount) : h('input', {
                  type: 'text',
                  class: 'rb-amount',
                  value: entry.amount,
                  'aria-label': '金额 ' + (voucherIndex + 1) + ' 行 ' + (entryIndex + 1),
                  disabled: busy.value,
                  onInput: event => { entry.amount = event.target.value; dirty.value = true },
                })),
                h('td', { class: 'rb-td-hint' }, pendingOf(entry) ? '待确认：' + reasonOf(entry) : ''),
              ])
            })),
          ]),
        ]),
        h('p', { class: 'rb-hint rb-sum' }, '借方合计 ' + entryTotal(voucher.entries || []).toFixed(2)
          + '，贷方合计 ' + creditTotal(voucher.entries || []).toFixed(2)
          + '，差 ' + (entryTotal(voucher.entries || []) - creditTotal(voucher.entries || [])).toFixed(2)),
      ])
      const previewPane = () => {
        const list = Object.keys(batches.value).map(key => batches.value[key])
        if (!list.length) return h('section', { class: 'rb-pane' }, [
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-body' }, [
              h('p', { class: 'rb-empty' }, '还没有批次。先在「识别与分发」里生成预览。'),
            ]),
          ]),
        ])
        const current = batches.value[openBook.value]
        const warnings = (current?.configuration?.metas || []).flatMap(meta =>
          (meta.warnings || []).map(item => ({ sheet: meta.sheet, message: item.message })))
        return h('section', { class: 'rb-pane', 'data-testid': 'rb-preview' }, [
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '本次已生成的批次'),
              h('span', { class: 'rb-card-hint' }, '点批次切换账套'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('ul', { class: 'rb-batches' }, list.map(batch => h('li', { key: batch.id }, [
                button(bookNameOf(batch.book_id) + ' · ' + batch.status + ' · ' + batch.revision,
                  () => open(batch.book_id), false, batch.book_id === openBook.value ? 'on' : ''),
                ' ',
                linkButton('重新读取', () => refresh(batch.book_id)),
              ]))),
            ]),
          ]),
          current ? h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '批次 ' + current.id + ' · ' + current.status),
              h('span', { class: 'rb-card-hint' }, '修订 ' + current.revision
                + '，共 ' + (current.preview || []).length + ' 张凭证'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('ul', { class: 'rb-hint rb-list' }, (current.configuration?.metas || []).map(meta =>
                h('li', { key: meta.sheet }, meta.sheet + '：' + meta.count + ' 条借方、'
                  + meta.pending + ' 条待确认'
                  + (meta.defaulted ? '（其中 ' + meta.defaulted + ' 条走了'
                    + (meta.fallback_mode === 'default' ? '默认科目' : '待确认科目') + '）' : '')))),
              warnings.length ? h('ul', { class: 'rb-warn rb-list' }, warnings.map((item, index) =>
                h('li', { key: index }, item.sheet + '：' + item.message))) : null,
              (current.validation_errors || []).length ? h('ul', { class: 'rb-warn rb-list' },
                current.validation_errors.map((item, index) => h('li', { key: index },
                  '第 ' + item.voucher + ' 张：' + item.message))) : null,
              drafts.value.map((voucher, index) => entryTable(voucher, index)),
              h('div', { class: 'rb-actions' }, [
                button('保存调整后的预览', saveDraft, !dirty.value || !editing()),
                button('确认当前预览', confirmBatch, dirty.value
                  || !['PREVIEW_READY', 'EDITING'].includes(current.status)
                  || (current.validation_errors || []).length > 0 || !editing(), 'primary'),
                button('整批记账', submitBatch, dirty.value || current.status !== 'CONFIRMED' || !editing()),
                linkButton('取消批次', cancelBatch, !editing(), 'danger'),
              ]),
              (current.result || []).length ? h('p', { class: 'rb-ok' },
                '已生成凭证：' + current.result.map(item => item.voucher_no).join('、')) : null,
            ]),
          ]) : null,
        ])
      }

      // ------------------------------------------------------------ 科目规则
      const visibleRules = () => {
        const needle = keywordFilter.value.trim()
        const rules = config.value?.subject_rules || []
        if (!needle) return rules.map((rule, index) => ({ rule, index }))
        return rules.map((rule, index) => ({ rule, index }))
          .filter(item => item.rule.all.join('+').includes(needle) || text(item.rule.note).includes(needle))
      }
      const rulesPane = () => {
        if (!config.value) return h('section', { class: 'rb-pane' }, [
          h('div', { class: 'rb-card' }, [h('div', { class: 'rb-card-body' }, [
            h('p', { class: 'rb-empty' }, '正在读取科目规则'),
          ])]),
        ])
        const mode = config.value.unmatched_mode || 'pending'
        const items = visibleRules()
        const blank = items.filter(item => !ruleCode(item.rule)).length
        const chart = chartForScope()
        const chartBookId = scopeChartBook()
        // 这本账里没有的共用科目：正是「少部分不一样」的地方，标出来。
        const missCodes = scopeIsShared()
          ? []
          : missingSubjectCodes(chart, items.map(item => ruleCode(item.rule)))
        return h('section', { class: 'rb-pane', 'data-testid': 'rb-rules' }, [
          h('div', { class: 'rb-toolbar' }, [
            select('规则范围', String(ruleScope.value), {
              items: [
                h('option', { value: 'shared', key: 'shared' }, '全部账套（共用规则）'),
                ...books.value.map(book => h('option', { value: String(book.id), key: book.id },
                  bookLabel(book))),
              ],
            }, value => {
              ruleScope.value = value
              const bookId = value === 'shared' ? refBook.value : Number(value)
              if (bookId) loadChart(bookId)
            }),
            scopeIsShared()
              ? select('候选科目取自', String(refBook.value || ''), {
                items: books.value.map(book => h('option', { value: String(book.id), key: book.id },
                  bookLabel(book))),
              }, value => {
                refBook.value = Number(value)
                loadChart(Number(value))
              })
              : null,
            h('span', { class: 'rb-spacer' }),
            button('保存科目规则', saveRules, !canWrite(), 'primary'),
          ]),
          h('p', { class: 'rb-hint' }, scopeIsShared()
            ? '共用规则对所有账套生效；少部分账套科目不一样时，切换到那本账单独设置即可。'
              + '候选科目取自《' + bookLabel(bookById(refBook.value)) + '》的科目表。'
            : '这里改的是《' + bookLabel(bookById(scopeBookId())) + '》专属的科目，'
              + '留空表示沿用共用规则；共用规则没动。'),
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '科目参数'),
              h('span', { class: 'rb-card-hint' }, scopeIsShared()
                ? '全部账套共用'
                : '仅《' + bookLabel(bookById(scopeBookId())) + '》生效，留空沿用共用'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('div', { class: 'rb-grid' }, [
                h('label', { class: 'rb-field' }, ['对方科目（贷方） ',
                  subjectField('counterparty', scopeCode('counterparty_code'),
                    value => writeScopeCode('counterparty_code', value), !canWrite(),
                    '对方科目', chart)]),
                mode === 'pending'
                  ? h('label', { class: 'rb-field' }, ['待确认科目 ',
                    subjectField('pending', scopeCode('pending_code'),
                      value => writeScopeCode('pending_code', value), !canWrite(),
                      '待确认科目', chart)])
                  : h('label', { class: 'rb-field' }, ['默认科目 ',
                    subjectField('default', scopeCode('default_code'),
                      value => writeScopeCode('default_code', value), !canWrite(),
                      '默认科目', chart)]),
              ]),
              h('p', { class: 'rb-hint' },
                '未命中的明细（既没匹配到关键词、或匹配到的规则还没填科目编码的行）按「凭证参数」里的选择，'
                + '进待确认科目或默认科目。'),
            ]),
          ]),
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '凭证参数'),
              h('span', { class: 'rb-card-hint' }, '全部账套共用'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('div', { class: 'rb-grid' }, [
                h('label', { class: 'rb-field' }, ['未命中的明细 ',
                  select('未命中的明细', mode, {
                    items: [
                      h('option', { value: 'pending' }, '进待确认科目，人工复核'),
                      h('option', { value: 'default' }, '直接记入默认科目'),
                    ],
                  }, value => { config.value.unmatched_mode = value })]),
                mode === 'default' ? h('label', { class: 'rb-field' }, [h('input', {
                  type: 'checkbox',
                  checked: config.value.default_mark_pending !== false,
                  disabled: busy.value || !canWrite(),
                  onChange: event => { config.value.default_mark_pending = event.target.checked },
                }), ' 落到默认科目后仍在预览中高亮']) : null,
                h('label', { class: 'rb-field' }, ['默认凭证日期 ',
                  h('input', {
                    type: 'date', value: text(config.value.default_date), 'aria-label': '默认凭证日期',
                    disabled: busy.value || !canWrite(),
                    onInput: event => { config.value.default_date = event.target.value },
                  })]),
                h('label', { class: 'rb-field' }, ['摘要模板 ',
                  textInput('摘要模板', text(config.value.remark_template),
                    value => { config.value.remark_template = value }, { locked: !canWrite() })]),
                h('label', { class: 'rb-field' }, ['附单据数 ',
                  textInput('附单据数', text(config.value.attachments),
                    value => { config.value.attachments = Number(value) || 0 }, { locked: !canWrite() })]),
                h('label', { class: 'rb-field' }, [h('input', {
                  type: 'checkbox', checked: Boolean(config.value.merge_same_subject),
                  disabled: busy.value || !canWrite(),
                  onChange: event => { config.value.merge_same_subject = event.target.checked },
                }), ' 同科目合并成一条分录']),
              ]),
              h('p', { class: 'rb-hint' },
                '摘要模板可用占位符：{sheet} 表页名、{title} 标题、{month} 月份。'),
            ]),
          ]),
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '关键词 → 科目'),
              h('span', { class: 'rb-card-hint' }, blank
                ? '还有 ' + blank + ' 条规则没有编码，它们会走待确认科目'
                : '所有规则都已配置编码'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('p', { class: 'rb-hint' },
                '多条关键词用「+」表示需同时命中，命中的词越长越优先。'),
              h('div', { class: 'rb-toolbar rb-toolbar-inset' }, [
                h('label', { class: 'rb-field' }, ['筛选 ',
                  h('input', {
                    type: 'text', value: keywordFilter.value, 'aria-label': '筛选关键词',
                    onInput: event => { keywordFilter.value = event.target.value },
                  })]),
                h('span', { class: 'rb-spacer' }),
                missCodes.length
                  ? h('span', { class: 'rb-tag rb-warn' }, '本账套没有 ' + missCodes.length + ' 个共用科目')
                  : null,
              ]),
              h('div', { class: 'rb-table-wrap' }, [
                h('table', { class: 'rb-table' }, [
                  h('thead', {}, h('tr', {}, ['关键词', '科目', '状态', '操作']
                    .map(title => h('th', { scope: 'col' }, title)))),
                  h('tbody', {}, items.map(({ rule, index }) => {
                    const code = ruleCode(rule)
                    const own = !scopeIsShared() && Boolean(scopeOverrides()
                      && scopeOverrides().subject_codes
                      && scopeOverrides().subject_codes[ruleKey(rule)])
                    const missing = !scopeIsShared() && code && !chart.some(item => item.code === code)
                    return h('tr', { key: index }, [
                      h('td', {}, [
                        h('span', { class: 'rb-keyword' },
                          rule.all.join('+') + (rule.not.length ? '（排除 ' + rule.not.join('、') + '）' : '')),
                        rule.note ? h('span', { class: 'rb-note' }, rule.note) : null,
                      ]),
                      h('td', {}, subjectField('rule:' + index, code,
                        value => writeRuleCode(rule, value), !canWrite(),
                        '科目 ' + (index + 1), chart, missing ? 'missing' : code ? '' : 'empty')),
                      h('td', {}, h('span', {
                        class: 'rb-tag ' + (missing ? 'rb-warn' : own ? 'rb-info' : code ? 'rb-ok' : 'rb-muted'),
                      }, missing ? '本账套没有此科目' : own ? '本账覆盖' : code ? '共用' : '未配置')),
                      h('td', {}, linkButton('删除', () => {
                        config.value.subject_rules.splice(index, 1)
                      }, false, 'danger')),
                    ])
                  })),
                ]),
              ]),
              h('div', { class: 'rb-row rb-row-add' }, [
                h('input', {
                  type: 'text', value: newKeyword.value, placeholder: '新关键词，如 布草',
                  'aria-label': '新关键词',
                  onInput: event => { newKeyword.value = event.target.value },
                }),
                button('新增规则', () => {
                  const keyword = newKeyword.value.trim()
                  if (!keyword) return
                  config.value.subject_rules.unshift({ all: [keyword], any: [], not: [], code: '', counterparty_code: '', note: '' })
                  newKeyword.value = ''
                }),
              ]),
            ]),
          ]),
        ])
      }

      // -------------------------------------------------------- 表页与账套
      const sheetmapPane = () => {
        const known = analysis.value?.books || books.value
        return h('section', { class: 'rb-pane', 'data-testid': 'rb-sheetmap' }, [
          h('div', { class: 'rb-card' }, [
            h('div', { class: 'rb-card-head' }, [
              h('span', { class: 'rb-card-title' }, '表页关键词 → 账套'),
              h('span', { class: 'rb-card-hint' }, '这份配置全账套共用，只有管理员能保存'),
            ]),
            h('div', { class: 'rb-card-body' }, [
              h('p', { class: 'rb-hint' },
                '表页名里包含这里的关键词，就归到对应账套。留空或停用的规则不生效。'),
              h('div', { class: 'rb-table-wrap' }, [
                h('table', { class: 'rb-table' }, [
                  h('thead', {}, h('tr', {}, ['表页关键词', '账套', '启用', '操作']
                    .map(title => h('th', { scope: 'col' }, title)))),
                  h('tbody', {}, sheetRules.value.map((rule, index) => h('tr', { key: index }, [
                    h('td', {}, textInput('关键词 ' + index, rule.keyword,
                      value => { sheetRules.value[index].keyword = value })),
                    h('td', {}, select('账套 ' + index, rule.book, {
                      items: [h('option', { value: '', key: '' }, '请选择账套'),
                        ...known.map(book => h('option', { key: book.id, value: book.name },
                          bookLabel(book)))],
                    }, value => { sheetRules.value[index].book = value })),
                    h('td', { class: 'rb-td-check' }, h('input', {
                      type: 'checkbox', checked: rule.enabled !== false, 'aria-label': '启用 ' + index,
                      onChange: event => { sheetRules.value[index].enabled = event.target.checked },
                    })),
                    h('td', {}, linkButton('删除', () => dropSheetRule(index), false, 'danger')),
                  ]))),
                ]),
              ]),
              h('div', { class: 'rb-row rb-row-add' }, [
                h('input', {
                  type: 'text', value: newKeyword.value, placeholder: '新表页关键词，如 优舍',
                  'aria-label': '新表页关键词',
                  onInput: event => { newKeyword.value = event.target.value },
                }),
                select('新表页对应账套', newBook.value, {
                  items: [h('option', { value: '', key: '' }, '请选择账套'),
                    ...known.map(book => h('option', { key: book.id, value: book.name },
                      bookLabel(book)))],
                }, value => { newBook.value = value }),
                button('新增映射', addSheetRule),
                h('span', { class: 'rb-spacer' }),
                button('保存表页映射', saveSheetmap, false, 'primary'),
              ]),
            ]),
          ]),
        ])
      }

      return () => h('section', { class: 'rb-root', 'data-testid': 'reimburse' }, [
        h('header', { class: 'rb-head' }, [
          h('div', {}, [
            h('h1', { class: 'rb-title' }, '民宿报销'),
            h('p', { class: 'rb-sub' },
              '上传一个门店报销工作簿，按表页名自动关联账套，按关键词映射科目，统一日期后逐个账套生成并记账。'),
          ]),
        ]),
        tabBar(),
        message.value ? h('div', { role: 'alert', class: 'rb-msg rb-msg-' + messageKind.value },
          message.value) : null,
        tab.value === 'dispatch' ? dispatchPane()
          : tab.value === 'preview' ? previewPane()
            : tab.value === 'rules' ? rulesPane() : sheetmapPane(),
      ])
    },
  }
}
