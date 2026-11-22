import { http } from '@/api/client'

/**
 * 共享卡对账的接口客户端。
 *
 * **它从前是插件**：路径是 `/plugins/com.cwq.sharedcard/...`，宿主代为转发。
 * 共享卡内化进宿主之后，路径变成宿主自己的 `/api/sharedcard/...` ——
 * 子路径一个字没改，所以页面里那些 `api.get('/cards/3/workspace')` 照旧能用。
 *
 * **路径校验照旧**：只允许 `/` 开头、字符集受限的相对路径 —— 这一条是从
 * 插件客户端那边照搬的，防的是把用户可控的串拼进 URL。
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
 *
 * **只给「你有没有」，不给「别人有没有」** —— 它回答的是「菜单要不要摆这一项」，
 * 不是数据边界。真正的判据在后端：没授权的人打开这一页，拿到的是 404。
 */
export const sharedcardAccess = async () => (await http.get('/sharedcard/access')).data
