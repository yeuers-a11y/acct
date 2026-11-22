import { http } from '@/api/client'

/**
 * 周期记账的接口客户端。
 *
 * **它从前是插件**：路径是 `/plugins/com.cwq.periodic/...`，宿主代为转发。
 * 内化进宿主之后，路径变成宿主自己的 `/api/periodic/...` —— 子路径一个字没改，
 * 所以页面里那些 `api.get('/rules')` 照旧能用。
 *
 * **路径校验照旧**：只允许 `/` 开头、字符集受限的相对路径 —— 防的是把用户
 * 可控的串拼进 URL。
 */
const BASE = '/periodic'

const path = value => {
  if (typeof value !== 'string' || !/^\/[a-zA-Z0-9_/-]*$/.test(value) || value.includes('//')) {
    throw new Error('周期记账 API 路径无效')
  }
  return BASE + value
}

export function periodicClient() {
  return Object.freeze({
    get: async (url, params) => (await http.get(path(url), { params })).data,
    post: async (url, data) => (await http.post(path(url), data)).data,
  })
}

export async function periodicAccess() {
  return (await http.get('/periodic/access')).data
}
