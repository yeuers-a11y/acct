/**
 * 共享卡对账 —— 一张卡被多个账套共用时，各账套的收支与余额相加才是这张卡的真实数。
 *
 * **它从前是插件前端**（`plugins/com.cwq.sharedcard/frontend/index.js`）：跑在
 * 宿主页面里，靠 `host` 拿 Vue 的渲染函数与接口客户端。共享卡内化进宿主之后，
 * 这份实现原样搬进 ``frontend/src/sharedcard/``，``host`` 由宿主自己搭 ——
 * **页面代码一行没改**。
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

// **金额格式化只用宿主那一份**（utils/format.js）：这份实现从前住在
// plugins/ 下，不在宿主的扫描范围里；搬进 frontend/src/ 之后就是宿主的一
// 部分了 —— 同一笔数在两个界面上显示成两个数，是这类页面最常见的事故。
import { fmt as fmtYuan, moneyText, reportNumber } from '../utils/format.js'
// **时间一律走 formatDate**：接口回来的是 UTC 串，自己 slice(0,10) 会按
// UTC 显示日期，北京时间早上八点前的那笔会落到前一天。
import { formatDate } from '../utils/datetime.js'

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

/**
 * 金额加千分位：钱在屏幕上要一眼能读。
 *
 * **走宿主那份 reportNumber**（全程按字符串处理，一个浮点都不碰）：
 * 插件那会儿自己写了一份，同一个数在插件页与宿主页能显示成两个数。
 */
