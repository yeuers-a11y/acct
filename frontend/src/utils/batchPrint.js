/**
 * 「批量打印」页面的三段纯逻辑：年度列表、某年的期间、勾选期间的凭证张数。
 *
 * 单独放一个模块，是因为这三段都是**算出来的**（不是接口直接给的字段）——
 * 页面里写对了不算数，得能单独验。
 */

/** 有会计期间的年度，从新到旧。 */
export function yearsOfPeriods(periods) {
  return [...new Set(periods.map((p) => p.year))].sort((a, b) => b - a)
}

/** 某年的期间，按账套内的先后排（ord 是账套内连续序号，跨年也连着）。 */
export function periodsOfYear(periods, year) {
  return periods.filter((p) => p.year === year).sort((a, b) => a.ord - b.ord)
}

/** 勾中的那几个期间一共多少张凭证（期间列表带的是张数，这里只做合计）。 */
export function voucherTotal(periods, ids) {
  const picked = new Set(ids)
  return periods
    .filter((p) => picked.has(p.id))
    .reduce((sum, p) => sum + (p.vouchers || 0), 0)
}

/**
 * 勾中的那几个期间一共带出多少张**发票页**。
 *
 * 口径与后端 ``print.pages_by_voucher`` 一致（一张发票 ``page_span`` 页），
 * 由 ``list_periods`` 算好随期间下发 —— 打印页要在**打开预览之前**拦
 * 「超过 200 张」那道闸（用户 2026-11-22：不该等加载完才说超限）。
 */
export function invoiceTotal(periods, ids) {
  const picked = new Set(ids)
  return periods
    .filter((p) => picked.has(p.id))
    .reduce((sum, p) => sum + (p.invoice_pages || 0), 0)
}
