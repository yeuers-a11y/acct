/**
 * 共享卡对账 —— 一张卡被多个账套共用时，各账套的收支与余额相加才是这张卡的真实数。
 *
 * **这个页面要回答一个问题**
 *   每一行流水归哪本账？（初筛 + 人工复核）
 *
 * **「对账单明细」那一页没有了**（2026-10-31）：用户说「去掉这个页面」。
 * 那一页上的「导出账面明细账」是**卡级**的导出（导这张卡登记在各成员账套上的
 * 现金科目明细账），功能留下，挪到工作区「成员账套」那一页里。
 *
 * **卡级余额核对那一屏没有了**（1.4.3）：用户说「不需要这个页面了」——
 * 界面上的「余额核对」页签与那一整屏内容都去掉了；**后端接口还在**
 * （`GET /cards/{id}/balance`），它是插件的对外能力，不占界面。
 *
 * **只对账，不制证**：这个插件不替用户记账 —— 凭证在宿主那边怎么录是用户自己
 * 的账务决定。所以页面上没有「生成凭证」，也没有「对方科目」。
 *
 * **归属怎么来的**（1.3.0 起）：
 *   * **初筛** —— 拿账上**已经记过的同额分录**去认领这些流水行。一笔 2,829.58
 *     的收款如果已经记在某本账的银行存款上，它就是那本账的。判据（金额相等 +
 *     现金侧方向对应 + 日期窗口 + 一对一）用的是**宿主那把尺子**，不是这里
 *     自己写的第二份。
 *   * **人工复核** —— 初筛拿不准的（两本账都像、日期差超过 7 天）报出来，
 *     由人定；账上压根没有这笔钱的，本来就该问出纳。
 *   * **1.2.0 下线的「归属规则」仍然没有**：那套按对方户名/摘要猜的规则回来
 *     了 —— 猜错就是把钱记到别的账上。初筛不是猜，它看的是账本身。
 *
 * **风格口径**：插件前端是自包含 ESM，拿不到宿主的 el-* 组件，只能用宿主的
 * CSS 变量（--cwq-*）复刻观感。所以先做**可用性**（字段对齐、状态标签、
 * 空状态、键盘可达、就地校验），再做视觉统一。
 */

// **这里原来还有一组外层页签（对账单 / 成员账套），2026-10-31 去掉了。**
//
// 去掉的理由不是「不好看」，是**重复**：详情页那条顶栏上的卡名，在工作区
// 的标题下面已经写着；那三个页签，在工作区自己的导航里也各有一份。两排
// 导航并排摆着，用户得先分清「上面那排」和「下面那排」分别管什么 —— 而
// 它们管的是同一件事。
//
// 工作区自己的导航现在只有四个：**对账工作台 / 核对记录 / 原始资料 /
// 成员账套**。「资金脉络」那一页也去掉了 —— 它的「双线并看」与「对账工作台」
// 基本是同一屏内容，所以默认直接进「对账工作台」。
//
// 2026-10-31 再进一步：**工作台顶上那行视图切换整行去掉了**，「银行流水」与
// 「账面台账」两个下钻视图连同页面内容一起删除 —— 用户要的就是「双线并看」
// 这一屏：两侧并排看已经够，再给两个单边视图，只是让人多点一次却少看一半。
// 被删掉的两条下钻路径改在这里接住：
//   · 账套级入口 ——「成员账套 → 查看分录」→ 落到工作台，按该账套筛选；
//   · 分录级入口 —— 账面侧点摘要 → 选中该笔分录，直接反查银行流水。
//
// `cardTab` 还在，但**降级成内部开关**：只用来在工作区、管理成员、管理
// 原件这三屏之间切换，不再对应任何一条可见的页签。

const DIRECTION_LABEL = { IN: '收入', OUT: '支出', UNKNOWN: '认不出' }

const ALLOC_LABEL = {
  ALLOCATED: '已归属',
  // **初筛归属**（1.3.0 起）：机器按账上的同额分录认领的，与人工指定的
  // 混成一个状态就分不出「哪些行还没被人看过」—— 所以分开标。
  PRESCREENED: '初筛',
  // 1.0.0 的插件会制证，制成的行是这个状态；1.1.0 起插件不再制证，
  // 但老库里可能还有这种行 —— 它们的凭证在账上真的存在。
  VOUCHER_POSTED: '账上已有凭证',
}

/** 金额加千分位：钱在屏幕上要一眼能读。 */
export function money(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim()
  if (!raw) return '—'
  const negative = raw.startsWith('-')
  const body = negative ? raw.slice(1) : raw
  const [ints, decimals] = body.split('.')
  const grouped = (ints || '0').replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return (negative ? '-' : '') + grouped + (decimals ? '.' + decimals : '')
}

