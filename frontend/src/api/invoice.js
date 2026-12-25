import { http, getLatest } from './client'
import { apiBase } from '@/config'
import { downloadFile } from './print'

export const getConfig = (bookId) => http.get(`/books/${bookId}/invoices/config`).then(r => r.data)
export const saveConfig = (bookId, payload) => http.put(`/books/${bookId}/invoices/config`, payload).then(r => r.data)

/**
 * 刷新/关页签时的兜底保存：走 keepalive fetch，页面销毁后请求仍能发完。
 *
 * 不能走 axios —— 页面卸载会把普通请求掐断；也不能用 sendBeacon（带不了
 * Authorization 头）。PUT 是幂等的，同一份内容重发没有副作用。
 */
export function saveConfigOnLeave(bookId, payload) {
  const token = localStorage.getItem('cwq_token')
  const headers = { 'Content-Type': 'application/json' }
  if (token) headers.Authorization = `Bearer ${token}`
  try {
    return fetch(`${apiBase.replace(/\/$/, '')}/books/${bookId}/invoices/config`, {
      method: 'PUT', headers, body: JSON.stringify(payload), keepalive: true,
    }).catch(() => null)
  } catch {
    return Promise.resolve(null)
  }
}
export const listRules = (bookId) => http.get(`/books/${bookId}/invoices/rules`).then(r => r.data)
export const createRule = (bookId, payload) => http.post(`/books/${bookId}/invoices/rules`, payload).then(r => r.data)
export const updateRule = (bookId, id, payload) => http.patch(`/books/${bookId}/invoices/rules/${id}`, payload).then(r => r.data)
export const deleteRule = (bookId, id) => http.delete(`/books/${bookId}/invoices/rules/${id}`).then(r => r.data)

export const getLimits = (bookId) => http.get(`/books/${bookId}/invoices/limits`).then(r => r.data)

/**
 * 一次传若干份 PDF，落成一个批次。非 PDF 会被后端忽略并在备注里点名。
 *
 * 第三个参数（文件名）不能省：从**文件夹**选来的 File 带 `webkitRelativePath`，
 * 浏览器会拿 `十月发票/10月8日.pdf` 这样的相对路径当 multipart 文件名发出去，
 * 于是批次标题和「来源文件」列都变成一串目录名。不传就是让浏览器自己决定。
 */
export const uploadBatch = (bookId, files) => {
  const fd = new FormData()
  for (const file of files) fd.append('files', file, file.name)
  return http.post(`/books/${bookId}/invoices/batches`, fd, { timeout: 660000 }).then(r => r.data)
}
/**
 * 批次列表。带 ``{ year, month }`` 时只给**该会计期间相关**的那批 ——
 * 处理历史跟顶栏期间走，不再把十几个月的批次摊在眼前。
 *
 * 期间归属按票的**开票日期**：10 月的票 11 月中才传是常事，按上传月算的
 * 话 10 月那一屏看不到它，用户会以为没传上来。
 */
export const listBatches = (bookId, params) =>
  http.get(`/books/${bookId}/invoices/batches`, { params, skipCache: true }).then(r => r.data)
/**
 * 本会计期间相关的批次里匹配不到科目规则的发票（「新建科目」按钮与弹窗）。
 *
 * 服务端按**当前**规则现算，不读上次预览的落库结论 —— 规则刚配好的发票
 * 不会再被列出来。
 */
export const unmatchedInvoices = (bookId, params) =>
  http.get(`/books/${bookId}/invoices/unmatched`, { params, skipCache: true }).then(r => r.data)
// 解析在后台跑，轮询必须拿服务端最新状态；默认 GET 缓存会把「解析中」一直端回来。
export const getBatch = (bookId, id) =>
  http.get(`/books/${bookId}/invoices/batches/${id}`, { skipCache: true }).then(r => r.data)
export const previewBatch = (bookId, id, overrides = {}) =>
  http.post(`/books/${bookId}/invoices/batches/${id}/preview`, { overrides }).then(r => r.data)
/**
 * 把一张**解析失败**的发票重新解析一次。
 *
 * 走批次存下来的那份原始 PDF，只重跑那一页 —— 解析器修好之后不用把整个
 * 批次重传一遍（几百张票重传要几分钟，还可能撞上重复上传的拦截）。
 * 覆盖项一起提交：重新解析不该把用户已经做过的人工修正冲掉。
 */