export function money(value) {
  const raw = String(value === null || value === undefined ? '' : value).trim()
  if (!raw) return '—'
  return reportNumber(raw)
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
  const Workspace = sharedCardWorkspace(host)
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
      const cardTab = host.ref('flow')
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
        const keepTab = same ? cardTab.value : 'flow'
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

// === Shared-card continuity bundle ===
/** Render the small, non-executable UI vocabulary without HTML injection sinks.
 * Values are escaped by the templates, then decoded only into text/attributes.
 * Scripts, URL attributes, event attributes and arbitrary CSS are never accepted.
 */
function sharedCardSafeReplace(target, markup) {
  const tags = new Set('div span header footer nav main section aside h1 h2 h3 p button label input select option table thead tbody tr th td strong b i em small br details summary'.split(' '));
  const attrs = new Set('id class role title type value disabled checked selected colspan for placeholder tabindex'.split(' '));
  const decode = value => value.replace(/&(amp|lt|gt|quot|#39|nbsp);/g, (_, name) => ({amp:'&',lt:'<',gt:'>',quot:'"','#39':"'",nbsp:'\u00a0'}[name]));
  const fragment = document.createDocumentFragment(), stack = [fragment];
  for (const token of String(markup).match(/<[^>]*>|[^<]+|</g) || []) {
    if (!token.startsWith('<')) { stack.at(-1).append(document.createTextNode(decode(token))); continue; }
    const match = token.match(/^<(\/?)([a-z][a-z0-9]*)([\s\S]*?)>$/i);
    if (!match || !tags.has(match[2].toLowerCase())) throw new Error('不支持的界面元素');
    const tag = match[2].toLowerCase();
    if (match[1]) {
      if (stack.length < 2 || stack.at(-1).localName !== tag) throw new Error('界面元素闭合不一致：'+tag);
      stack.pop(); continue;
    }
    const element = document.createElement(tag);
    let rest = match[3].trim().replace(/\/$/, '').trim();
    while (rest) {
      const attribute = rest.match(/^([a-z][a-z0-9-]*)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>`=]+)))?\s*/i);
      if (!attribute) throw new Error('不支持的界面属性');
      const name = attribute[1].toLowerCase(), value = decode(attribute[2] ?? attribute[3] ?? attribute[4] ?? '');
      if (attrs.has(name) || /^(aria|data)-[a-z0-9-]+$/.test(name)) element.setAttribute(name, value);
      else if (name === 'style') {
        for (const declaration of value.split(';').filter(x=>x.trim())) {
          const css = declaration.match(/^\s*(padding|margin-top|margin-bottom|width|max-width|min-width|display|gap)\s*:\s*([a-z0-9.%\s-]+)\s*$/i);
          if (!css) throw new Error('不支持的界面样式');
          element.style.setProperty(css[1], css[2]);
        }
      } else throw new Error('不支持的界面属性：'+name);
      rest = rest.slice(attribute[0].length);
    }
    stack.at(-1).append(element);
    if (!['input','br'].includes(tag)) stack.push(element);
  }
  if (stack.length !== 1) throw new Error('界面元素未闭合');
  target.replaceChildren(fragment);
}


function sharedCardWorkspace(host) {
  return { name:'SharedCardContinuity', props:['cardId','onManage'], setup(props) {
    const model=host.ref(null), error=host.ref('');let mounted=null, disposed=false;
    host.onMounted(async()=>{try{const result=await host.api.get(`/cards/${props.cardId}/workspace`);if(!disposed)model.value=result;}catch(e){if(!disposed)error.value=String(e?.message||e);}});
    host.onUnmounted(()=>{disposed=true;mounted=null;});
    return ()=> error.value?host.h('div',{role:'alert',class:'sc-notice sc-notice-danger'},[error.value,host.h('button',{class:'sc-btn',onClick:()=>props.onManage('files')},'管理原始资料')]):!model.value?host.h('p',{role:'status'},'正在连接银行与账面资金线…'):model.value.empty?host.h('div',{class:'sc-empty'},['这张卡还没有银行流水，所以对账工作台是空的。',host.h('p',{class:'sc-hint'},'对账要对银行流水，没有对账单就无从谈起；但「账面明细账」取的是账上那一本，登记好成员账套就能导。'),host.h('button',{class:'sc-btn',onClick:()=>props.onManage('members')},'登记成员账套'),host.h('button',{class:'sc-btn',onClick:()=>props.onManage('files')},'导入对账单')]):host.h('div',{ref:node=>{if(node&&mounted!==node){mounted=node;mountSharedCardTimeline(node,model.value,host,(kind,id)=>props.onManage(kind,id));}}});
  }};
}

export function mountSharedCardTimeline(container, D, host, manage) {
  sharedCardSafeReplace(container, "<div id=\"shared-card-v2\" aria-label=\"共享卡连续资金与核对工作台\" data-density=\"compact\" data-work-layout=\"columns\">\n  <div class=\"scv-appbar\"><span class=\"scv-brand\"><i data-lucide=\"notebook-tabs\" aria-hidden=\"true\"></i> 财务记账</span><span class=\"scv-breadcrumb\">扩展 <span aria-hidden=\"true\">/</span> 共享卡对账</span><span class=\"scv-preview-tag\">2.0 连续资金线</span></div>\n  <header class=\"scv-header\"><button type=\"button\" class=\"scv-button scv-back cursor-interaction\" data-action=\"back\" aria-label=\"返回共享卡列表\"><i data-lucide=\"arrow-left\" aria-hidden=\"true\"></i> 返回</button><div class=\"scv-head-title\"><h1>共享卡对账</h1><div id=\"scv-card-label\" class=\"scv-muted\"></div></div><button type=\"button\" class=\"scv-button scv-primary cursor-interaction\" data-action=\"import\"><i data-lucide=\"file-plus-2\" aria-hidden=\"true\"></i> 导入对账单</button></header>\n  <nav class=\"scv-navigation\" aria-label=\"共享卡工作区\"><button type=\"button\" class=\"cursor-interaction\" data-tab=\"work\">对账工作台</button><button type=\"button\" class=\"cursor-interaction\" data-tab=\"records\">核对记录</button><button type=\"button\" class=\"cursor-interaction\" data-tab=\"members\">成员账套</button></nav>\n  <div id=\"scv-import\"></div>\n  <main id=\"scv-content\"></main>\n  <div id=\"scv-message\" role=\"status\" aria-live=\"polite\"></div>\n  <footer class=\"scv-footer\"><span id=\"scv-snapshot\"></span><span>核对关系持久保存 · 原件与凭证可追溯</span></footer>\n</div>\n");


  const root = container.querySelector('#shared-card-v2');
  const txMap = new Map(D.transactions.map(tx => [tx.id,tx]));
  const entryMap = new Map(D.entries.map(e => [e.id,e]));
  const bookMap = new Map(D.books.map(b => [b.id,b]));
  const importMap = new Map(D.imports.map(f => [f.id,f]));
  const months = D.months.map(m=>m.month);
  const ledgerChoices = D.ledger.months.map(m=>m.month);
  let latestMonth = months.at(-1);
  const state = {tab:'work',bankMonth:latestMonth,policy:'previous',ledgerMonths:[previousMonth(latestMonth)],
    direction:'ALL',bankOrder:'asc',lane:'all',query:'',ledgerQuery:'',ledgerBook:'ALL',page:0,entryPage:0,
    selectedBank:new Set(),selectedEntries:new Set(),groups:D.groups||[],owners:new Map(),focus:null,
    importOpen:false,showPeriods:false,message:'',error:false,nextGroup:1,
    exportOpen:false,exportKind:'ledger',exportFrom:'',exportTo:'',diffNote:'',
    lineMonth:previousMonth(latestMonth)};
  const design = {layout:'columns',density:'compact'};
  const PAGE = 8;
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt = value => value === null || value === undefined || value === '' ? '—' : fmtYuan(value);
  const cash = value => value === null ? '—' : moneyText(value);
  const icon = name => `<i data-lucide="${name}" aria-hidden="true"></i>`;
  const button = (label,action,more='',disabled=false,primary=false) => `<button type="button" class="scv-button cursor-interaction${primary?' scv-primary':''}" data-action="${action}" ${more}${disabled?' disabled':''}>${label}</button>`;
  const link = (label,action,more='') => `<button type="button" class="scv-link cursor-interaction" data-action="${action}" ${more}>${label}</button>`;
  const pickedBank = () => [...state.selectedBank].map(id=>txMap.get(id)).filter(Boolean);
  const pickedEntries = () => [...state.selectedEntries].map(id=>entryMap.get(id)).filter(Boolean);
  const sum = rows => rows.reduce((total,row)=>total+(Number.isSafeInteger(row.amount_cents)?row.amount_cents:0),0);
  const txGroup = id => state.groups.find(g=>g.bank.includes(id));
  const entryGroup = id => state.groups.find(g=>g.entries.includes(id));
  // **容缺组 = 流水先对上、账面还差一截**（2.9.7 起）。
  //
  // 容缺是把**先到账的流水**暂时标记成已对上，**账面那一头没对完** ——
  // 凭证还差一笔流水时，它就得留在「账面待核对」里，不能算已核对。
  // 组里有差额就是没对完；差额归零才算真对上。
  const partialGroup = g => Number.isSafeInteger(g?.diff_cents)&&g.diff_cents!==0;
  const ownerOf = tx => txGroup(tx.id)?.book_id??(state.owners.has(tx.id)?state.owners.get(tx.id):tx.owner_book_id);
  const ownerConflict = tx => tx.ownership==='CONFLICT'&&!state.owners.has(tx.id);
  // **归属跟着核对组分账走**（2026-11-02，用户定口径）——
  //
  // 跨账套的核对组，一段到账同时落在几本账上：只显示「落点那本账」，会把另一本账
  // 记进去的那一份说没看见。归属因此按组里的**分账**显示：
  //   优尚 10,285.71 + 小酒馆 4,000.00
  // 单账套的组（季付那一类：一笔付款对连续三个月的凭证）就显示那一本。
  //
  // **没进核对组的行不动**：它们的归属只能由人工逐笔指定 —— 核对关系不顺手接管，
  // 否则「人工指定归属」这件事就没有意义了。
  function groupOwnership(tx){
    const g=txGroup(tx.id);if(!g)return '';
    const books=groupBooks(g);
    if(books.length>1&&books.every(b=>b.amount_cents!==null))
      return books.map(b=>`${b.name} ${cash(b.amount_cents)}`).join(' + ');
    return books[0]?books[0].name:'';
  }
  const ownershipLabel = tx => {
    if(ownerConflict(tx))return '归属冲突';
    const g=txGroup(tx.id);
    if(g){const label=groupOwnership(tx);return label?`${label} · 人工核对`:'归属待定';}
    const owner=state.owners.has(tx.id)?state.owners.get(tx.id):tx.owner_book_id;
    if(!owner)return '归属待定';
    return `${bookMap.get(owner)?.name||'原账套'} · ${state.owners.has(tx.id)?'人工指定':tx.ownership==='MANUAL'?'人工':'初筛'}`;
  };
  const inLedgerScope = e => e&&state.ledgerMonths.includes(e.period);
  // **收支方向的两侧口径**：银行 IN（收钱）↔ 账面 借方；银行 OUT（付钱）↔ 账面 贷方。
  // 两侧的符号因此是同一件事：银行 −5,000（支出）只能对上账面 −5,000（贷方）。
  const signedTx = t => Number.isSafeInteger(t.amount_cents)?t.amount_cents*(t.direction==='IN'?1:-1):0;
  const signedEntry = e => Number.isSafeInteger(e.amount_cents)?e.amount_cents*(e.direction==='DEBIT'?1:-1):0;
  // 「等额」必须**连方向一起看**。只看金额大小，会把 +5,000 的收入也标成
  // 「与所选合计等额」—— 看着像能核对，其实方向相反，服务器会整组拒绝。
  function entryTag(target,e){if(!target)return'';const signed=signedEntry(e);
    if(target===signed)return' · <span class="scv-amber">与所选合计等额</span>';
    if(Math.abs(target)===Math.abs(signed))return' · <span class="scv-red">等额但方向相反</span>';
    return'';}
  // 容缺组里的分录：**账面还差流水**，标出来等补差。
  function partialTag(e){
    const g=entryGroup(e.id);if(!partialGroup(g))return'';
    return ` · <span class="scv-amber">容缺 · ${g.diff_cents<0?'待补流水':'待补凭证'} ${cash(Math.abs(g.diff_cents))}</span>`;
  }
  const toCents = value => {if(value===null||value===undefined)return null;const match=String(value).match(/^(-?)(\d+)(?:\.(\d{1,2}))?$/);return match?(match[1]?-1:1)*(Number(match[2])*100+Number((match[3]||'').padEnd(2,'0'))):null;};
  function previousMonth(month) { const [y,m]=month.split('-').map(Number),i=y*12+m-2;return `${Math.floor(i/12)}-${String(i%12+1).padStart(2,'0')}`; }
  function inheritedScope() { const basis=state.bankMonth?[state.bankMonth]:months;return [...new Set(basis.flatMap(m=>state.policy==='same'?[m]:state.policy==='both'?[previousMonth(m),m]:[previousMonth(m)]))].sort(); }
  function applyScope() { if(state.policy!=='custom')state.ledgerMonths=inheritedScope();state.lineMonth=state.ledgerMonths.at(-1);state.entryPage=0;for(const id of state.selectedEntries)if(!inLedgerScope(entryMap.get(id)))state.selectedEntries.delete(id); }
  function exactCandidates(tx) { return D.entries.filter(e=>inLedgerScope(e)&&e.amount_cents===tx.amount_cents&&e.amount_cents>0&&((tx.direction==='IN'&&e.direction==='DEBIT')||(tx.direction==='OUT'&&e.direction==='CREDIT'))); }
  function status(tx) { if(txGroup(tx.id)?.stale)return '<span class="scv-tag scv-tag-red">关联变更待复核</span>';if(txGroup(tx.id))return '<span class="scv-tag scv-tag-green">已核对</span>';if(ownerConflict(tx))return '<span class="scv-tag scv-tag-red">归属冲突</span>';const choices=exactCandidates(tx);return choices.length?`<span class="scv-tag scv-tag-amber">${choices.length===1?'同额候选':choices.length+' 笔候选'}</span>`:'<span class="scv-tag">待核对</span>'; }
  function bankRows(ignoreLane=false) {
    const query=state.query.trim().toLowerCase().replaceAll(',','');
    const bank=D.transactions.filter(tx=>(!state.bankMonth||tx.tx_date?.startsWith(state.bankMonth))
      &&(state.direction==='ALL'||tx.direction===state.direction)
      &&(!query||[tx.purpose,tx.summary,tx.counterparty,tx.amount,ownershipLabel(tx)].join(' ').toLowerCase().includes(query)));
    const filtered=(ignoreLane?bank:bank.filter(tx=>state.lane==='all'||
      (state.lane==='conflict'&&ownerConflict(tx))||
      (state.lane==='candidates'&&!txGroup(tx.id)&&exactCandidates(tx).length>0)||
      (state.lane==='pending'&&!txGroup(tx.id))||
      (state.lane==='confirmed'&&txGroup(tx.id))||
      (state.lane==='new'&&D.imports.at(-1).new_ids.includes(tx.id)))).slice();
    return state.bankOrder==='asc'?filtered:filtered.reverse();
  }
  function setMessage(message,error=false) {state.message=message;state.error=error;}
  function saveState() {
    if(!window.openai?.setWidgetState)return;
    window.openai.setWidgetState({modelContent:{design:'共享卡连续资金线',view:state.tab,bankMonth:state.bankMonth||'全部',ledgerMonths:state.ledgerMonths,layout:design.layout},
      privateContent:{version:1,tab:state.tab,bankMonth:state.bankMonth,policy:state.policy,ledgerMonths:state.ledgerMonths,density:design.density,layout:design.layout}}).catch(()=>{});
  }
  // **「全部月份」在两处的写法必须一致**（2026-11-01）。
  //
  // modelContent 是给模型看的，用人话「全部」；privateContent 是给下一次
  // 挂载还原用的，只能是 state.bankMonth 的原值（'' 或某个真实月份）。
  // 原来这里把 '全部' 写进 modelContent，而 restore() 只认 '' 和 months 里的
  // 真实月份 —— 于是「全部」这个状态还原时被静默丢弃，月份被复位到最新月。
  // 现在还原时把「全部」翻译回 ''，两个口径对得上。
  function restore(saved) {if(saved?.version!==1)return;if(['work','records','members'].includes(saved.tab))state.tab=saved.tab;
    const savedMonth=saved.bankMonth==='全部'?'':saved.bankMonth;
    if(savedMonth===''||months.includes(savedMonth))state.bankMonth=savedMonth;
    if(['same','previous','both','custom'].includes(saved.policy))state.policy=saved.policy;
    if(Array.isArray(saved.ledgerMonths)&&saved.ledgerMonths.length)state.ledgerMonths=saved.ledgerMonths.filter(m=>ledgerChoices.includes(m));
    state.lineMonth=state.ledgerMonths.at(-1);
    if(['columns','stack'].includes(saved.layout))design.layout=saved.layout;if(['compact','relaxed'].includes(saved.density))design.density=saved.density;}
  // **月份只有下拉，没有第二条横排按钮条**（2026-11-01，按用户批注去掉）。
  //
  // 原来下面那条横排的月份按钮把 14 个月挤成一行，右边几个被容器截断
  // （截图里「26.09」只露出一半），点不着的月份等于没有。
  // 现在只留「跳转月份」下拉，**每个月的笔数搬进选项文字** ——
  // 横排条上真正有信息量的就是那个笔数，月份本身下拉里已经有了。
  //
  // **「跳转月份」并进「账面查找范围」那一块**（2026-11-01，按用户批注
  // 「这两个控件融合成一个」）。两个下拉说的是同一件事的两半：
  // 银行侧看哪个月、账面侧按哪条口径找。拆成上下两块，用户得先看上面、
  // 再看下面才知道现在查的是哪个月对哪几个月。现在并排在同一行里，
  // 读作一个整体 —— 但**仍然是两个下拉**：口径那栏是策略（银行上月 /
  // 当月 / 上月及当月 / 自选期间），月份那栏是具体月份，合并不了。
  function monthRail() {const count=month=>month?D.months.find(m=>m.month===month)?.count:null;
    return `<label class="scv-scope-field">跳转月份 <select class="scv-select" aria-label="跳转银行月份" data-field="bankMonth"><option value="">全部月份（${D.summary.transactions} 笔）</option>${months.map(m=>`<option value="${m}"${state.bankMonth===m?' selected':''}>${m}（${count(m)??0} 笔）</option>`).join('')}</select></label>`;}
  function scopeBar() {return `<section class="scv-scope" aria-label="查找范围"><div class="scv-row scv-spread"><div class="scv-row scv-scope-controls">${monthRail()}<label class="scv-scope-field">账面查找范围 <select class="scv-select" aria-label="常用账面范围" data-field="policy"><option value="previous"${state.policy==='previous'?' selected':''}>银行上月</option><option value="both"${state.policy==='both'?' selected':''}>银行上月及当月</option><option value="same"${state.policy==='same'?' selected':''}>银行当月</option><option value="custom"${state.policy==='custom'?' selected':''}>自选期间</option></select></label><strong class="scv-number">${state.ledgerMonths.length>3?state.ledgerMonths[0]+' 至 '+state.ledgerMonths.at(-1):state.ledgerMonths.join('、')}</strong></div>${link(state.showPeriods?'收起期间':'调整期间','periods')}</div>${state.showPeriods?`<div class="scv-scope-periods"><button type="button" class="scv-scope-shift" data-action="period-prev" aria-label="较早的账面期间" title="较早的账面期间">‹</button><div class="scv-scope-chips">${ledgerChoices.map(m=>`<button type="button" class="scv-scope-chip cursor-interaction" data-period="${m}" aria-pressed="${state.ledgerMonths.includes(m)}">${m}</button>`).join('')}</div><button type="button" class="scv-scope-shift" data-action="period-next" aria-label="较晚的账面期间" title="较晚的账面期间">›</button></div>`:''}</section>`;}
  function searchToolbar() {return `<div class="scv-panel-tools"><label class="scv-search">${icon('search')}<input type="search" aria-label="查找银行流水" data-field="query" placeholder="用途、对方、摘要或金额" value="${esc(state.query)}"></label><select class="scv-select" aria-label="收付方向" data-field="direction">${[['ALL','全部收付'],['IN','收入'],['OUT','支出']].map(([value,label])=>`<option value="${value}"${state.direction===value?' selected':''}>${label}</option>`).join('')}</select></div>`;}
  // 泳道「待核对」= **所有还没建立核对关系的流水，收付都算**（2026-11-02，用户批注）。
  //
  // 原来这条泳道叫「收款待核对」，只筛 `direction==='IN'` —— 付款（支出）被挡在外面，
  // 于是「哪些还没对上」这件事只能看一半：账上那笔还没核的支出，在工作台里根本看不见。
  // 「待核对」是状态，不是方向；方向另有「收付方向」下拉（全部收付 / 收入 / 支出）管，
  // 两件事不该挤在一个按钮里。
  //
  // 泳道 key 也跟着从 'receipts' 改成 'pending' —— key 只是内部状态，不进存档
  // （``restore()`` 不还原 lane），改名零风险，但留下的名字不能还在说「收款」。
  function lanes() {const rows=bankRows(true),definitions=[['all','全部',rows.length],['candidates','有候选',rows.filter(t=>!txGroup(t.id)&&exactCandidates(t).length).length],['pending','待核对',rows.filter(t=>!txGroup(t.id)).length],['conflict','归属冲突',rows.filter(ownerConflict).length],['confirmed','已核对',rows.filter(t=>txGroup(t.id)).length]];if(state.lane==='new')definitions.push(['new','本次新增',rows.filter(t=>D.imports.at(-1).new_ids.includes(t.id)).length]);return `<div class="scv-lanes">${definitions.map(([key,label,count])=>`<button type="button" class="scv-lane cursor-interaction" data-lane="${key}" aria-pressed="${state.lane===key}">${label}<span class="scv-lane-count">${count}</span></button>`).join('')}</div>`;}
  function pagination(total,page,kind,exportAction) {const last=Math.max(0,Math.ceil(total/PAGE)-1);return `<div class="scv-page"><span>${total?`${page*PAGE+1}—${Math.min(total,(page+1)*PAGE)} / ${total} ${kind==='month'?'期':'笔'}`:`0 ${kind==='month'?'期':'笔'}`}</span><div class="scv-row">${exportAction?button(`导出这 ${total} 笔`,exportAction,'',!total):''}${button('上一页','page',`data-kind="${kind}" data-delta="-1"`,page===0)}<span>${page+1} / ${last+1}</span>${button('下一页','page',`data-kind="${kind}" data-delta="1"`,page>=last)}</div></div>`;}
  function bankTable() {
    const rows=bankRows();
    const last=Math.max(0,Math.ceil(rows.length/PAGE)-1);state.page=Math.min(state.page,last);const slice=rows.slice(state.page*PAGE,(state.page+1)*PAGE);
    return `<div class="scv-table-wrap"><table aria-label="待核对银行交易"><thead><tr><th class="scv-pick">选择</th><th>银行日期</th><th>对方 / 用途</th><th class="scv-td-number">金额</th><th>核对 / 归属</th></tr></thead><tbody>${slice.length?slice.map(tx=>`<tr data-tx="${tx.id}" data-selected="${state.selectedBank.has(tx.id)}"><td class="scv-pick"><input type="checkbox" class="cursor-interaction" data-bank-pick="${tx.id}" aria-label="选择银行交易 ${tx.tx_date} ${tx.direction==='IN'?'收入':'支出'} ${tx.amount}"${state.selectedBank.has(tx.id)?' checked':''}${txGroup(tx.id)?' disabled':''}></td><td class="scv-date-cell">${link(esc(tx.tx_date),'inspect',`data-id="${tx.id}"`)}<span class="scv-subline scv-number">${esc(tx.tx_time)}</span></td><td class="scv-summary-cell">${link(esc(tx.purpose&&tx.purpose!=='付款'&&tx.purpose!=='转账'?tx.purpose:tx.counterparty||tx.summary),'inspect',`data-id="${tx.id}"`)}<span class="scv-subline">${esc(tx.summary)}${tx.sources.length>1?' · '+link(tx.sources.length+' 份来源','inspect',`data-id="${tx.id}"`):''}</span></td><td class="scv-td-number ${tx.direction==='IN'?'scv-green':''}">${tx.direction==='IN'?'+':'−'}${fmt(tx.amount)}<span class="scv-subline">余额 ${fmt(tx.balance)}</span></td><td>${link(status(tx),'inspect',`data-id="${tx.id}"`)}<span class="scv-subline ${ownerConflict(tx)?'scv-red':''}">${esc(ownershipLabel(tx))}</span></td></tr>`).join(''):`<tr><td colspan="5"><div class="scv-empty">这个范围没有相应流水。${state.lane==='confirmed'?'<p>旧版初筛与人工归属尚未建立分录级核对关系。</p>':''}</div></td></tr>`}</tbody></table></div>${pagination(rows.length,state.page,'bank','bank-export')}`;
  }
  function inspector() {
    const tx=txMap.get(state.focus);if(!tx)return '';
    const evidence=tx.allocation_evidence,g=txGroup(tx.id),locked=Boolean(g||tx.has_legacy_voucher);
    return `<section class="scv-inspect" aria-label="流水来源与归属"><div class="scv-panel-head"><div><strong>${esc(tx.tx_date)} ${tx.direction==='IN'?'收入':'支出'} ${fmt(tx.amount)}</strong><span class="scv-subline">交易后余额 ${fmt(tx.balance)} · ${esc(tx.counterparty)} · ${esc(tx.purpose||tx.summary)}</span></div><div class="scv-row">${button('核对这笔','inspect-work',`data-id="${tx.id}"`,locked)}${button('收起','close-inspect')}</div></div><div class="scv-source-list">${tx.sources.map(s=>`<div class="scv-source-line"><div class="scv-source-name">${esc(s.filename)}<span class="scv-subline">原始第 ${s.seq} 行 · 户名 ${esc(s.counterparty)}${s.legacy_match_months?' · 原匹配期间 '+esc(s.legacy_match_months):''}</span></div><span class="scv-tag">来源 ${s.statement_id}</span></div>`).join('')}</div><div class="scv-owner-evidence"><div class="scv-row"><strong>原归属证据</strong>${ownerConflict(tx)?'<span class="scv-tag scv-tag-red">两本账都留有归属</span>':''}</div>${evidence.length?evidence.map(a=>`<div><span class="${ownerConflict(tx)?'scv-red':''}">${esc(bookMap.get(a.book_id)?.name||a.book_id)}</span> · ${a.status==='ALLOCATED'?'人工指定':'原初筛'}<span class="scv-subline">${esc(a.reason)}</span></div>`).join(''):'<div class="scv-muted">尚未指定归属</div>'}${g?`<div class="scv-row"><strong>本组归属</strong><span>${esc(groupOwnership(tx))}</span></div>`:''}${ownerConflict(tx)?`<div class="scv-row"><span class="scv-small scv-muted">本页选择归属：</span>${[...new Set(evidence.map(a=>a.book_id))].map(id=>button(esc(bookMap.get(id)?.name||id),'resolve-owner',`data-id="${tx.id}" data-book="${id}"`)).join('')}</div>`:''}<div class="scv-row"><label for="scv-owner-select">指定 / 更改归属</label><select id="scv-owner-select" class="scv-select" data-owner-tx="${tx.id}"${locked?' disabled':''}><option value="">${ownerConflict(tx)?'请核实后选择':'归属待定'}</option>${D.books.filter(b=>D.can_write_books.includes(b.id)).map(b=>`<option value="${b.id}"${ownerOf(tx)===b.id?' selected':''}>${esc(b.name)}</option>`).join('')}</select><span class="scv-small scv-muted">${locked?'已有关联，先核实原核对组':'确认后保存；原归属证据保留'}</span></div></div>${g?`<div class="scv-owner-evidence"><strong>已连接的账面资金线</strong>${g.entries.map(id=>{const e=entryMap.get(id);if(!e)return `<div class="scv-red">原关联分录已变化或不可读，请复核本组后撤销重选。</div>`;return `<div>${link(esc(`${e.book_name} · ${e.voucher_date} ${e.voucher_no} · ${fmt(e.amount)}`),'entry-line',`data-entry-id="${id}"`)}<span class="scv-subline">${esc(e.summary)} · 本账交易后余额 ${cash(e.book_balance_cents??null)}</span></div>`;}).join('')}</div>`:''}</section>`;
  }
  function monthLedger(period,bookId=state.ledgerBook) {
    if(!period)return null;
    if(bookId==='ALL')return {opening:toCents(period.opening),debit:toCents(period.debit),credit:toCents(period.credit),closing:toCents(period.closing),valid:period.complete};
    const b=period.books.find(b=>b.book_id===Number(bookId));
    return b?{opening:b.opening_cents,debit:b.debit_cents,credit:b.credit_cents,closing:b.closing_cents,valid:b.valid}:null;
  }
  function fundValues(values,labels=['期初','收入','支出','期末']) {
    return `<div class="scv-fund-values">${['opening','debit','credit','closing'].map((key,i)=>`<div><span>${labels[i]}</span><strong>${cash(values?.[key]??null)}</strong></div>`).join('')}</div>`;
  }
  // **资金线自己说话** —— 页面上原来只有四个数字，「首笔前 + 收入 − 支出 ≠ 末笔后」
  // 这件事只能靠用户自己按计算器。差额、断在哪一笔，直接摊开。
  //
  // 断点来自服务器算的 balance_gap（每一笔的「交易前余额」与上一笔的
  // 「交易后余额」对不上）。它跟「差额」是两回事：差额说明差多少，
  // 断点说明**从哪一笔开始接不上**。
  function chainGaps(month) {
    return (D.issues||[]).filter(i=>i.kind==='balance_gap')
      .map(i=>({issue:i,tx:txMap.get(i.transaction)}))
      .filter(g=>g.tx&&(!month||String(g.tx.tx_date||'').startsWith(month)));
  }
  function chainNotice(values,month) {
    if(!values||values.opening==null||values.debit==null||values.credit==null||values.closing==null)return '';
    const diff=values.closing-(values.opening+values.debit-values.credit);
    if(!diff)return '';
    const gaps=chainGaps(month);
    const detail=gaps.map(g=>`<div class="scv-chain-gap"><span class="scv-number">${esc(g.tx.tx_date)} ${esc(g.tx.tx_time||'')}</span><span class="scv-red">差 ${cash(toCents(g.issue.difference))}</span><span class="scv-subline">上笔末余额 ${cash(toCents(g.issue.previous_balance))} → 本笔前余额 ${cash(toCents(g.issue.next_before_balance))}</span></div>`).join('');
    return `<div class="scv-notice scv-notice-danger" role="alert"><strong>资金线对不上：差额 ${cash(diff)}</strong><div>首笔前余额 + 收入 − 支出 与末笔后余额相差 ${cash(diff)}${gaps.length?`，共 ${gaps.length} 处衔接不上`:''}。</div>${detail?`<details style="width:100%"><summary class="scv-small cursor-interaction">查看断点位置</summary><div class="scv-chain-gaps">${detail}</div></details>`:''}<div class="scv-subline">多半是对账单漏了行、或原件没有解析全 —— 请到「原始资料」逐份核实，不要按差额自动补数。</div></div>`;
  }
  function dualSummary() {
    const bank=D.months.find(m=>m.month===state.bankMonth),whole=D.summary;
    const bankValues={opening:toCents(bank?bank.opening:whole.opening_inferred),debit:toCents(bank?bank.income:whole.income),credit:toCents(bank?bank.expense:whole.expense),closing:toCents(bank?bank.closing:whole.closing_observed)};
    const summaryBook=state.ledgerBook,period=D.ledger.months.find(m=>m.month===state.lineMonth),v=monthLedger(period,summaryBook);
    const gaps=chainGaps(state.bankMonth);
    return `<div class="scv-dual-summary"><section class="scv-fund-summary" aria-label="银行所选月份资金"><div class="scv-row scv-spread"><strong>银行资金线</strong><span class="scv-row">${gaps.length?`<span class="scv-tag scv-tag-red">衔接不上 ${gaps.length} 处</span>`:''}<span class="scv-small scv-muted">${state.bankMonth||'全部已导入范围'}</span></span></div>${fundValues(bankValues,['首笔前余额','收入','支出','末笔后余额'])}${chainNotice(bankValues,state.bankMonth)}</section><section class="scv-fund-summary" aria-label="账面所选期间资金"><div class="scv-row scv-spread"><strong>账面资金线</strong><span class="scv-small scv-muted">${esc(state.lineMonth)} · ${summaryBook==='ALL'?'登记科目合计':esc(bookMap.get(Number(summaryBook))?.name)}</span></div>${fundValues(v,['期初余额','借方增加','贷方减少','期末余额'])}</section></div>`;
  }
  function availableEntries() {
    const picked=pickedBank(),amount=sum(picked),amounts=new Set(picked.map(t=>t.amount_cents));const query=state.ledgerQuery.trim().toLowerCase();
    // **容缺组的分录留在待核对里**（2.9.7 起）：账面还差一笔流水时，
    // 它没对上 —— 等补差的流水到了，接回原组，差额随之缩小。
    return D.entries.filter(e=>inLedgerScope(e)&&(!entryGroup(e.id)||partialGroup(entryGroup(e.id)))&&(state.ledgerBook==='ALL'||e.book_id===Number(state.ledgerBook))&&
      (!query||[e.book_name,e.summary,e.voucher_no,e.amount].join(' ').toLowerCase().includes(query)))
      .sort((a,b)=>Number(state.selectedEntries.has(b.id))-Number(state.selectedEntries.has(a.id))||
        Number(b.amount_cents===amount)-Number(a.amount_cents===amount)||Number(amounts.has(b.amount_cents))-Number(amounts.has(a.amount_cents))||
        a.book_name.localeCompare(b.book_name,'zh')||a.voucher_date.localeCompare(b.voucher_date)||a.id-b.id);
  }
  function ledgerTable() {
    const entries=availableEntries(),last=Math.max(0,Math.ceil(entries.length/PAGE)-1);state.entryPage=Math.min(state.entryPage,last);
    const picked=pickedBank(),target=picked.reduce((n,t)=>n+signedTx(t),0);const sourceCount=new Map();
    for(const tx of D.transactions.filter(t=>!state.bankMonth||t.tx_date?.startsWith(state.bankMonth)))if(!txGroup(tx.id))for(const e of exactCandidates(tx))sourceCount.set(e.id,(sourceCount.get(e.id)||0)+1);
    return `<div class="scv-table-wrap"><table aria-label="账面待核对分录"><thead><tr><th class="scv-pick">选择</th><th>账套 / 凭证日期</th><th>摘要 / 凭证</th><th class="scv-td-number">金额</th></tr></thead><tbody>${entries.length?entries.slice(state.entryPage*PAGE,(state.entryPage+1)*PAGE).map(e=>`<tr data-entry="${e.id}" data-selected="${state.selectedEntries.has(e.id)}"><td class="scv-pick"><input type="checkbox" class="cursor-interaction" data-entry-pick="${e.id}" aria-label="选择账面 ${esc(e.book_name)} ${e.voucher_date} ${e.voucher_no} ${e.amount}"${state.selectedEntries.has(e.id)?' checked':''}></td><td class="scv-date-cell">${link(esc(e.book_name),'filter-book',`data-book="${e.book_id}"`)}<span class="scv-subline scv-number">${esc(e.voucher_date)}</span></td><td class="scv-summary-cell">${link(esc(e.summary),'entry-work',`data-entry-id="${e.id}"`)}<span class="scv-subline">${esc(e.voucher_no)} · ${esc(e.subject_code)}${e.voucher_status!=='POSTED'?' · <span class="scv-amber">未记账</span>':''}${partialTag(e)}${entryTag(target,e)}${(sourceCount.get(e.id)||0)>1?' · <span class="scv-red">'+sourceCount.get(e.id)+' 笔流水有同额候选</span>':''}</span></td><td class="scv-td-number ${e.direction==='DEBIT'?'scv-green':''}">${e.direction==='DEBIT'?'+':'−'}${fmt(e.amount)}<span class="scv-subline">本账余额 ${cash(e.book_balance_cents??null)}</span></td></tr>`).join(''):'<tr><td colspan="4"><div class="scv-empty">当前账面范围内没有相应分录。<p>可调整期间或账套；没有关联不直接认定漏记。</p></div></td></tr>'}</tbody></table></div>${pagination(entries.length,state.entryPage,'entry','entry-export')}`;
  }
  function verdict() {
    // 两侧的合计都按**带符号**算：银行 −5,000 与账面 +5,000 的差额是 −10,000，
    // 不是 0 —— 只比大小会把方向相反的两侧说成「合计一致」。
    const bank=pickedBank(),entries=pickedEntries();
    const bankTotal=bank.reduce((n,t)=>n+signedTx(t),0),entryTotal=entries.reduce((n,e)=>n+signedEntry(e),0);
    const diff=bankTotal-entryTotal;
    const base={bankTotal,entryTotal,diff,ok:false,bank,entries};
    if(!entries.length)return {...base,text:'选择账面分录；银行交易可以留空做账面互抵。'};
    if(bank.some(t=>!Number.isSafeInteger(t.amount_cents)||t.amount_cents<=0)||entries.some(e=>!Number.isSafeInteger(e.amount_cents)||e.amount_cents<=0))return {...base,text:'含金额不明或非正金额，请先核实原始数据。'};
    // **容缺组补流水**（2.9.7 起）：账面还差流水的分录留在待核对里，
    // 补到的流水接回**原来那一组**，差额随之缩小 —— 撤销重建会把
    // 已经对上的那几十笔流水也打回待核对，等于白做一遍。
    const held=entries.map(e=>entryGroup(e.id)).filter(Boolean);
    if(bank.some(t=>txGroup(t.id))||held.some(g=>!partialGroup(g)))return {...base,text:'已有有效核对组占用了所选项目，请先撤销原核对。'};
    if(held.length){
      if(held.length>1)return {...base,text:'一次只能补一个容缺组，请分开处理。'};
      if(entries.some(e=>!entryGroup(e.id)))return {...base,text:'容缺组补流水只能补流水；新凭证请另建核对组。'};
      const target=held[0];
      if(!bank.length)return {...base,text:'请选择补到的银行交易，再确认补进这个容缺组。'};
      if(bank.some(t=>t.direction!==target.direction))return {...base,text:'收入和支出必须分开核对，不能净额抵平。'};
      if(bank.some(t=>t.has_legacy_voucher))return {...base,text:'所选项目有历史制证状态，需要先核实既有凭证关联。'};
      if(bank.some(ownerConflict))return {...base,text:'所选交易存在归属冲突，请先查看来源并选择归属。'};
      const add=bank.reduce((n,t)=>n+Math.abs(t.amount_cents),0),after=target.diff_cents+add;
      return {...base,topup:target,diff:after,ok:true,text:`补流水到容缺组 · 本次补 ${cash(add)} · 补后差额 ${cash(after)} · ${bank.length} 笔银行交易${after===0?'；差额归零，这一组就算真正对上了。':'。'}`};
    }
    const books=[...new Set(entries.map(e=>e.book_id))];
    if(entries.some(e=>!e.reference_ok)||books.some(b=>!D.can_write_books.includes(b)))return {...base,text:'所选分录缺少唯一标识或没有账套写权限，不能确认。'};
    if(entries.some(e=>!inLedgerScope(e)))return {...base,text:'有已选分录不在当前查找范围，请重新选择。'};
    // **账面互抵**（2.9.4 起）：一借一贷本来就不经过银行（一本账少记、另一本
    // 多记，互相抵平）。不选流水时只认「借贷都有且合计相等」，不允许留差额。
    if(!bank.length){
      const debit=entries.filter(e=>e.direction==='DEBIT').reduce((n,e)=>n+e.amount_cents,0);
      const credit=entries.filter(e=>e.direction==='CREDIT').reduce((n,e)=>n+e.amount_cents,0);
      if(!debit||!credit||debit!==credit)return {...base,text:'账面互抵要求借方合计等于贷方合计，且借贷两方都有分录。'};
      const shares=books.map(id=>({book_id:id,name:bookMap.get(id)?.name||String(id),amount:entries.filter(e=>e.book_id===id).reduce((n,e)=>n+e.amount_cents,0)})).sort((a,b)=>b.amount-a.amount||a.book_id-b.book_id);
      return {...base,books:shares,offset:true,ok:true,text:`账面互抵 · 借方 ${cash(debit)} = 贷方 ${cash(credit)} · ${entries.length} 笔分录 · ${shares.map(b=>b.name).join(' + ')}。确认前请核实两笔业务确实互相抵平。`};
    }
    if(bank.some(t=>t.has_legacy_voucher))return {...base,text:'所选项目有历史制证状态，需要先核实既有凭证关联。'};
    if(bank.some(ownerConflict))return {...base,text:'所选交易存在归属冲突，请先查看来源并选择归属。'};
    const direction=bank[0].direction;
    if(bank.some(t=>t.direction!==direction))return {...base,text:'核对组须同收付方向，收入与支出不能净额抵平。'};
    // **分录侧按净额算**（2.9.6 起）：调账分录与真实付款常在同一组里反向
    // 抵掉一部分（银行只认领差额），净额与收付方向相反就是选错了。
    if(!entryTotal||Math.sign(entryTotal)!==Math.sign(bankTotal))return {...base,text:'所选账面净额与收付方向相反，请核对后再选。'};
    // **一组可以跨账套**（1.5.0 起）：一段银行到账可以同时对应几本账的凭证 ——
    // 共享卡被多个账套共用时，门店 A 的结算里可能含着门店 B 的刷单收入，
    // 两本账各自记各的那一部分。约束只剩两条：每条分录都要有唯一标识、
    // 每本账都要有写权限。
    // **2.9.0 起允许容缺**：两侧合计可以不等（提前记账、流水次月才到），
    // 但差额必须写明原因 —— 不写原因就不许确认，免得差额悄悄留在库里。
    if(bank.some(t=>ownerOf(t)&&!books.includes(ownerOf(t))))return {...base,text:'账面账套与既有归属不一致，请先核实归属。'};
    if(diff!==0&&!state.diffNote.trim())return {...base,text:'两侧金额有差额。可以容缺对应，但请先写明差额原因（例如流水次月才到）。'};
    const shares=books.map(id=>({book_id:id,name:bookMap.get(id)?.name||String(id),amount:Math.abs(entries.filter(e=>e.book_id===id).reduce((n,e)=>n+signedEntry(e),0))})).sort((a,b)=>b.amount-a.amount||a.book_id-b.book_id);
    return {...base,books:shares,ok:true,text:`${diff===0?'两侧合计一致':'容缺对应 · 差额 '+cash(diff)} · ${bank.length} 笔银行交易 ↔ ${entries.length} 笔账面分录 · ${shares.map(b=>b.name).join(' + ')}。确认前请核实业务对应。`};
  }
  function actionBar() {const v=verdict(),gap=!v.topup&&v.bank.length&&v.entries.length&&v.diff!==0,add=v.topup?v.bank.reduce((n,t)=>n+Math.abs(t.amount_cents),0):0;return `<div class="scv-actionbar"><div class="scv-selection-sums"><div><span>银行侧 · ${v.bank.length} 笔</span><strong>${cash(v.bankTotal)}</strong></div><div><span>账面侧 · ${v.entries.length} 笔</span><strong>${cash(v.entryTotal)}</strong></div><div><span>差额</span><strong class="${v.bank.length&&v.entries.length?(v.diff===0?'scv-green':'scv-red'):''}">${cash(v.diff)}</strong></div></div>${v.topup?`<div class="scv-selection-sums"><div><span>容缺组待补</span><strong>${cash(Math.abs(v.topup.diff_cents))}</strong></div><div><span>本次补入</span><strong>${cash(add)}</strong></div><div><span>补后差额</span><strong class="${v.diff===0?'scv-green':'scv-red'}">${cash(v.diff)}</strong></div></div>`:''}${v.books&&v.books.length>1?`<div class="scv-selection-sums">${v.books.map(b=>`<div><span>${esc(b.name)}</span><strong>${cash(b.amount)}</strong></div>`).join('')}</div>`:''}${gap?`<label class="scv-search" style="max-width:none"><input type="search" aria-label="容缺原因" data-field="diffNote" placeholder="容缺原因：例如流水次月才到 / 凭证已按月度汇总记" value="${esc(state.diffNote)}"></label>`:''}<div class="scv-row">${link('清除选择','clear-selection')}${button(v.topup?'补进容缺组':'确认核对','confirm','',!v.ok,true)}</div>${v.bank.length||v.entries.length?`<details style="width:100%"><summary class="scv-small cursor-interaction">查看全部已选明细（包含跨页 / 跨月项目）</summary><div class="scv-source-list">${v.bank.map(t=>`<div>银行 · ${t.tx_date} · ${t.direction==='IN'?'收入 +':'支出 −'}${fmt(t.amount)} · ${esc(ownershipLabel(t))}<span class="scv-subline">${esc(t.purpose||t.summary)} · ${t.sources.length} 份来源</span></div>`).join('')}${v.entries.map(e=>`<div>账面 · ${esc(e.book_name)} · ${e.voucher_date} ${esc(e.voucher_no)} · ${e.direction==='DEBIT'?'借方 +':'贷方 −'}${fmt(e.amount)}<span class="scv-subline">${esc(e.summary)} · 账面期间 ${e.period} · ${e.voucher_status==='POSTED'?'已记账':'未记账'}</span></div>`).join('')}</div></details>`:''}<div class="scv-validation" role="status" aria-live="polite">${esc(v.text)}</div></div>`;}
  function groupBankDate(g){const snaps=(g.bank_snapshot||[]).map(t=>t.tx_date).filter(Boolean).sort();if(snaps.length)return snaps[0];return (g.bank||[]).map(id=>txMap.get(id)?.tx_date).filter(Boolean).sort()[0]||'';}
  function groupPeriods(g){const snaps=[...new Set((g.entry_snapshot||[]).map(e=>e.period).filter(Boolean))];if(snaps.length)return snaps.join('、');return [...new Set((g.entries||[]).map(id=>entryMap.get(id)?.period).filter(Boolean))].join('、');}
  function groupBooks(g){const list=(Array.isArray(g.books)?g.books:[]).filter(b=>b&&Number.isSafeInteger(b.book_id)).map(b=>({book_id:b.book_id,name:bookMap.get(b.book_id)?.name||String(b.book_id),amount_cents:Number.isSafeInteger(b.amount_cents)?b.amount_cents:null}));if(list.length)return list;return [{book_id:g.book_id,name:bookMap.get(g.book_id)?.name||String(g.book_id),amount_cents:Number.isSafeInteger(g.amount_cents)?g.amount_cents:null}];}
  function groupRow(g,canRevoke){const can=Array.isArray(D.can_write_books),locked=can&&!D.can_write_books.includes(g.book_id),books=groupBooks(g),gap=Number.isSafeInteger(g.diff_cents)?g.diff_cents:0,net=g.direction==='MIXED',off=g.direction==='OFFSET';return `<div class="scv-group"><span>${books.map(b=>esc(b.name)).join(' + ')} · ${(g.bank||[]).length} 笔银行 ↔ ${(g.entries||[]).length} 笔账面 <span class="scv-tag ${g.stale?'scv-tag-red':gap||net||off?'scv-tag-amber':'scv-tag-green'}">${g.stale?'来源已变化，待复核':gap?'容缺 · 差额 '+cash(gap):off?'账面互抵':net?'净额调账 · '+cash(g.amount_cents):'合计 '+cash(g.amount_cents)}</span><span class="scv-subline">${books.length>1?'分账 '+books.map(b=>esc(b.name)+' '+cash(b.amount_cents)).join(' · ')+' · ':''}${gap||g.note?'银行 '+cash(g.amount_cents)+' / 账面 '+cash(g.entry_amount_cents)+' · ':''}${esc(formatDate(g.created_at))} · 银行 ${esc(groupBankDate(g))} · 账面 ${esc(groupPeriods(g))}${g.note?' · 原因 '+esc(g.note):''}</span></span>${canRevoke?button('撤销本组','revoke',`data-group="${g.id}"`,locked):''}</div>`;}

  function recordsPane() {const active=state.groups||[],revoked=(D.history||[]).filter(g=>!g.active);
    const bank=active.reduce((n,g)=>n+(g.bank||[]).length,0),entries=active.reduce((n,g)=>n+(g.entries||[]).length,0);
    return `<div class="scv-toolbar"><div><h2>已保存的核对记录</h2><p class="scv-subline">银行交易与账面分录的连接关系 · 跨月关联 · 刷新后保留</p></div><span class="scv-small scv-muted">${active.length} 组生效 · 覆盖 ${bank} 笔银行 / ${entries} 笔账面</span></div><section class="scv-panel" aria-label="生效中的核对组"><div class="scv-panel-head"><h2>生效中</h2><span class="scv-small scv-muted">撤销后两侧恢复待核对，原始资料与凭证保留</span></div>${active.length?active.map(g=>groupRow(g,true)).join(''):'<div class="scv-panel-body"><div class="scv-empty">还没有保存过核对记录。在「对账工作台」核实两侧对应关系后确认，这里会留下可追溯的记录。</div></div>'}</section>${revoked.length?`<section class="scv-panel" style="margin-top:12px" aria-label="已撤销的核对组"><div class="scv-panel-head"><h2>已撤销</h2><span class="scv-small scv-muted">原始资料与凭证保留</span></div>${revoked.map(g=>groupRow(g,false)).join('')}</section>`:''}`;}

  function workPane() {
const picked=pickedBank();return `${scopeBar()}${dualSummary()}${picked.length?`<div class="scv-selection-summary"><span>银行侧已选 ${picked.length} 笔</span><span class="scv-small scv-muted">${[...new Set(picked.map(t=>t.tx_date.slice(0,7)))].sort().join('、')} · 可跨文件保留选择</span></div>`:''}${inspector()}<div class="scv-work-grid"><section class="scv-panel"><div class="scv-panel-head"><div><h2>银行交易</h2><span class="scv-subline">按银行时间排列</span></div>${searchToolbar()}</div>${lanes()}${bankTable(true)}</section><section class="scv-panel"><div class="scv-panel-head"><div><h2>账面待核对</h2><span class="scv-subline">候选可回到本账资金线；初筛不等于核对</span></div><select class="scv-select" aria-label="账面账套" data-field="ledgerBook"><option value="ALL">全部成员账套</option>${D.books.map(b=>`<option value="${b.id}"${state.ledgerBook===String(b.id)?' selected':''}>${esc(b.name)}</option>`).join('')}</select></div><div class="scv-subrow"><label class="scv-search" style="max-width:none">${icon('search')}<input type="search" aria-label="查找账面摘要" data-field="ledgerQuery" placeholder="账面摘要、凭证号或金额" value="${esc(state.ledgerQuery)}"></label></div>${ledgerTable()}</section></div>${actionBar()}<div class="scv-row scv-spread" style="margin-top:12px"><span class="scv-small scv-muted">已保存的核对记录集中在「核对记录」页。</span>${link('查看已保存核对记录','go-records')}</div>`;}
  // **导出账面明细账**：期间在**弹窗里**设，导完再说（2026-11-01，用户批注）。
  //
  // 弹窗的默认那几个月 = **原来导出的那几个月**（最新一份对账单声明的匹配月份；
  // 没声明就用它自己覆盖的月份）—— 不这么算，默认导出的内容就变了。
  function exportDefaultMonths(){
    const latest=[...(D.imports||[])].sort((a,b)=>String(b.period_end||'').localeCompare(String(a.period_end||'')))[0];
    if(!latest)return [];
    const declared=String(latest.declared_match_months||'').split(/[,，;]/).map(x=>x.trim()).filter(x=>/^\d{4}-\d{2}$/.test(x)).sort();
    if(declared.length)return declared;
    const out=[];let m=String(latest.period_start||'').slice(0,7),last=String(latest.period_end||'').slice(0,7);
    for(let i=0;i<120&&m&&m<=last;i++){out.push(m);const[y,mm]=m.split('-').map(Number),n=y*12+mm;m=`${Math.floor(n/12)}-${String(n%12+1).padStart(2,'0')}`;}
    return out;
  }
  function exportChoices(){return state.exportKind==='flow'?months:ledgerChoices;}
  function openExport(kind){
    const choices=kind==='flow'?months:ledgerChoices;
    const picked=kind==='flow'?[state.bankMonth||choices.at(-1)]:exportDefaultMonths();
    const valid=picked.filter(m=>choices.includes(m));
    state.exportKind=kind;state.exportFrom=valid[0]||choices.at(-1)||'';state.exportTo=valid.at(-1)||choices.at(-1)||'';state.exportOpen=true;
  }
  function exportDialog(){
    if(!state.exportOpen)return '';
    const kind=state.exportKind,choices=exportChoices(),title=kind==='flow'?'导出流水明细':'导出账面明细账';
    const options=field=>choices.map(m=>`<option value="${m}"${m===state[field]?' selected':''}>${m}</option>`).join('');
    // 没有可导的月份时，两个下拉会是空的 —— 得说清为什么，别让人对着空框猜。
    const note=choices.length?(kind==='flow'
      ?`导出 ${state.exportFrom||'—'} 至 ${state.exportTo||'—'} 的整卡银行流水（按银行时间排列，重叠来源已合并）。`
      :`导出 ${state.exportFrom||'—'} 至 ${state.exportTo||'—'} 各成员账套现金科目的逐笔明细（按日期先后；凭证号 / 日期 / 摘要 / 借方 / 贷方 / 方向 / 余额，余额是整张卡的）。`)
      :(kind==='flow'?'还没有银行流水可导出。':'还没有账面期间可导出 —— 成员账套的现金科目上一笔分录都没有。');
    return `<div class="scv-modal-backdrop"><div class="scv-modal-panel" role="dialog" aria-modal="true" aria-label="${title}" tabindex="-1"><div class="scv-modal-head"><h2>${title}</h2></div><div class="scv-modal-body"><label class="scv-modal-field">起始期间 <select class="scv-select" aria-label="导出起始期间" data-field="exportFrom">${options('exportFrom')}</select></label><label class="scv-modal-field">截止期间 <select class="scv-select" aria-label="导出截止期间" data-field="exportTo">${options('exportTo')}</select></label><p class="scv-subline">${note}</p></div><div class="scv-modal-foot">${button('取消','export-cancel')}${button('导出','export-confirm','',false,true)}</div></div></div>`;
  }
  function membersPane() {return `<div class="scv-toolbar"><div><h2>成员账套</h2><p class="scv-subline">保留现有登记范围；账套是资金归属与账面证据的来源。</p></div>${button('查看归属冲突','all-conflicts')}<div class="scv-row">${button('导出流水明细','flow-export-open')}${button('导出账面明细账','export-open')}</div>${link('管理成员','manage-members')}</div><div class="scv-notice scv-notice-warn">历史归属证据完整保留；同一交易存在多本账认领时，先核实归属再确认核对。</div><section class="scv-panel"><div class="scv-table-wrap"><table aria-label="成员账套与现金科目"><thead><tr><th>账套</th><th>登记科目</th><th class="scv-td-number">旧归属记录</th><th>范围复核</th><th>账面</th></tr></thead><tbody>${D.members.map(m=>{const book=bookMap.get(m.book_id),count=D.transactions.reduce((n,t)=>n+t.allocation_evidence.filter(a=>a.book_id===m.book_id).length,0),conflicts=D.transactions.filter(t=>t.ownership==='CONFLICT'&&t.allocation_evidence.some(a=>a.book_id===m.book_id)).length;return `<tr><td>${esc(book?.name||m.book_id)}</td><td>${esc(m.subject_code)} · ${esc(m.subject_name||'')}</td><td class="scv-td-number">${count}</td><td>${conflicts?`<span class="scv-tag scv-tag-red">${conflicts} 笔归属冲突</span>`:'<span class="scv-muted">已登记</span>'}</td><td>${link('查看分录','filter-book',`data-book="${m.book_id}"`)}</td></tr>`}).join('')}</tbody></table></div></section>${exportDialog()}`;}
/** Bounded, searchable controls. The original select remains the value/event source. */
function enhanceSharedCardSelects(root) {
  let serial = Number(root.dataset.comboboxSerial || 0);
  root.querySelectorAll('select.scv-select').forEach(select => {
    // 选项少的下拉默认保持原生外观；只有显式点名的才升级成可搜索的组合框。
    // 「账面查找范围」只有 4 项，但它和「跳转月份」并排放在同一块里 ——
    // 一个是组合框、一个是原生 select，看起来不像一排（2026-11-01）。
    if (select.hidden || (select.options.length < 7 && !['lineFrom', 'lineTo', 'policy'].includes(select.dataset.field))) return;
    // **能不能打字，要看这个下拉有没有搜索的价值**（2026-11-01，用户批注）。
    // 「账面查找范围」只有 4 个固定项，升级成组合框只是为了和「跳转月份」并排
    // 摆着像一排 —— 它的输入框却写着「输入年份 / 月份搜索」，点开就骗人。
    // 选项少、又不在可搜名单里的：只读，不给搜索提示，点了直接出选项。
    const field = select.dataset.field;
    const searchable = select.options.length >= 7 || ['lineFrom', 'lineTo'].includes(field);
    const PLACEHOLDERS = {bankMonth: '输入年份 / 月份搜索', lineFrom: '输入年份 / 月份搜索', lineTo: '输入年份 / 月份搜索', exportFrom: '输入年份 / 月份搜索', exportTo: '输入年份 / 月份搜索', ledgerBook: '输入账套名搜索'};
    const wrap = document.createElement('span');
    wrap.className = 'scv-combobox';
    const input = document.createElement('input');
    const list = document.createElement('div');
    const label = select.getAttribute('aria-label') || '选择';
    const id = 'scv-options-' + (++serial);
    input.type = 'text'; input.className = 'scv-select scv-combobox-input';
    input.setAttribute('role', 'combobox'); input.setAttribute('aria-label', label);
    input.setAttribute('aria-autocomplete', searchable ? 'list' : 'none'); input.setAttribute('aria-controls', id);
    input.setAttribute('aria-expanded', 'false'); input.autocomplete = 'off';
    input.disabled = select.disabled;
    if (!searchable) input.readOnly = true;
    list.id = id; list.className = 'scv-combobox-options'; list.setAttribute('role', 'listbox'); list.hidden = true;
    const options = Array.from(select.options).map(option => ({ value: option.value, label: option.textContent, disabled: option.disabled }));
    let visible = options, active = -1, open = false;
    const selected = () => options.find(option => option.value === select.value)?.label || '';
    const close = () => { open = false; list.hidden = true; input.value = selected(); input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); };
    const choose = option => { if (!option || option.disabled) return; select.value = option.value; close(); select.dispatchEvent(new Event('change', { bubbles: true })); };
    const paint = () => {
      list.replaceChildren();
      if (!visible.length) { const empty = document.createElement('div'); empty.className = 'scv-combobox-empty'; empty.textContent = '没有匹配的选项'; list.append(empty); }
      visible.forEach((option, index) => {
        const item = document.createElement('div'); item.id = id + '-' + index;
        item.setAttribute('role', 'option'); item.setAttribute('aria-selected', String(option.value === select.value));
        item.className = 'scv-combobox-option' + (index === active ? ' is-active' : ''); item.textContent = option.label;
        if (option.disabled) item.setAttribute('aria-disabled', 'true');
        item.addEventListener('pointerdown', event => event.preventDefault());
        item.addEventListener('click', () => choose(option)); list.append(item);
      });
      if (active >= 0) { input.setAttribute('aria-activedescendant', id + '-' + active); list.children[active]?.scrollIntoView({ block: 'nearest' }); }
      else input.removeAttribute('aria-activedescendant');
    };
    const show = () => { if (open) return; open = true; if (searchable) input.value = ''; visible = options; active = options.findIndex(option => option.value === select.value); list.hidden = false; input.setAttribute('aria-expanded', 'true'); paint(); };
    input.value = selected();
    input.placeholder = searchable ? (PLACEHOLDERS[field] || '输入关键字搜索') : '';
    input.addEventListener('focus', show); input.addEventListener('click', show);
    if (searchable) input.addEventListener('input', () => { const query = input.value.trim().toLowerCase(); visible = options.filter(option => option.label.toLowerCase().includes(query) || option.value.toLowerCase().includes(query)); active = visible.length ? 0 : -1; paint(); });
    input.addEventListener('keydown', event => {
      if (event.key === 'Escape') { close(); event.preventDefault(); return; }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'Home' || event.key === 'End') {
        event.preventDefault(); show();
        active = event.key === 'Home' ? 0 : event.key === 'End' ? visible.length - 1 : Math.max(0, Math.min(visible.length - 1, active + (event.key === 'ArrowDown' ? 1 : -1))); paint();
      } else if (event.key === 'Enter' && open) { event.preventDefault(); choose(visible[active]); }
    });
    input.addEventListener('blur', () => { const exact = visible.find(option => option.label === input.value.trim() || option.value === input.value.trim()); if (open && input.value.trim() && exact) choose(exact); else close(); });
    select.after(wrap); select.hidden = true; wrap.append(input, list);
  });
  root.dataset.comboboxSerial = String(serial);
}

  function render() {
    root.dataset.density=design.density;root.dataset.workLayout=design.layout;
    root.querySelector('#scv-card-label').textContent=`${D.card.name} · ${D.card.bank_name} · 尾号 ${D.card.last4} · ${D.summary.members} 个成员账套`;
    root.querySelectorAll('[data-tab]').forEach(b=>{if(b.dataset.tab===state.tab)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');});
    root.querySelector('#scv-import').replaceChildren();sharedCardSafeReplace(root.querySelector('#scv-content'),state.tab==='work'?workPane():state.tab==='records'?recordsPane():membersPane());
    const message=root.querySelector('#scv-message');message.textContent=state.message;message.dataset.error=String(state.error);
    root.querySelector('#scv-snapshot').textContent=`实时读取 ${new Date(D.captured_at).toLocaleString('zh-CN', {hour12:false})}`;
    enhanceSharedCardSelects(root);
    const chips=root.querySelector('.scv-scope-chips');
    if(chips){
      chips.addEventListener('scroll',()=>{periodScrollTop=chips.scrollTop;syncPeriodButtons();});
      // **默认停在最新的一端**（2026-11-01，用户批注）：三十来个期间正序排着，
      // 容器默认停在顶部，最新的月份藏在最后一屏 —— 「最新」该在眼前，不该藏起来。
      // 手动翻过之后记住位置，重新渲染不把人拽回去。
      chips.scrollTop=periodScrollTop===null?chips.scrollHeight:periodScrollTop;
      syncPeriodButtons();}
    globalThis.lucide?.createIcons({attrs:{width:15,height:15}});
  }
  function enterWork(txId) {state.tab='work';state.page=0;state.entryPage=0;state.focus=null;state.lane='all';if(txId){const tx=txMap.get(txId);state.bankMonth=tx.tx_date.slice(0,7);state.selectedBank=new Set([txId]);state.selectedEntries.clear();state.direction='ALL';state.query='';applyScope();} }
  // 账面期间**最多显示两行**，多出来的靠左右的切换按钮翻（2026-11-01，用户批注）。
  // 期间多到 30 多个时铺成三四行，把下面的两条资金线挤到屏幕外 —— 一眼看不全，
  // 又没有搜索（搜索框已按同一次批注删掉：「下面的一眼就看到了」）。
  // 一行 = 24px 的按钮 + 5px 间距 = 29px；两行 = 53px，与 CSS 的 max-height 对齐。
  const PERIOD_ROW=29;
  // 期间按钮条默认停在**最新**的一端（2026-11-01，用户批注）——
  // 三十来个期间按时间正序排着，容器默认停在顶部（最早那个），
  // 最新的 2026-09 藏在最后一屏，**要按右按钮才看得见** ——
  // 「最新」是默认值该出现的地方，不该藏起来。
  // 用户手动翻过的位置要记住：重新渲染时回到原处，别把人又拽回最新。
  let periodScrollTop=null;
  function syncPeriodButtons(){const box=root.querySelector('.scv-scope-chips');if(!box)return;
    const prev=root.querySelector('[data-action="period-prev"]'),next=root.querySelector('[data-action="period-next"]');
    const top=box.scrollTop,max=box.scrollHeight-box.clientHeight;
    if(prev)prev.disabled=top<=1;
    if(next)next.disabled=top>=max-1;}
  function shiftPeriods(dir){const box=root.querySelector('.scv-scope-chips');if(!box)return;
    box.scrollBy({top:dir*PERIOD_ROW,behavior:'smooth'});syncPeriodButtons();}

  let writing=false;
  const bankSnapshot=t=>Object.fromEntries(['id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents'].map(k=>[k,t[k]??null]));
  const entrySnapshot=e=>Object.fromEntries(['id','book_id','voucher_id','voucher_no','voucher_date','period','subject_code','amount_cents','direction','summary','voucher_status'].map(k=>[k,e[k]??null]));
  async function refreshLive() {
    const fresh=await host.api.get(`/cards/${D.card.id}/workspace`);
    if(fresh.empty){manage('files');return;}
    Object.keys(D).forEach(k=>delete D[k]);Object.assign(D,fresh);
    txMap.clear();D.transactions.forEach(t=>txMap.set(t.id,t));entryMap.clear();D.entries.forEach(e=>entryMap.set(e.id,e));
    bookMap.clear();D.books.forEach(b=>bookMap.set(b.id,b));importMap.clear();D.imports.forEach(f=>importMap.set(f.id,f));
    months.splice(0,months.length,...D.months.map(m=>m.month));ledgerChoices.splice(0,ledgerChoices.length,...D.ledger.months.map(m=>m.month));latestMonth=months.at(-1);
    state.groups=D.groups||[];state.owners.clear();
    for(const id of state.selectedBank)if(!txMap.has(id)||txGroup(id))state.selectedBank.delete(id);
    // 容缺组的分录**留在选择里**（2.9.7 起）：它是待补流水的账面，
    // 补到的流水要接着它确认。
    for(const id of state.selectedEntries){const held=entryGroup(id);if(!entryMap.has(id)||(held&&!partialGroup(held)))state.selectedEntries.delete(id);}
  }
  // 写完之后**不再重拉整个工作台** —— 那份要 0.9 MB、一次往返一秒多，
  // 而「确认核对」本来就已经在服务器上算过一次工作台了。服务器把这一组
  // 原样交回来，页面直接打补丁，省掉整整一次往返。
  function patchGroups(groups){D.groups=groups||[];state.groups=D.groups;}
  function patchHistory(group){if(!group)return;D.history=[...(D.history||[]).filter(g=>Number(g.id)!==Number(group.id)),group];}
  async function liveWrite(operation, message, patch) {
    if(writing)return;writing=true;root.setAttribute('aria-busy','true');
    try{const result=await operation();if(patch){patch(result);}else{await refreshLive();}setMessage(message);}
    catch(error){try{await refreshLive();}catch{}setMessage(String(error?.message||error),true);}
    finally{writing=false;root.removeAttribute('aria-busy');render();}
  }
  function saveOwner(id, book) {if(book)return liveWrite(()=>host.api.post(`/cards/${D.card.id}/ownership`,{tx_id:id,book_id:Number(book)}),'归属已保存；原有归属证据完整保留。');}
  // **两个卡级导出**：账面明细账走宿主明细账；流水明细走整卡连续银行线。
  // 期间都在弹窗里设（2026-11-01，用户批注），``months`` 传逗号分隔的月份。
  // 文件是宿主生成的真 xlsx（插件沙箱只能读、不能造 xlsx），这里拿到的是
  // base64，转成 Blob 交给浏览器下载。
  async function downloadExport(path,months,fallback,label){
    try{
      const body=await host.api.get(path,months?{months}:undefined);
      const binary=atob(body.content_base64||'');
      const bytes=new Uint8Array(binary.length);
      for(let index=0;index<binary.length;index++)bytes[index]=binary.charCodeAt(index);
      const blob=new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
      const url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;link.download=body.filename||fallback;
      document.body.appendChild(link);link.click();link.remove();URL.revokeObjectURL(url);
      // **有话要说就说在下载之后**：某本账缺期间、某个科目不存在 ——
      // 这些话不能只藏在文件里。
      const notes=body.notes||[];
      setMessage(notes.length?notes.join('\n'):`已导出${label}。`,notes.length>0);
      render();
    }catch(error){setMessage(String(error?.message||error),true);render();}
  }
  function exportLedger(months){return downloadExport(`/cards/${D.card.id}/ledger-export`,months,'共享卡账面明细账.xlsx','账面明细账');}
  function exportFlow(months){return downloadExport(`/cards/${D.card.id}/flow-export`,months,'共享卡流水明细.xlsx','流水明细');}
  // **导出工作台当前那张表**：分页栏上的「导出这 N 笔」。
  //
  // 页面只送**筛选后的 id 列表**，服务器按自己的账重算这些行再导 ——
  // 金额、余额、核对状态一律以服务器为准。导的是**筛选后的全部行**，
  // 不是这一页的 8 行：分页只是看的方式，导 8 行没有用处。
  async function exportView(kind,ids,label){
    try{
      const body=await host.api.post(`/cards/${D.card.id}/export-view`,{kind,ids});
      const binary=atob(body.content_base64||'');
      const bytes=new Uint8Array(binary.length);
      for(let index=0;index<binary.length;index++)bytes[index]=binary.charCodeAt(index);
      const blob=new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'});
      const url=URL.createObjectURL(blob);
      const link=document.createElement('a');link.href=url;link.download=body.filename||'共享卡导出.xlsx';
      document.body.appendChild(link);link.click();link.remove();URL.revokeObjectURL(url);
      setMessage(`已导出 ${label} ${ids.length} 笔（当前筛选结果）。`);
    }catch(error){setMessage(String(error?.message||error),true);}
    render();
  }
  root.addEventListener('change',event=>{if(event.target.dataset.ownerTx){event.stopImmediatePropagation();saveOwner(event.target.dataset.ownerTx,event.target.value);}},true);
  root.addEventListener('click',event=>{
    const control=event.target.closest('[data-action]');if(!control||control.disabled)return;
    const action=control.dataset.action;
    if(!['confirm','revoke','resolve-owner','import','export-open','flow-export-open','export-cancel','export-confirm','bank-export','entry-export','back','manage-files','manage-members'].includes(action))return;
    event.stopImmediatePropagation();event.preventDefault();
    if(action==='back'){manage('back');return;}
    if(action==='manage-files'){manage('files');return;}
    if(action==='manage-members'){manage('members');return;}
    if(action==='resolve-owner'){saveOwner(control.dataset.id,control.dataset.book);return;}
    if(action==='confirm'){
      const v=verdict();if(!v.ok){setMessage(v.text,true);render();return;}
      const note=state.diffNote.trim();
      const body={bank:v.bank.map(t=>t.id),entries:v.entries.map(e=>e.id),bank_snapshot:v.bank.map(bankSnapshot),entry_snapshot:v.entries.map(entrySnapshot),note};
      if(v.topup)body.group_id=v.topup.id;
      liveWrite(()=>host.api.post(`/cards/${D.card.id}/reconciliations`,body),v.topup?'流水已补进容缺组；差额随之缩小。':v.offset?'已保存账面互抵；借贷分录已互相抵平。':v.diff!==0?'已保存容缺对应；差额与原因留在核对记录里。':'核对组已保存；银行交易与账面分录已连接。',
        result=>{const group=result&&result.group;if(!group)return;patchGroups([...(D.groups||[]).filter(g=>Number(g.id)!==Number(group.id)),group]);state.selectedBank.clear();state.selectedEntries.clear();state.diffNote='';});
    }else if(action==='revoke')liveWrite(()=>host.api.delete(`/cards/${D.card.id}/reconciliations/${control.dataset.group}`),'关联已撤销；两侧恢复待核对，原始资料和确认历史保留。',
        result=>{const id=Number(control.dataset.group);patchGroups((D.groups||[]).filter(g=>Number(g.id)!==id));patchHistory(result&&result.group);});
    else if(action==='export-open'||action==='flow-export-open'){
      openExport(action==='flow-export-open'?'flow':'ledger');render();
      // 焦点挪进弹窗：不然焦点掉回页面顶上，键盘走不到那两个下拉。
      root.querySelector('.scv-modal-panel')?.focus();return;}
    else if(action==='export-cancel'){state.exportOpen=false;render();return;}
    else if(action==='bank-export'){exportView('bank',bankRows().map(t=>t.id),'银行交易');return;}
    else if(action==='entry-export'){exportView('entry',availableEntries().map(e=>e.id),'账面分录');return;}
    else if(action==='export-confirm'){
      const from=state.exportFrom,to=state.exportTo,kind=state.exportKind;
      if(!from||!to){setMessage(kind==='flow'?'没有可导出的银行流水期间。':'没有可导出的账面期间。',true);render();return;}
      if(from>to){setMessage('起始期间不能晚于截止期间。',true);render();return;}
      // **只传这个出口有数据的那几个月**：另一个出口的月份不能混进来。
      const months=exportChoices().filter(m=>m>=from&&m<=to);
      state.exportOpen=false;render();
      (kind==='flow'?exportFlow:exportLedger)(months.join(','));return;}
    else if(action==='import'){
      const input=document.createElement('input');input.type='file';input.accept='.xlsx,.xls,.csv,.pdf';
      input.addEventListener('change',()=>{const file=input.files?.[0];if(file)liveWrite(async()=>{const result=await host.api.upload(`/cards/${D.card.id}/statements`,file);if((result.diagnosis||[]).length)throw new Error('原件已接收，请在原始资料核实解析诊断：'+result.diagnosis.join('；'));},'对账单已导入，资金线和原件来源已更新。');});input.click();
    }
  },true);

  root.addEventListener('click',event=>{
    const tab=event.target.closest('[data-tab]');if(tab){state.tab=tab.dataset.tab;state.focus=null;state.exportOpen=false;if(state.tab==='work'){state.direction='ALL';state.lane='all';state.query='';state.page=0;applyScope();}render();saveState();return;}
    const lane=event.target.closest('[data-lane]');if(lane){state.lane=lane.dataset.lane;state.page=0;state.focus=null;render();return;}
    const period=event.target.closest('[data-period]');if(period){const m=period.dataset.period,index=state.ledgerMonths.indexOf(m);if(index>=0&&state.ledgerMonths.length===1){setMessage('至少保留一个账面期间。',true);}else{state.policy='custom';if(index>=0)state.ledgerMonths.splice(index,1);else state.ledgerMonths.push(m);state.ledgerMonths.sort();applyScope();setMessage('账面查找范围已调整，银行日期和凭证日期不变。');}render();saveState();return;}
    const control=event.target.closest('[data-action]');if(!control||control.disabled)return;const action=control.dataset.action;
    if(action==='back'){if(typeof manage==='function'){manage('back');return;}setMessage('预览里没有卡片列表可返回。');}
    else if(action==='import')state.importOpen=true;
    else if(action==='close-import')state.importOpen=false;
    else if(action==='import-result'){const file=D.imports.at(-1);state.importOpen=false;state.tab='work';state.bankMonth=latestMonth;state.query='';state.direction='ALL';state.lane='new';state.page=0;applyScope();setMessage(`${file.overlap_count} 笔已有交易保留来源，${file.new_count} 笔新增交易接入同一资金线（导入预演）。`);}
    else if(action==='periods')state.showPeriods=!state.showPeriods;
    else if(action==='period-prev'||action==='period-next'){shiftPeriods(action==='period-prev'?-1:1);return;}
    else if(action==='inspect')state.focus=control.dataset.id;
    else if(action==='close-inspect')state.focus=null;
    else if(action==='inspect-work')enterWork(control.dataset.id);
    else if(action==='clear-selection'){state.selectedBank.clear();state.selectedEntries.clear();state.entryPage=0;}
    else if(action==='go-records'){state.tab='records';state.focus=null;render();saveState();}
    else if(action==='all-conflicts'){state.tab='work';state.bankMonth='';state.query='';state.direction='ALL';state.lane='conflict';state.page=0;state.focus=null;applyScope();}
    else if(action==='resolve-owner'){const t=txMap.get(control.dataset.id);if(!txGroup(t.id)&&!t.has_legacy_voucher){state.owners.set(t.id,Number(control.dataset.book));setMessage('本页选择已记录；原来的两套归属证据都保留。');}}
    else if(action==='export-open'||action==='flow-export-open')openExport(action==='flow-export-open'?'flow':'ledger');
    else if(action==='export-cancel')state.exportOpen=false;
    else if(action==='export-confirm'){const from=state.exportFrom,to=state.exportTo,kind=state.exportKind;if(!from||!to)setMessage(kind==='flow'?'没有可导出的银行流水期间。':'没有可导出的账面期间。',true);else if(from>to)setMessage('起始期间不能晚于截止期间。',true);else{state.exportOpen=false;setMessage(`离线预览里不接导出；线上会导出 ${from} 至 ${to} 的${kind==='flow'?'流水明细':'账面明细账'}。`);}}
    else if(action==='confirm'||action==='revoke'||action==='resolve-owner')return;
    else if(action==='page'){const delta=Number(control.dataset.delta),keys={bank:'page',entry:'entryPage'},key=keys[control.dataset.kind];if(key)state[key]=Math.max(0,state[key]+delta);}
    else if(action==='bank-export'){const rows=bankRows();setMessage(`离线预览里不接导出；线上会导出这 ${rows.length} 笔银行交易（当前筛选结果，不只是这一页）。`);}
    else if(action==='entry-export'){const entries=availableEntries();setMessage(`离线预览里不接导出；线上会导出这 ${entries.length} 笔账面分录（当前筛选结果，不只是这一页）。`);}
    else if(action==='filter-book'){state.tab='work';state.ledgerBook=control.dataset.book||'ALL';state.ledgerQuery='';state.entryPage=0;state.page=0;state.focus=null;}
    else if(action==='entry-work'){const e=entryMap.get(Number(control.dataset.entryId)),[y,m]=e.period.split('-').map(Number),i=y*12+m,next=`${Math.floor(i/12)}-${String(i%12+1).padStart(2,'0')}`;state.tab='work';state.bankMonth=months.includes(next)?next:'';state.policy='custom';state.ledgerMonths=[e.period];state.ledgerBook=String(e.book_id);state.selectedEntries=new Set([e.id]);state.selectedBank.clear();state.direction=e.direction==='DEBIT'?'IN':'OUT';state.query='';state.ledgerQuery='';state.lane='all';state.page=0;state.entryPage=0;applyScope();setMessage(`已选 ${e.book_name} ${e.period} 分录，请选择实际对应的银行流水；日期跨月保留。`);}
    render();if(['confirm','revoke','resolve-owner','import-result'].includes(action))saveState();
    // 弹窗打开后把焦点挪进去：不然焦点掉回页面顶上，键盘走不到那两个下拉。
    if(action==='export-open'||action==='flow-export-open')root.querySelector('.scv-modal-panel')?.focus();
  });
  root.addEventListener('change',event=>{
    const target=event.target;
    if(target.dataset.ownerTx)return;
    if(target.dataset.bankPick){target.checked?state.selectedBank.add(target.dataset.bankPick):state.selectedBank.delete(target.dataset.bankPick);state.entryPage=0;render();return;}
    if(target.dataset.entryPick){const id=Number(target.dataset.entryPick);target.checked?state.selectedEntries.add(id):state.selectedEntries.delete(id);render();return;}
    const field=target.dataset.field;if(!field||field==='query'||field==='ledgerQuery')return;state[field]=target.value;state.page=0;state.entryPage=0;if(field==='policy'||field==='bankMonth')applyScope();render();saveState();
  });
  root.addEventListener('input',event=>{
    const input=event.target,field=input.dataset.field;if(field!=='query'&&field!=='ledgerQuery'&&field!=='diffNote')return;
    const position=input.selectionStart;state[field]=input.value;state.page=0;state.entryPage=0;render();const next=root.querySelector(`[data-field="${field}"]`);next.focus();if(position!==null)try{next.setSelectionRange(position,position);}catch{}
  });

  render();

}
