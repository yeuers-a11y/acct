import { http } from './client'

/**
 * 税务申报比对接口。
 *
 * 账套来自顶栏（`book_id` 查询参数），与其它扩展功能一致。
 * 一份申报表在服务端解析成「每张表一行」入库，页面只看两样东西：
 * 已入库的清单，以及它与账面数的差异清单。
 */

export const listDeclarations = (bookId) =>
  http.get('/taxdecl/declarations', { params: { book_id: bookId } }).then(r => r.data)

/**
 * 上传一份申报表 PDF。
 *
 * 超时放宽到 120 秒：解析走的是 PDF 逐字取坐标，一份年报十几页要几秒，
 * 而一次上传一个文件夹里的几十份时是逐份来的。
 */
export const uploadDeclaration = (bookId, file) => {
  const fd = new FormData()
  fd.append('file', file, file.name)
  return http.post('/taxdecl/declarations', fd, {
    params: { book_id: bookId }, timeout: 120000,
  }).then(r => r.data)
}

export const removeDeclaration = (bookId, id) =>
  http.delete(`/taxdecl/declarations/${id}`, { params: { book_id: bookId } })
    .then(r => r.data)

export const compareBook = (bookId) =>
  http.get('/taxdecl/compare', { params: { book_id: bookId }, timeout: 120000 })
    .then(r => r.data)