export const reparseRecord = (bookId, batchId, recordId, overrides = {}) =>
  http.post(`/books/${bookId}/invoices/batches/${batchId}/records/${recordId}/reparse`, { overrides }, { timeout: 660000 }).then(r => r.data)
/**
 * 重算**这一张**发票并立刻落库。
 *
 * 改「入账时间」走这条路：那是用户**已经做好的决定** —— 改完就该按新
 * 日期生成凭证，不该还要再点一次「重新计算预览」才知道改没改成。
 *
 * 服务端只重算这一张：别的记录上还没点「重新计算预览」的改动不跟着落库。
 */
export const previewRecord = (bookId, batchId, recordId, overrides = {}) =>
  http.post(`/books/${bookId}/invoices/batches/${batchId}/records/${recordId}/preview`,
    { overrides }).then(r => r.data)

/**
 * 点名忽略（或取消忽略）一张发票，**立刻落库**。
 *
 * 以前「忽略这张」只是前端的一个本地标记：状态那一列不会变，用户还得
 * 再点一次「重新计算预览」才知道改没改成。忽略是用户已经做好的决定
 * （合并件里的封面页、装订页一眼就知道不是发票），不该让人再点一次
 * 才能看到结果。
 *
 * 服务端只重算**这一张**：别的记录上还没点「重新计算预览」的改动不跟着
 * 落库。
 */
export const setRecordIgnored = (bookId, batchId, recordId, ignored, overrides = {}) =>
  http.post(`/books/${bookId}/invoices/batches/${batchId}/records/${recordId}/ignore`,
    { ignored, overrides }).then(r => r.data)
export const commitBatch = (bookId, id) => http.post(`/books/${bookId}/invoices/batches/${id}/commit`).then(r => r.data)
export const discardBatch = (bookId, id) => http.post(`/books/${bookId}/invoices/batches/${id}/discard`).then(r => r.data)

/**
 * 跨批次检索发票：按发票号 / 项目 / 凭证号 / 含税金额找一张票。
 *
 * 走 getLatest：翻页与改条件都能连点，只有最新那一趟的结果算数
 * （理由见 api/client.js 里 getLatest 的说明）。
 */
export const searchRecords = (bookId, params) =>
  getLatest('invoice/search', `/books/${bookId}/invoices/search`, params)

/**
 * 这张发票的**原件**（它在那份批次 PDF 里的那几页，渲染成图片）。
 *
 * **不进查询缓存**：返回的是一组图片 URL（WebP，2026-12-07 前为 AVIF，2026-11-22 前是 PNG data URI），
 * 缓存 JSON 换来的只是「同一张票再看一次不用重新要一遍」—— 而那个请求很轻。
 */
export const getOriginal = (bookId, recordId) =>
  http.get(`/books/${bookId}/invoices/records/${recordId}/original`, { skipCache: true }).then(r => r.data)

/**
 * 把一张未入账的发票关联到已存在的凭证（手工录的凭证，不是按发票生成的）。
 * 关联后这张发票按已入账对待，不再生成新凭证。
 */
export const linkRecordVoucher = (bookId, recordId, voucherId) =>
  http.post(`/books/${bookId}/invoices/records/${recordId}/voucher`,
    { voucher_id: voucherId }).then(r => r.data)

/** 取消发票与已有凭证的关联，把它放回「可生成」。 */
export const unlinkRecordVoucher = (bookId, recordId) =>
  http.delete(`/books/${bookId}/invoices/records/${recordId}/voucher`).then(r => r.data)


/**
 * 导出这一批**还没入账**的发票明细（未入账、异常、可能重复记账、已忽略）。
 *
 * 走带鉴权的下载：token 存在 localStorage、由 axios 拦截器注入请求头，
 * `window.open` 那种裸请求会 401（理由见 api/print.js 的说明）。
 */
export const exportExceptions = (bookId, batchId) =>
  downloadFile(`/books/${bookId}/invoices/batches/${batchId}/exceptions.xlsx`, {},
    '发票异常明细.xlsx')
