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

/**
 * 科目设置：哪一项比对该看哪个科目。
 *
 * `year` 不传时后端取「账套当前在记的那一年」；传 `0` 是「所有年度通用」
 * 那一档。
 */
export const getAccountSettings = (bookId, year) =>
  http.get('/taxdecl/settings', { params: { book_id: bookId, year } })
    .then(r => r.data)

/**
 * 改科目设置。`items` 的每一项是**该项的全部科目**（空数组 = 回到默认）。
 */
export const saveAccountSettings = (bookId, year, items) =>
  http.put('/taxdecl/settings', { items },
    { params: { book_id: bookId, year } }).then(r => r.data)
