/**
 * 审核深链接的**安全回跳**。
 *
 * AI 生成的审核链接形如 `#/mcp-review/<提案号>?book_id=<账套>`。
 * 未登录时打开它会被路由守卫送到登录页，登录（含二次验证）通过后必须回到
 * **同一个提案** —— 否则「点链接 → 登录 → 掉到账套列表」那次审核就没法做。
 *
 * **回跳目标由 URL 决定，所以校验必须严**：外站地址、本站别的路由、带别的
 * 参数、提案号里混进 `/ . : @ \` 之类能把路径带出这段的字符，一律拒掉。
 * 只认这一条路径、这一个整数参数 —— 松一点就是 open redirect。
 *
 * 存 sessionStorage 而不是 query：401 拦截器会把 hash 直接改写成登录页
 * （api/client.js），query 里的回跳目标会跟着丢失；sessionStorage 按标签页
 * 隔离，正好是「这个标签页登录完回哪儿」的语义。
 */

const REVIEW_PATH_RE = /^\/mcp-review\/([A-Za-z0-9_-]{8,128})(?:\?book_id=([1-9]\d{0,15}))?$/

export const REVIEW_REDIRECT_KEY = 'cwq_review_redirect'
/** 没有回跳目标时登录后去哪儿（原来的行为）。 */
export const REVIEW_HOME = '/books'

/**
 * 把候选串归一成审核页路径；不是**本站审核页**就返回 null。
 *
 * @param {string} value 可能是 `#/mcp-review/x?book_id=1`、`/mcp-review/x?book_id=1`
 * @returns {string|null} `/mcp-review/x?book_id=1`
 */
export function reviewRedirectPath(value) {
  if (typeof value !== 'string' || !value) return null
  let path = value.trim()
  if (path.startsWith('#')) path = path.slice(1)
  // 万一有人把 `/#/mcp-review/...` 这种写法传进来
  if (path.startsWith('/#')) path = path.slice(2)
  const m = REVIEW_PATH_RE.exec(path)
  if (!m) return null
  return m[2] ? `/mcp-review/${m[1]}?book_id=${m[2]}` : `/mcp-review/${m[1]}`
}

function storage() {
  try {
    return typeof sessionStorage !== 'undefined' ? sessionStorage : null
  } catch {
    // 隐私模式/被禁用：存取会抛。回跳丢了就退到默认页，不能因此崩掉登录。
    return null
  }
}

/** 记下「登录后回这个审核页」。不是审核页就什么都不记。 */
export function rememberReviewRedirect(value) {
  const path = reviewRedirectPath(value)
  if (!path) return false
  const s = storage()
  if (!s) return false
  try {
    s.setItem(REVIEW_REDIRECT_KEY, path)
    return true
  } catch {
    return false
  }
}

/** 取出并**清掉**回跳目标 —— 只回跳一次，失败也不反复带人绕圈。 */
export function consumeReviewRedirect() {
  const s = storage()
  if (!s) return null
  let raw = null
  try {
    raw = s.getItem(REVIEW_REDIRECT_KEY)
    s.removeItem(REVIEW_REDIRECT_KEY)
  } catch {
    return null
  }
  return reviewRedirectPath(raw)
}

/** 登录成功后该去的路径：有合法回跳就回去，否则按老行为去账套列表。 */
export function afterLoginPath() {
  return consumeReviewRedirect() || REVIEW_HOME
}
