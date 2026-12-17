/**
 * 把后端的时间串显示成**北京时间**。
 *
 * 后端把每个数据库连接的会话时区钉在 UTC（见 app/core/db.py），所以接口回来的
 * 时间串一律是 UTC，例如 ``2026-10-18T14:28:52.123456+00:00``。早先几个页面直接
 * ``replace('T', ' ').slice(0, 19)`` 截断显示，用户看到的时间比实际早了 8 小时，
 * 而记账、结账、对账一律按北京时间理解 —— 这种偏差比「显示不好看」严重得多：
 * 人会照着错的时间去核账。
 *
 * 这里固定 +08:00，而不是 ``toLocaleString()``：后者按**浏览器**时区转换，
 * 换个设备或出差打开同一笔操作就变成了另一个时间。账务口径上的北京时间
 * 不该随谁在哪看而变。
 *
 * 中国 1991 年起不再实行夏令时，固定 +08:00 与 ``Asia/Shanghai`` 等价。
 *
 * 自己解析而不交给 ``new Date(string)``：接口可能给出 6 位微秒的 ISO 串，
 * 而 ``Date`` 的标准解析只认 3 位毫秒，交给它会得到 Invalid Date。
 */

const MINUTE = 60 * 1000
const CN_OFFSET = 8 * 60 * MINUTE

const ISO = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$/i

const pad = n => String(n).padStart(2, '0')

function utcTime(year, month, day, hour, minute, second) {
  if (month < 1 || month > 12 || day < 1 || hour > 23 || minute > 59 || second > 59) {
    return null
  }
  const date = new Date(0)
  date.setUTCFullYear(year, month - 1, day)
  date.setUTCHours(hour, minute, second, 0)
  if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1
    || date.getUTCDate() !== day || date.getUTCHours() !== hour
    || date.getUTCMinutes() !== minute || date.getUTCSeconds() !== second) return null
  return date.getTime()
}

/**
 * ISO 时间串 → UTC 毫秒（认后端那种 6 位微秒与可选时区）。
 *
 * 认不出来返回 null —— 调用方据此决定「原样显示」还是「算剩余时间」。
 * 与 {@link formatDateTime} 用同一个正则、同一套偏移换算，两处不会分叉。
 */
export function dateTimeMs(value) {
  const parts = ISO.exec(String(value ?? '').trim())
  if (!parts) return null
  const [, year, month, day, hour, minute, second, zone] = parts
  const utc = utcTime(
    Number(year), Number(month), Number(day),
    Number(hour), Number(minute), Number(second || 0),
  )
  if (utc === null) return null
  let offsetMinutes = 0
  if (zone && zone.toUpperCase() !== 'Z') {
    const offsetHour = Number(zone.slice(1, 3))
    const offsetMinute = Number(zone.slice(-2))
    if (offsetHour > 23 || offsetMinute > 59) return null
    offsetMinutes = (zone[0] === '-' ? -1 : 1) * (offsetHour * 60 + offsetMinute)
  }
  return utc - offsetMinutes * MINUTE
}

/**
 * @param {string|null|undefined} value 后端返回的 ISO 时间串
 * @param {{seconds?: boolean}} [options] seconds=false 时只到分钟
 * @returns {string} 北京时间；无法解析时原样返回，认不出来就不要显示空白
 */
export function formatDateTime(value, options = {}) {
  if (value === null || value === undefined || value === '') return ''
  const ms = dateTimeMs(value)
  if (ms === null) return String(value)
  const beijing = new Date(ms + CN_OFFSET)

  const date = `${beijing.getUTCFullYear()}-${pad(beijing.getUTCMonth() + 1)}-${pad(beijing.getUTCDate())}`
  const clock = `${pad(beijing.getUTCHours())}:${pad(beijing.getUTCMinutes())}`
  return options.seconds === false ? `${date} ${clock}` : `${date} ${clock}:${pad(beijing.getUTCSeconds())}`
}

/** 只取日期部分（仍是北京时间）。 */
export function formatDate(value) {
  const text = formatDateTime(value)
  return dateTimeMs(value) === null ? text : text.slice(0, 10)
}

/** 毫秒耗时 → 「59.9 秒」/「2 分 0 秒」；无效或负数显示占位符。 */
export function formatDurationMs(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—'
  const tenths = Math.round(ms / 100)
  if (tenths < 600) return `${(tenths / 10).toFixed(1)} 秒`
  const totalSeconds = Math.round(ms / 1000)
  return `${Math.floor(totalSeconds / 60)} 分 ${totalSeconds % 60} 秒`
}

/**
 * 今天的**本地日期**（`YYYY-MM-DD`）。
 *
 * **为什么不能写 `new Date().toISOString().slice(0, 10)`**：
 * `toISOString()` 给的是 **UTC** 日期 —— 北京时间 00:00–08:00 之间，
 * 它会落到**前一天**。凭证日期按北京时间理解，落错一天就是落错期间。
 *
 * 另一个坑：``toLocaleDateString`` 按**浏览器**时区转换，换个设备打开
 * 同一张单据会变成另一个日期 —— 与本文件顶部定下的「固定 +08:00」口径
 * 也不一致。这里取的是浏览器本地日历日期，与
 * ``VoucherEdit.vue`` 里 ``getDate()`` 的口径一致。
 *
 * @param {Date} [now] 便于测试注入
 * @returns {string} `YYYY-MM-DD`
 */
export function todayLocal(now = new Date()) {
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}