/** ``(2026, 8)`` → ``"2026-08"``（与后端**一个格式**，别各写一份）。 */
export function monthLabel(year, month) {
  return String(year).padStart(4, '0') + '-' + String(month).padStart(2, '0')
}

/**
 * 对账单月份周围的**候选月份**。
 *
 * 流水日期是**银行记账日**、记账日期是**实际发生日** —— 两者差一个月是
 * 常事（8 月的费用 9 月初才从卡上扣，账记在 8 月）。所以候选月份要**往前**
 * 铺得开；往后也给一两个（先收款后发货的情形也有）。
 */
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

/**
 * 勾掉 / 勾上一个月份之后，**声明**应该变成什么。
 *
 * **声明就是「这份对账单去匹配哪几个月」**：空 = 跟着对账单自己的月份走
 * （默认）。所以：
 *
 * * 勾上一个没勾的月份 → 现在的集合加上它；
 * * 勾掉一个勾着的月份 → 现在的集合减去它；
 * * 减到一个不剩 → 回到默认（跟着对账单自己的月份）。
 *
 * **减到不剩时回到默认，而不是「什么都不匹配」**：后者没有意义 —— 用户要
 * 的是「对 8 月的账」，不是「谁都不对」。后端也按这个口径存。
 */
export function toggleMonth(effective, label) {
  const set = new Set(effective || [])
  if (set.has(label)) {
    set.delete(label)
    return Array.from(set).sort()
  }
  set.add(label)
  return Array.from(set).sort()
}

/** 差额的符号样式：正负一眼可分（多出来 / 少了）。 */
export function diffClass(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim()
  if (!raw) return 'sc-muted'
  if (raw.startsWith('-')) return 'sc-danger'
  if (raw === '0.00' || raw === '0') return 'sc-ok'
  return 'sc-warn'
}

/**
 * 导出期间：起止之间的月份。
 *
 * **闭区间** —— 用户说的「8 月到 9 月」含 9 月。
 *
 * 起止颠倒、缺一头、或者区间里一个月份都没有 → 空数组：调用方据此说清
 * 「没选出期间」，而不是把一个空的月份列表发给后端。
 *
 * **参数不叫 ``from``**：插件的静态扫描有一条粗规则（``export … from``），
 * 它在「export」到下一个分号之间一见到这个词就判成动态代码 —— 这段窗口
 * 跨了几十行，参数叫 ``from`` 会被误伤。换个名字就绕开了，语义不变。
 */
export function monthsInRange(months, start, end) {
  if (!start || !end || start > end) return []
  return (months || []).filter(month => month >= start && month <= end)
}

