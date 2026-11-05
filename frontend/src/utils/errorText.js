/**
 * 从 axios 错误里取出**给人看的那句话**。**唯一的一份实现**（§4.5）。
 *
 * 后端的 ``detail`` 有三种形态：
 *
 *   · **纯字符串**——``{detail: "只有系统管理员可以访问"}``；
 *   · **结构化**——``{detail: {code: "MFA_REAUTH_REQUIRED", message: "该操作需要…"}}``
 *     （「近期二次验证」闸门那条，见 backend/app/core/deps.py 里的
 *     ``MFA_REAUTH_REQUIRED``）；
 *   · **数组**——FastAPI 的 422 校验错误，形如 ``[{loc: [...], msg: "..."}]``。
 *
 * **为什么不能把 detail 直接丢给 ElMessage**：结构化那一种会被渲染成
 * ``[object Object]`` —— 界面上甩出一串没头没尾的方括号括号，
 * 而这恰恰是**管理员在高危动作上撞闸门时**最需要看懂的一句提示。
 *
 * **为什么收在一处**：同一个错误在 UserAdmin / MfaSettings / NotifySettings
 * 各写一遍取值逻辑，就会各写错一遍 —— 而「有的地方显示中文、有的地方显示
 * ``[object Object]``」这种不一致，是最难被测出来的那种。
 *
 * @param {any} error axios 错误（或任何带 response.data.detail 的东西）
 * @param {string} [fallback] 连兜底文案都没有时的最后一句
 * @returns {string}
 */
export function errorText(error, fallback = '操作失败') {
  const detail = error?.response?.data?.detail

  if (typeof detail === 'string' && detail) return detail

  if (Array.isArray(detail)) {
    const parts = detail.map((d) => d?.msg || d?.message).filter(Boolean)
    if (parts.length) return parts.join('；')
  }

  if (detail && typeof detail === 'object') {
    // **有 message 就用 message**：``code`` 是给程序看的，
    // 甩到界面上对用户没有意义（「MFA_REAUTH_REQUIRED：…」这种）。
    if (typeof detail.message === 'string' && detail.message) return detail.message
    if (typeof detail.msg === 'string' && detail.msg) return detail.msg
    if (typeof detail.code === 'string' && detail.code) return detail.code
  }

  // axios 的 ``message`` 是「Request failed with status code 500」这类**机器话**。
  //
  // 后端**答了话**却没给出可用的话时，调用方给的兜底文案比它强 ——
  // 甩一句英文机器话给用户，不如甩一句「结账失败」。
  // 只有「连 response 都没有」（真·网络错误）才轮到 error.message。
  if (!error?.response && typeof error?.message === 'string' && error.message) {
    return error.message
  }
  return fallback
}

/**
 * 三句**机器话**的人话版本。与 http 拦截器共用**同一份文案** ——
 * 同一件事说两遍是噪音，而文案抄成两份就会漂。
 */
export const NETWORK_ERROR_TEXT = '网络异常：请求没有发出去或没有收到回应，请检查网络后重试'
export const TIMEOUT_ERROR_TEXT = '请求超时（30 秒），请检查网络后重试'

/**
 * 一趟失败的**最终那句话** —— 给「请求标了 ``silent``、页面自己报错」的那一路用。
 *
 * **为什么需要它**：全局拦截器（``api/client.js``）默认是「谁失败谁出声」，
 * 而请求标了 ``silent`` 之后它就闭嘴了 —— 那一趟失败的话必须由调用方说。
 * 这里把「后端说了什么 / 网络断了 / 后端没开口」三种情况收成一句话。
 *
 * **不要用它去替换拦截器**：拦截器认的是「有没有可用的话」，这里多认一层
 * 「网络断了」—— 页面自己报错的那一路需要这句中文，拦截器那一路早就有了。
 *
 * @param {any} error axios 错误
 * @param {string} [fallback] 连兜底文案都没有时的最后一句
 * @returns {string}
 */
export function failureText(error, fallback = '操作失败') {
  // 后端答了话 → 原样给出它那句话（字符串逐字、数组连起来、结构化取 message）
  if (error?.response) return errorText(error, fallback)

  // axios 的网络 / 超时失败 → 说人话（axios 自己的 message 是英文机器话）
  if (error?.config || error?.isAxiosError) {
    return error.code === 'ECONNABORTED' ? TIMEOUT_ERROR_TEXT : NETWORK_ERROR_TEXT
  }

  // 应用自己抛的错 → 它自己写的那句话（不是网络问题，别硬说成网络异常）
  return errorText(error, fallback)
}
