/**
 * 前端提示留痕 —— 把「界面上弹出来的那句话」送到服务端记日志。
 *
 * **为什么需要它**：后端产生的提示（接口 4xx、422）在服务端就能记全，
 * 但**前端本地生成的提示**只有浏览器知道 —— 「请先结账 2026-11 再给
 * 2026-12 结转损益」这一类是页面上算出来的，浏览器的 console 在用户那边，
 * 下一次再遇到时已经没了。这个模块把那句话原样送到
 * ``POST /api/warnings``，服务端记成和其它提示**同一行格式**的日志。
 *
 * **怎么做到一处覆盖全部**：不逐个改那 130 多个调用点，而是**包一层
 * ``ElMessage``**（``installWarnLog()``）。Element Plus 的 ``ElMessage``
 * 是一个普通对象，它的 ``warning`` / ``error`` / ``info`` 是可写的属性 ——
 * ESM 的命名绑定只锁「这个变量指向谁」，不锁「它身上的属性」，
 * 所以换掉属性之后，**所有 import 了它的模块**都用的是新的。
 *
 * **三条纪律**：
 *
 *   1. **绝不影响界面**：上报走独立的 ``fetch``，失败就失败，不重试、
 *      不弹窗、不抛错。记日志是观测，不该有能力把功能搞挂。
 *   2. **绝不用 axios 实例**：那一套有拦截器，失败会再弹一条红字 ——
 *      然后那条红字又来上报，变成无限循环。
 *   3. **与后端那一行并存**：接口 4xx/422 这类提示，**服务端也有一行**
 *      （带请求号与接口路径）。两行不是重复，是两种视角：服务端那行
 *      回答「是哪个接口出的事」，前端这行回答「用户当时在哪个页面」。
 *      排查时两条一起看，才知道是「报表页自己冒出来的」还是「别的页面
 *      跳过来的」。
 *
 * **防刷**：同一条文案 5 秒内重复出现只报一次（次数记在 ``times`` 里），
 * 服务端另有每分钟的上限。页面轮询失败会连着弹，那种不是信息，是噪音。
 */
import { ElMessage } from 'element-plus'
import { toApiUrl } from '@/config'

/** 同一条文案在这个窗口内只报一次。 */
const DEDUPE_MS = 5000

/** 最多记住多少条文案（防内存涨）。 */
const MAX_TRACKED = 200

/** 文案 → { at, pending }。pending = 窗口内又出现了几次（还没报出去）。 */
const tracked = new Map()

let installed = false

/** 从提示里取出用户看到的那句话。取不到就返回空串（不是所有调用都带文案）。 */
function textOf(options) {
  if (typeof options === 'string') return options
  if (options && typeof options === 'object') {
    const msg = options.message
    if (typeof msg === 'string') return msg
  }
  return ''
}

/** 当前页面（hash 路由）。给日志当「情景」用。 */
function currentPage() {
  if (typeof location === 'undefined') return ''
  return location.hash || location.pathname || ''
}

/** 当前账套。不知道就不填。 */
function currentBookId() {
  try {
    const raw = localStorage.getItem('cwq_book')
    const id = Number(raw)
    return Number.isFinite(id) && id > 0 ? id : null
  } catch {
    return null
  }
}

/**
 * 送到服务端。**失败就失败** —— 这一步失败不该有任何后果。
 */
function send(message, times) {
  try {
    const token = localStorage.getItem('cwq_token') || ''
    const body = JSON.stringify({
      kind: '前端提示',
      message,
      page: currentPage(),
      book_id: currentBookId(),
      trigger: times > 1 ? `这条提示在几秒内出现了 ${times} 次` : '',
    })
    fetch(toApiUrl('/api/warnings'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body,
      keepalive: true,
    }).catch(() => {})
  } catch {
    /* 记日志失败就算了，界面不受影响 */
  }
}

/** 一条提示要不要报、报几次。 */
function report(text) {
  if (!text) return
  const now = Date.now()
  const entry = tracked.get(text)
  if (entry && now - entry.at < DEDUPE_MS) {
    entry.pending += 1
    return
  }
  const times = 1 + (entry ? entry.pending : 0)
  tracked.set(text, { at: now, pending: 0 })
  if (tracked.size > MAX_TRACKED) {
    const oldest = tracked.keys().next().value
    tracked.delete(oldest)
  }
  send(text, times)
}

/** 包一层：先记，再照常弹。返回值（消息实例）原样传回去。 */
function wrap(kind) {
  const original = ElMessage[kind]
  return function wrapped(options, ...rest) {
    try {
      const text = textOf(options)
      if (text) report(text)
    } catch {
      /* 记日志失败不影响弹窗 */
    }
    return original.call(ElMessage, options, ...rest)
  }
}

/**
 * 装上这层包装。**在应用启动时调一次**（见 ``main.js``）。
 *
 * 幂等：重复调用不会包第二层 —— 否则一条提示会被报两次。
 */
export function installWarnLog() {
  if (installed) return
  installed = true
  ;['warning', 'error', 'info'].forEach((kind) => {
    ElMessage[kind] = wrap(kind)
  })
}