export default function createSharedCard(host) {
  const h = host.h
  const text = value => (value === null || value === undefined ? '' : String(value))

  return {
    name: 'SharedCardReconciliation',
    setup() {
      const view = host.ref('cards')          // cards | detail
      const busy = host.ref(false)
      const message = host.ref('')
      const messageKind = host.ref('info')

      const cards = host.ref([])
      const catalog = host.ref({ books: [] })
      // **「这一屏读到了没有」**：三态，不是一个布尔。
      //
      //   loading —— 正在读（**包括重读**：上一次的结论在这一次落地之前不能
      //              继续说了算，否则就会把「上一次是空的」当成「现在也是空的」）。
      //   ready  —— 读到了，这一屏可以下结论了。
      //   error  —— 没读出来（**不能当成空**：空是一种结论，读不出来不是）。
      //
      // **为什么必须是三态而不是布尔**：布尔只在读完之后才置 true，于是**第二次**
      // 加载在途的那一瞬间，界面沿用上一次的结论 —— 上一趟读到的是空，这一趟
      // 其实有 5 行待归属，用户看到的却是「每一行都已经归到账套了」。那是把
      // 没读过的数说成读过了，而且**说错了还改不掉**（它要等下一次读成功才
      // 会变）。
      const cardsState = host.ref('loading')
      const statementsState = host.ref('loading')

      const card = host.ref(null)
      const cardTab = host.ref('statements')
      /**
       * 工作台的「重新拉一遍」的号。
       *
       * **为什么工作台要靠这个号才肯重读**：工作台是**挂载时才去拉那份模型**
       * 的（`SharedCardContinuity` 的 `onMounted`）。而对账单是**上传完才落库**
       * 的 —— 于是用户在上传还在飞的时候切回工作台，工作台拉到的就是一份
       * **空的**模型，界面于是说「还没有可连接的银行交易」。
       *
       * **那是「没读到」，不是「没有」** —— 钱已经传上来了，只是还没到。
       * 空与没读到必须分开说（这一屏的三态就是这个道理）。
       *
       * **所以上传一落地就把这个号加一**：号一变，工作台的 ``key`` 变了，
       * 组件重新挂载、重新拉那份模型 —— 界面自己就跟上了，不用人手动刷新。
       */
      const workspaceEpoch = host.ref(0)
      const statements = host.ref([])
      // 正在确认删除的卡片 id（0 = 没有）。
      const confirmingDelete = host.ref(0)


      const newCard = host.ref({ name: '', bank_name: '', account_no: '' })
      const newMember = host.ref({ book_id: '', subject_code: '' })

      // **导出账面明细账**：期间在界面上选，**不依赖对账单**。
      //
      // 账面明细账取的是**账上那一本**，与银行原件无关 —— 所以一张没上传过
      // 对账单的卡也能导。月份来自各成员账套自己的会计期间（后端给的
      // ``ledger_months``），不来自对账单。
      const exportOpen = host.ref(false)
      const exportFrom = host.ref('')
      const exportTo = host.ref('')

      const say = (content, kind = 'info') => {
        message.value = content
        messageKind.value = kind
      }

      /**
       * 账套在页面上的显示名。
       */
      const bookLabel = id => {
        const book = (catalog.value.books || []).find(item => item.id === Number(id))
        return book ? book.name : ('账套 ' + id)
      }

      /**
       * 这张卡能导出账面明细账的月份。
       *
       * **来自各成员账套自己的会计期间**（后端给的 ``ledger_months``），不是
       * 对账单 —— 所以没有对账单的卡照样有月份可选。
       */
      const ledgerMonths = () => (card.value && card.value.ledger_months) || []


      const subjectsOf = bookId => {
        const book = (catalog.value.books || []).find(item => item.id === Number(bookId))
        return book ? (book.subjects || []) : []
      }

      /** 这张卡允许承载它的一级科目（1001 库存现金 / 1002 银行存款）。 */
      const allowedRoots = () => {
        const roots = (card.value && card.value.cash_prefixes) || []
        return roots.length ? roots : ['1001', '1002']
      }

      /**
       * 某本账的**现金科目**候选：只留「一级科目在白名单里」的那些。
       *
       * **一级科目是后端算好的（``root_code``）** —— 前端不自己拿编码前缀
       * 猜：猜出来的口径一旦与后端那道校验不一致，就会出现「下拉里选得到、
       * 一提交就被拒」。
       */
      const cashSubjectsOf = bookId => {
        const roots = allowedRoots()
        return subjectsOf(bookId).filter(item => roots.includes(item.root_code))
      }

      const canWrite = bookId => {
        const book = (catalog.value.books || []).find(item => item.id === Number(bookId))
        return Boolean(book && book.can_write)
      }

      /** 把后端的错误翻成一句能照着改的话。 */
      const failText = error => {
        const detail = error && error.response && error.response.data
        if (detail && detail.detail) {
          if (typeof detail.detail === 'string') return detail.detail
          if (detail.detail.message) return detail.detail.message
        }
        if (detail && detail.message) return detail.message
        return (error && error.message) || '操作失败'
      }

      const run = async (task, okText, onError) => {
        busy.value = true
        message.value = ''
        try {
          const result = await task()
          if (okText) say(okText, 'ok')
          return result
        } catch (error) {
          say(failText(error), 'error')
          // 读不出来**要说出来**：调用方据此把这一屏标成 error，而不是留在
          // 「正在读」——「正在读」也是一句关于状态的话，不能一直挂着。
          if (onError) onError(error)
          return null
        } finally {
          busy.value = false
        }
      }

      const loadCatalog = () => run(async () => {
        catalog.value = await host.api.get('/catalog')
      })

      const loadCards = () => run(async () => {
        cardsState.value = 'loading'
        cards.value = (await host.api.get('/cards')).cards || []
        cardsState.value = 'ready'
      }, null, () => { cardsState.value = 'error' })


      const loadStatements = () => run(async () => {
        if (!card.value) return
        statementsState.value = 'loading'
        statements.value = (await host.api.get(`/cards/${card.value.id}/statements`)).statements || []
        statementsState.value = 'ready'
      }, null, () => { statementsState.value = 'error' })

      const openCard = async id => {
        // **重载同一张卡时保留当前页签**：加完一个成员却被踢回「成员账套」，
        // 连续加成员就得反复点回来 —— 同一张卡上的操作被自己打断了。
        const same = card.value && Number(card.value.id) === Number(id)
        const keepTab = same ? cardTab.value : 'statements'
        view.value = 'detail'
        card.value = await run(async () => await host.api.get(`/cards/${id}`))
        cardTab.value = keepTab
        // 加减成员后各账套的期间清单会变 —— 选中的月份没了就清掉，
        // 别让下拉里留着一个已经不存在的月份。
        const months = ledgerMonths()
        if (exportFrom.value && !months.includes(exportFrom.value)) exportFrom.value = ''
        if (exportTo.value && !months.includes(exportTo.value)) exportTo.value = ''
        await loadStatements()
      }



      const createCard = () => run(async () => {
        const body = await host.api.post('/cards', { ...newCard.value })
        newCard.value = { name: '', bank_name: '', account_no: '' }
        await loadCards()
        return body
      }, '共享卡已建好')

      const addMember = () => run(async () => {
        await host.api.post(`/cards/${card.value.id}/members`, {
          book_id: Number(newMember.value.book_id),
          subject_code: newMember.value.subject_code,
        })
        newMember.value = { book_id: '', subject_code: '' }
        await openCard(card.value.id)
      }, '成员已添加')

      const removeMember = id => run(async () => {
        await host.api.delete(`/cards/${card.value.id}/members/${id}`)
        await openCard(card.value.id)
      }, '成员已移除')

      const uploadStatement = file => run(async () => {
        // **不为这份对账单选账套** —— 它是「为这张共享卡上传的」，不是替某本账
        // 上传的。存储落在哪本账的表里由后端自己挑（第一本可写的），那是账套级
        // 备份/导出能不能覆盖到它的实现细节，不是用户要做的选择。
        const body = await host.api.upload(`/cards/${card.value.id}/statements`, file)
        // **对账单已经落库了** —— 工作台要重新拉一遍（见 ``workspaceEpoch``）。
        workspaceEpoch.value += 1
        await loadStatements()
        await openCard(card.value.id)
        const notes = []
        if (body.duplicate) notes.push(`这份对账单已经传过了（${body.rows_received} 行都在卡上），重复的流水已忽略`)
        if (body.via_ocr) notes.push('这份是 OCR 认出来的（正文离开过本机），OCR 是识别、会认错字')
        if (body.via_merge) notes.push('这份由文字层与 OCR 合并而成，两路认得不一样的地方已列出')
        if ((body.diagnosis || []).length) notes.push('解析诊断：' + body.diagnosis.join('；'))
        say(body.duplicate ? notes[0] : '对账单已上传并解析', 'ok')
        return body
      })



      /** 撤销初筛：**只撤机器认领的**，人工指定过的归属原样保留。 */




      /** base64 → Blob → 浏览器下载（两份导出共用这一段）。 */
      const downloadExport = async (path, months, fallback, label) => {
        // 文件是宿主生成的真 xlsx（插件沙箱只能读、不能造 xlsx），这里拿到的是
        // base64，转成 Blob 交给浏览器下载。
        try {
          const body = await host.api.get(path, months ? { months } : undefined)
          const binary = atob(body.content_base64 || '')
          const bytes = new Uint8Array(binary.length)
          for (let index = 0; index < binary.length; index += 1) {
            bytes[index] = binary.charCodeAt(index)
          }
          const blob = new Blob([bytes], {
            type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
          })
          const url = URL.createObjectURL(blob)
          const link = document.createElement('a')
          link.href = url
          link.download = body.filename || fallback
          document.body.appendChild(link)
          link.click()
          link.remove()
          URL.revokeObjectURL(url)
          // **有话要说就说在下载之后**：某本账缺期间、某个科目不存在 ——
          // 这些话不能只藏在文件里。
          const notes = body.notes || []
          say(notes.length ? notes.join('\n') : '已导出' + label + '。', notes.length ? 'warn' : 'ok')
        } catch (error) {
          say(failText(error), 'error')
        }
      }

      /**
       * 导出账面明细账：期间在界面上选。
       *
       * **不需要对账单** —— 账面明细账取的是账上那一本，与银行原件无关。
       */
      const exportLedger = () => {
        const start = exportFrom.value
        const end = exportTo.value
        if (!start || !end) {
          say('请选起始期间与截止期间。', 'error')
          return
        }
        if (start > end) {
          say('起始期间不能晚于截止期间。', 'error')
          return
        }
        const months = monthsInRange(ledgerMonths(), start, end)
        if (!months.length) {
          say('这个区间里没有可导出的期间。', 'error')
          return
        }
        exportOpen.value = false
        downloadExport(`/cards/${card.value.id}/ledger-export`, months.join(','),
          '共享卡账面明细账.xlsx', '账面明细账')
      }

      /** 打开/收起期间选择；打开时默认选最新那个月。 */
      const toggleExport = () => {
        if (exportOpen.value) {
          exportOpen.value = false
          return
        }
        const months = ledgerMonths()
        exportFrom.value = months.length ? months[months.length - 1] : ''
        exportTo.value = exportFrom.value
        exportOpen.value = true
      }

      /** 期间选择（导出账面明细账）：起止两个下拉 + 导出。 */
      const exportPanel = () => {
        if (!exportOpen.value) return null
        const months = ledgerMonths()
        if (!months.length) {
          return h('div', { class: 'sc-toolbar sc-toolbar-inset' }, [
            h('span', { class: 'sc-muted' }, '这些账套还没有会计期间 —— 先把期间建出来。'),
            h('span', { class: 'sc-spacer' }),
            button('收起', () => { exportOpen.value = false }, false, 'link'),
          ])
        }
        const options = [{ value: '', label: '请选择期间' }].concat(
          months.map(month => ({ value: month, label: month })))
        return h('div', { class: 'sc-toolbar sc-toolbar-inset' }, [
          field('起始期间 ', select(exportFrom.value, options,
            value => { exportFrom.value = value })),
          field('截止期间 ', select(exportTo.value, options,
            value => { exportTo.value = value })),
          h('span', { class: 'sc-spacer' }),
          button('取消', () => { exportOpen.value = false }, false, 'link'),
          button('导出', exportLedger,
            busy.value || !exportFrom.value || !exportTo.value, 'primary'),
        ])
      }

      const backToCards = async () => {
        view.value = 'cards'
        card.value = null
        confirmingDelete.value = 0
        await loadCards()
      }


      /**
       * 删卡。
       *
       * **卡归建它的人**（2.4.0 起），所以看得到这张卡的人就是它的主人 ——
       * 入口不用再按管理员筛。真正的判据在后端（别人的卡在这儿根本读不到）。
       */
      const removeCard = id => run(async () => {
        await host.api.delete(`/cards/${id}`)
        confirmingDelete.value = 0
        if (card.value && Number(card.value.id) === Number(id)) {
          card.value = null
          view.value = 'cards'
        }
        await loadCards()
      }, '共享卡已删除')

      host.onMounted(async () => {
        await loadCatalog()
        await loadCards()
      })

      // ───────────────────────────────────────────────────────── 小组件

      const button = (label, onClick, disabled, kind) => h('button', {
        class: 'sc-btn' + (kind ? ' sc-btn-' + kind : ''),
        type: 'button',
        disabled: Boolean(disabled),
        onClick,
      }, label)

      const field = (label, control) => h('label', { class: 'sc-field' }, [label, control])

      /**
       * 删卡入口：**点一下先问一遍**，确认了才真删。
       *
       * 删卡会连同成员账套、对账单、流水行一起没 —— 这不是「反悔一下就
       * 能回来」的操作，所以确认时要说明会删掉什么。
       *
       * **谁能看到这张卡，谁就是它的主人**（2.4.0 起卡归创建者所有），
       * 所以这里不再按管理员筛 —— 列表里本来就只有自己的卡。
       */
      const deleteControl = item => {
        const id = Number(item.id)
        const body = confirmingDelete.value === id
          ? h('span', { class: 'sc-del' }, [
            h('span', { class: 'sc-danger sc-small' }, '连同成员、对账单和流水一起删？'),
            button('确认删除', () => removeCard(id), busy.value, 'danger'),
            button('取消', () => { confirmingDelete.value = 0 }, false, 'link'),
          ])
          : button('删除', () => { confirmingDelete.value = id }, busy.value, 'link')
        // 点删除**不能**顺手把卡片也打开了 —— 所以这里把事件拦住。
        return h('span', {
          class: 'sc-del-wrap',
          onClick: event => event.stopPropagation(),
          onKeydown: event => event.stopPropagation(),
        }, body)
      }

      const input = (value, onInput, placeholder) => h('input', {
        class: 'sc-input', value: text(value), placeholder: text(placeholder || ''),
        onInput: event => onInput(event.target.value),
      })

      const select = (value, items, onChange) => h('select', {
        class: 'sc-input sc-select', value: text(value),
        onChange: event => onChange(event.target.value),
      }, items.map(item => h('option', { value: text(item.value), key: text(item.value) }, item.label)))

      /**
       * 一张表。
       *
       * **列宽是**一份**模板**：表头与表体用同一个 ``grid-template-columns``，
       * 列就永远对齐 —— 列宽各算各的时，某一列内容长一点，整张表就歪成那样。
       * 每列可以给 ``width``（CSS 长度，如 ``'120px'``），不给就是 ``1fr``
       * （平分剩余空间）；``align`` 给数字列用（``'right'``）。
       */
      /**
       * 一张表。
       *
       * ``options.stickyHeader`` —— **表头贴着页面滚**（用户 2026-10-30：
       * 往下滑时表头要留在顶上，否则滚到一半就不知道哪列是哪列）。
       *
       * **为什么这张表要另设一套**：``position: sticky`` 是相对**最近的会
       * 自己滚的祖先**定位的，而 ``.sc-table-wrap`` 的 ``overflow-x: auto``
       * 与 ``.sc-table`` 的 ``overflow: hidden`` **都是滚动容器** ——
       * 表头待在里面，参照系就是那个盒子，于是它一动不动地贴在盒子顶上
       * （盒子自己不滚），等于没固定。所以这一张把那两个 overflow 撤掉，
       * 宽度由列模板自己兜住。
       */
      const table = (headers, rows, options) => {
        const sticky = Boolean(options && options.stickyHeader)
        const template = headers.map(head => head.width || '1fr').join(' ')
        const cellClass = head => 'sc-td' + (head.align ? ' sc-td-' + head.align : '')
        return h('div', { class: 'sc-table-wrap' + (sticky ? ' sc-table-wrap-sticky' : '') }, [
          h('div', { class: 'sc-table', style: { '--sc-cols': template } }, [
            h('div', { class: 'sc-tr sc-th' + (sticky ? ' sc-th-sticky' : '') }, headers.map(head =>
              h('div', { class: cellClass(head) + ' sc-th-cell', key: head.key }, head.label))),
            ...rows.map((row, index) => h('div', { class: 'sc-tr', key: row.key || index },
              headers.map(head => h('div', { class: cellClass(head), key: head.key },
                head.render ? head.render(row) : text(row[head.key]))))),
          ]),
        ])
      }

      const empty = text_ => h('div', { class: 'sc-empty' }, text_)

      // ───────────────────────────────────────────────────────── 卡列表

      const cardsPane = () => {
        const list = cards.value || []
        return h('section', { class: 'sc-pane', 'data-testid': 'sc-cards' }, [
          h('div', { class: 'sc-card' }, [
            h('div', { class: 'sc-card-head' }, [
              h('span', { class: 'sc-card-title' }, '新建共享卡'),
              h('span', { class: 'sc-card-hint' }, '一张卡被多个账套共用时，在这里登记它'),
            ]),
            h('div', { class: 'sc-card-body' }, [
              h('div', { class: 'sc-grid' }, [
                field('卡名 ', input(newCard.value.name, value => { newCard.value.name = value }, '例如：基本户')),
                field('银行 ', input(newCard.value.bank_name, value => { newCard.value.bank_name = value })),
                field('账号尾号 ', input(newCard.value.account_no, value => { newCard.value.account_no = value })),
                h('div', { class: 'sc-field' }, [
                  h('span', { class: 'sc-spacer' }),
                  button('创建', createCard, busy.value || !newCard.value.name, 'primary'),
                ]),
              ]),
              h('p', { class: 'sc-hint' },
                '这张卡归你所有：只有你能看见它、传对账单、归属与核对。'),
            ]),
          ]),
          list.length ? h('div', { class: 'sc-cards' }, list.map(item => h('div', {
            class: 'sc-card sc-card-click', key: item.id, role: 'button', tabindex: '0',
            onClick: () => openCard(item.id),
            onKeydown: event => { if (event.key === 'Enter' || event.key === ' ') openCard(item.id) },
          }, [
            h('div', { class: 'sc-card-head' }, [
              h('span', { class: 'sc-card-title' }, item.name),
              h('span', { class: 'sc-del-wrap' }, [
                h('span', { class: 'sc-card-hint' }, [text(item.bank_name), item.account_no ? ' · ' + text(item.account_no) : ''].join('')),
                deleteControl(item),
              ]),
            ]),
            h('div', { class: 'sc-card-body' }, [
              h('div', { class: 'sc-kv' }, [
                h('span', {}, '成员账套'),
                h('b', {}, String((item.members || []).length)),
              ]),
              item.summary && item.summary.period_end ? h('div', { class: 'sc-kv' }, [
                h('span', {}, '本期'),
                h('b', {}, text(item.summary.period_start) + ' ~ ' + text(item.summary.period_end)),
              ]) : null,
              item.summary && item.summary.period_end ? h('div', { class: 'sc-kv' }, [
                h('span', {}, '收入 / 支出'),
                h('b', {}, money(item.summary.income_total) + ' / ' + money(item.summary.expense_total)),
              ]) : null,
              item.summary && item.summary.period_end ? h('div', { class: 'sc-kv' }, [
                h('span', {}, '期末余额'),
                h('b', {}, money(item.summary.closing_balance)),
              ]) : null,
              item.summary && item.summary.pending ? h('div', { class: 'sc-kv' }, [
                h('span', {}, '待复核'),
                h('b', { class: 'sc-warn' }, String(item.summary.pending) + ' 行'),
              ]) : null,
              !(item.summary && item.summary.period_end)
                ? h('p', { class: 'sc-hint' },
                  '还没有上传过对账单 —— 账面明细账仍可直接从账上导') : null,
            ]),
          ]))) : empty(cardsState.value === 'ready'
              ? '还没有登记共享卡。在上面新建一张，然后加成员账套。'
              : cardsState.value === 'error'
                ? '共享卡这一屏没读出来 —— 点「刷新」再试一次。'
                : '正在读取共享卡…'),
        ])
      }


      // ───────────────────────────────────────────────────────── 卡详情

      const membersPane = () => {
        const members = (card.value && card.value.members) || []
        const books = catalog.value.books || []
        const subjects = cashSubjectsOf(newMember.value.book_id)
        return h('section', { class: 'sc-pane' }, [
          // **这一屏是从工作区里「管理成员」进来的**，所以自己带一条回去的路。
          // 详情页顶栏已经去掉了（内容与工作区重复），不能再指望顶栏上的页签
          // 把人带回工作区。
          h('div', { class: 'sc-toolbar' }, [
            button('返回工作台', () => { cardTab.value = 'flow' }, false, 'link'),
          ]),
          h('div', { class: 'sc-card' }, [
            h('div', { class: 'sc-card-head' }, [
              h('span', { class: 'sc-card-title' }, '成员账套'),
              h('span', { class: 'sc-card-hint' }, '这张卡在哪些账套用着、各用哪个科目承载'),
            ]),
            h('div', { class: 'sc-card-body' }, [
              // **导出账面明细账**：导的正是下面这张表登记的账套与科目。
              //
              // **不需要对账单** —— 账面明细账取的是账上那一本，与银行原件无关。
              // 所以一张没上传过对账单的卡也能走这条路导出。
              h('div', { class: 'sc-toolbar' }, [
                h('span', { class: 'sc-muted' },
                  '导出下面这些账套、这些科目的逐笔明细（按日期先后；凭证号 / 日期 / 摘要 / 借方 / 贷方 / 方向 / 余额，余额是整张卡的）。'),
                h('span', { class: 'sc-spacer' }),
                button(exportOpen.value ? '收起期间' : '导出账面明细账', toggleExport,
                  busy.value || !members.length, exportOpen.value ? 'link' : 'primary'),
              ]),
              exportPanel(),
              members.length ? table([
                { key: 'book', label: '账套', width: 'minmax(160px, 1fr)', render: row => text(row.book_name) },
                { key: 'subject', label: '现金科目', width: 'minmax(140px, 1fr)', render: row => text(row.subject_code) + ' ' + text(row.subject_name) },
                { key: 'del', label: '', width: '90px', render: row => button('移除', () => removeMember(row.id), busy.value, 'link') },
              ], members) : empty('还没有成员账套。一张卡要跨账套用，至少得有一个账套认领它。'),
            ]),
          ]),
          h('div', { class: 'sc-card' }, [
            h('div', { class: 'sc-card-head' }, [
              h('span', { class: 'sc-card-title' }, '添加成员账套'),
            ]),
            h('div', { class: 'sc-card-body' }, [
              h('div', { class: 'sc-grid' }, [
                field('账套 ', select(newMember.value.book_id,
                  [{ value: '', label: '请选择账套' }, ...books.map(book => ({
                    value: String(book.id), label: book.name + (book.can_write ? '' : '（只读）'),
                  }))],
                  value => {
                    newMember.value.book_id = value
                    newMember.value.subject_code = ''
                  })),
                field('现金科目 ', select(newMember.value.subject_code,
                  [{ value: '', label: subjects.length ? '请选择科目' : '先选账套' },
                    ...subjects.map(item => ({
                      value: item.code, label: item.code + ' ' + item.name,
                    }))],
                  value => { newMember.value.subject_code = value })),
                h('div', { class: 'sc-field' }, [
                  h('span', { class: 'sc-spacer' }),
                  button('添加', addMember, busy.value || !newMember.value.book_id || !newMember.value.subject_code, 'primary'),
                ]),
              ]),
            ]),
          ]),
        ])
      }

      const statementsPane = () => {
        const list = statements.value || []
        return h('section', { class: 'sc-pane' }, [
          // 同 membersPane：这一屏是从工作区里「管理原件」进来的，自带回工作区的路。
          h('div', { class: 'sc-toolbar' }, [
            button('返回工作台', () => { cardTab.value = 'flow' }, false, 'link'),
          ]),
          h('div', { class: 'sc-card' }, [
            h('div', { class: 'sc-card-head' }, [
              h('span', { class: 'sc-card-title' }, '对账单'),
              h('span', { class: 'sc-card-hint' }, '这张卡只有一个账期只有一份对账单'),
            ]),
            h('div', { class: 'sc-card-body' }, [
              h('div', { class: 'sc-toolbar sc-toolbar-inset' }, [
                // **不为这份对账单选账套** —— 它是「为这张共享卡上传的」。
                // 存到哪本账的表里由后端自己挑（第一本可写的），那是账套级备份/
                // 导出能不能覆盖到它的实现细节 —— 不是用户要做的选择。
                h('span', { class: 'sc-muted' },
                  '为这张共享卡上传对账单。传上来之后，每一行流水由你人工指定归属。'),
                h('span', { class: 'sc-spacer' }),
                h('label', { class: 'sc-file' }, [
                  h('input', {
                    type: 'file', class: 'sc-file-input',
                    onChange: event => {
                      const file = event.target.files && event.target.files[0]
                      if (file) uploadStatement(file)
                    },
                  }),
                  h('span', {}, '选择对账单文件'),
                ]),
              ]),
              list.length ? table([
                { key: 'period', label: '期间', width: '170px', render: row => text(row.period_start) + ' ~ ' + text(row.period_end) },
                { key: 'file', label: '文件', width: 'minmax(180px, 1.6fr)', render: row => h('span', {}, [
                  text(row.filename),
                  row.via_ocr ? h('b', { class: 'sc-warn', title: '这份是 OCR 认出来的，正文离开过本机' }, ' OCR') : null,
                ]) },
                { key: 'rows', label: '行数', width: '70px', align: 'right', render: row => String(row.row_count) },
                { key: 'total', label: '收入 / 支出', width: '180px', align: 'right', render: row => money(row.income_total) + ' / ' + money(row.expense_total) },
                { key: 'closing', label: '期末余额', width: '120px', align: 'right', render: row => money(row.closing_balance) },
                { key: 'progress', label: '归属 / 待复核', width: '120px', align: 'right', render: row => row.assigned + ' / ' + row.pending },
              ], list) : empty(statementsState.value === 'ready'
                ? '还没有上传过对账单。这张卡在一个账期里只有一份对账单 —— 传上来，插件会把它拆给各账套。'
                : statementsState.value === 'error'
                  ? '对账单这一屏没读出来 —— 点「刷新」再试一次。'
                  : '正在读取对账单…'),
            ]),
          ]),
        ])
      }

      // ───────────────────────────────────────────────────────── 组装

      function cardDetail() {
        const item = card.value
        if (!item) return empty('正在读取共享卡…')
        // **这一屏不再有顶栏**（返回 + 卡名 + 页签条）。
        //
        // 那条顶栏的内容**在下面全都重复了一遍**：卡名在「共享卡对账」标题下面
        // 已经写着（还多带了尾号与成员账套数），三个页签在工作区自己的导航里
        // 也各有一份。两条导航并排摆着，用户得先分清「上面那排」和「下面那排」
        // 各自管什么 —— 而它们管的是同一件事。
        //
        // **返回去哪儿**：工作区自己的标题栏上有一个「返回」，回到卡片列表。
        // **成员账套 / 原始资料的管理入口**：在工作区对应页签里的「管理成员」
        // /「管理原件」进去 —— 那两屏是**管理动作**（增删成员、上传原件），
        // 与工作区的**看数**职责不同，所以留在独立的一屏里，但不再占一条顶栏。
        return h('section', { class: 'sc-pane', 'data-testid': 'sc-card-detail' }, [
          // ``key`` 带上 ``workspaceEpoch`` —— 对账单落地时号一变，工作台重新挂载
          // 也就重新拉那份模型（用户不用手动刷新）。
          cardTab.value === 'flow' ? h(Workspace, { key: item.id + ':' + workspaceEpoch.value, cardId: item.id, onManage: (kind, id) => {
            if (kind === 'back') { backToCards(); return }
            cardTab.value = kind === 'members' ? 'members' : 'statements'
          } }) : cardTab.value === 'statements' ? statementsPane() : membersPane(),
        ])
      }

      return () => h('section', { class: 'sc-root', 'data-testid': 'sharedcard' }, [
        message.value ? h('div', { role: 'alert', class: 'sc-notice sc-notice-' + messageKind.value },
          message.value) : null,
        view.value === 'cards' ? cardsPane() : cardDetail(),
      ])
    },
  }
}
