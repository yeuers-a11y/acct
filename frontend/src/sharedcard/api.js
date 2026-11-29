import { http } from '@/api/client'
import { getVoucher } from '@/api/voucher'

/**
 * 共享卡对账的接口客户端。
 *
 * 路径校验只允许 `/` 开头、字符集受限的相对路径，防止把用户可控字符串拼进 URL。
 */
const BASE = '/sharedcard'

const path = value => {
  if (typeof value !== 'string' || !/^\/[a-zA-Z0-9_/-]*$/.test(value) || value.includes('//')) {
    throw new Error('共享卡 API 路径无效')
  }
  return BASE + value
}

export function sharedcardClient() {
  return Object.freeze({
    get: async (url, params) => (await http.get(path(url), { params })).data,
    post: async (url, data) => (await http.post(path(url), data)).data,
    patch: async (url, data) => (await http.patch(path(url), data)).data,
    put: async (url, data, params) => (await http.put(path(url), data, { params })).data,
    delete: async url => (await http.delete(path(url))).data,
    upload: async (url, files, params = {}) => {
      const data = new FormData()
      for (const file of Array.isArray(files) ? files : [files]) data.append('files', file)
      return (await http.post(path(url), data, { params, timeout: 120000 })).data
    },
  })
}

/**
 * 这个用户有没有共享卡的授权。
 */
export const sharedcardAccess = async () => (await http.get('/sharedcard/access')).data

/**
 * 跨账套读取单张凭证完整借贷分录（不切换顶栏账套）。
 */
export const fetchVoucherDetail = (bookId, voucherId) => getVoucher(bookId, voucherId)

/**
 * 从后端异常中提取可读中文错误。
 */
export function extractApiError(error, fallback = '操作失败') {
  const detail = error && error.response && error.response.data
  if (detail && detail.detail) {
    if (typeof detail.detail === 'string') return detail.detail
    if (detail.detail.message) return detail.detail.message
  }
  if (detail && detail.message) return detail.message
  return (error && error.message) || fallback
}

/**
 * 将后端返回的 base64 xlsx 转成 Blob 触发下载，并返回后端附带的 notes 提示列表。
 */
export function downloadXlsxResponse(body, fallbackFilename = '共享卡导出.xlsx') {
  const binary = atob((body && body.content_base64) || '')
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  const blob = new Blob([bytes], {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = (body && body.filename) || fallbackFilename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
  return (body && body.notes) || []
}
