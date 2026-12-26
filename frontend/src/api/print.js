import { http, isCanceled } from './client'
import { fontsReady } from '@/utils/printFont'
import { errorText, failureText } from '@/utils/errorText'
import { ElMessage } from 'element-plus'

// ---- HTML 预览（所见即所得，与打印同一份渲染）----
//
// 这里**不再**提供一批 `xxxHtml` / `xxxXlsx` 的 URL 构造器。
// 它们以前是这么用的：`window.open(apiUrl('/books/1/print/vouchers.html'))`。
// 那条路走不通 —— token 存在 localStorage、由 axios 拦截器注入请求头，
// `window.open` 发出去的裸请求没有 Authorization，后端直接 401，
// 用户看到的是一个装着 JSON 错误的新标签页。
// 现在统一走下面的 `downloadFile()` / `loadPrintHtml()`，由它们带鉴权。
// 所以那些构造器留着只会让人以为还能用 —— 删掉。

/**
 * 按**草稿**模板渲染一页预览 HTML。
 *
 * 用 POST 而不是 GET：草稿是整个模板 JSON，塞不进 URL（而且模板名可能很长）。
 * 服务端只渲染不落库，所以可以一边调版式一边看效果。
 */
export const previewHtml = (bookId, payload) =>
  http.post(`/books/${bookId}/print/preview`, payload, { responseType: 'text' })
    .then((r) => r.data)

// ---- 打印模板 ----
export const templateMeta = (bookId) => http.get(`/books/${bookId}/print/templates/meta`).then(r => r.data)
export const templates = (bookId) => http.get(`/books/${bookId}/print/templates`).then(r => r.data)
export const templateDetail = (bookId, id) => http.get(`/books/${bookId}/print/templates/${id}`).then(r => r.data)
export const createTemplate = (bookId, payload) => http.post(`/books/${bookId}/print/templates`, payload).then(r => r.data)
export const updateTemplate = (bookId, id, payload) => http.put(`/books/${bookId}/print/templates/${id}`, payload).then(r => r.data)
export const deleteTemplate = (bookId, id) => http.delete(`/books/${bookId}/print/templates/${id}`).then(r => r.data)
export const copyTemplate = (bookId, id) => http.post(`/books/${bookId}/print/templates/${id}/copy`).then(r => r.data)


// ---------------------------------------------------------------------
// HTML 打印是「带鉴权取回 HTML -> 交给浏览器渲染」，而不是直接把 URL 丢给
// window.open / iframe.src。后者不会带 Authorization 头（token 存在
// localStorage，由 axios 拦截器注入），后端会直接返回 401。
// ---------------------------------------------------------------------

/** 取回打印页的 HTML 源码（**本文件内部用**，不走 window.open —— 那样不带鉴权） */
const fetchPrintHtml = (path, params = {}, options = {}) =>
  http.get(path, { ...options, params, responseType: 'text' }).then((r) => r.data)

/**
 * 取回打印页的 HTML。**成功与失败都用同一个形状返回**：``{ html, error }``。
 *
 * **为什么不在这里弹 toast。** 预览失败时，服务端那句话（「这次打印要带
 * N 张发票，超过单次上限 200 张…」「发票原件无法打印…」）正是用户能照着
 * 改的那句话；弹一下就消失的 toast 留不住它，而弹窗里那条常驻提示如果只写
 * 「生成失败」，用户只能去猜是模板、范围还是网络。所以这里把话交回调用方，
 * 由弹窗**常驻**显示。
 *
 * 请求带 ``silent``：全局拦截器不再额外弹一条 —— 否则同一个错误弹两次，
 * 而且 toast 与弹窗说的不是同一件事。
 *
 * 取消（用户改了设置、旧请求被 abort）不是错误，返回空 ``error``。
 */
export async function loadPrintHtml(path, params = {}, options = {}) {
  try {
    return { html: await fetchPrintHtml(path, params, { silent: true, ...options }), error: '' }
  } catch (e) {
    if (isCanceled(e)) return { html: '', error: '' }
    if (e?.response) {
      let data = e.response.data
      // HTML 请求使用 responseType=text，失败时的 JSON 也会作为字符串返回。
      if (typeof data === 'string') {
        try { data = JSON.parse(data) } catch { data = null }
      }
      return { html: '', error: errorText({ response: { data } }, '打印内容生成失败') }
    }
    if (e?.code === 'ECONNABORTED') {
      return {
        html: '',
        error: '生成预览超时（30 秒）：请少选几个月，或关闭「发票打印」后重试',
      }
    }
    return { html: '', error: errorText(e, '打印内容生成失败') }
  }
}

/**
 * 把打印页 HTML 写进新窗口，**但不唤起打印**。
 *
 * 打印不该由「点一下按钮」直接发生：纸型、模板、范围都得先让人看过一眼。
 * 唤起打印交给 {@link printWindow}，由调用方在自己的弹窗里决定时机。
 */
export function openPrintWindow(html) {
  const w = window.open('', '_blank')
  if (!w) {
    ElMessage.warning('浏览器拦截了新窗口，请允许弹出窗口后重试')
    return null
  }
  w.document.open()
  w.document.write(html)
  w.document.close()
  return w
}

/** 一次解码几张发票图。**不能一次全解**：200 张 300 DPI 的图同时解码，
 * 浏览器内存峰值能顶到 GB 级，而打印窗口本身还开着。 */
const DECODE_BATCH = 6
/** 等图片与字体的总上限。200 张票在 5 Mbps 出网上首次取回就可能要几十秒，
 * 但**不能无限等** —— 挂住时既不报错也不出纸，用户只看到「点了没反应」。 */
const PRINT_READY_TIMEOUT_MS = 120000

async function decodeImages(doc, signal) {
  const images = Array.from(doc.images || [])
  let next = 0
  const worker = async () => {
    while (next < images.length) {
      if (signal?.aborted) return
      const img = images[next++]
      await img.decode()
    }
  }
  await Promise.all(
    Array.from({ length: Math.min(DECODE_BATCH, images.length) }, worker))
}

function printAbortError() {
  const error = new Error('print-aborted')
  error.name = 'AbortError'
  return error
}

function waitForPrintWindow(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(printAbortError())
      return
    }
    let onAbort
    const timer = setTimeout(() => {
      if (signal && onAbort) signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    if (!signal) return
    onAbort = () => {
      clearTimeout(timer)
      reject(printAbortError())
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

/** 对已打开的打印窗口唤起打印。等字体与布局稳定再打，否则 Chrome 偶尔会打出空白页。
 *
 * 返回 **true 才真的唤起了打印**：超时或发票图解码失败时返回 false 并说明原因 ——
 * 调用方据此决定收不收弹窗。一律 resolve 的话，弹窗一关用户就以为打完了。
 */
export async function printWindow(w, options) {
  if (!w) return Promise.resolve(false)
  const signal = options?.signal
  if (signal?.aborted) return false
  // **先等字体加载完，再唤起打印。**
  //
  // 打印页可以内嵌一份随应用发布的字体（模板里的「锁定字体」）。字体没到位时
  // 浏览器先拿系统字体排版 —— 那时按打印，纸上出来的是**系统字体**那一版，
  // 与用户看到的预览不是同一份版式，正是「所见即所得」要消灭的东西。
  //
  // 字体加载失败时不能卡住打印：fontsReady 内部有上限，超时就放行。
  let timeout
  let onAbort
  const stopped = signal
    ? new Promise((_, reject) => {
        onAbort = () => reject(printAbortError())
        signal.addEventListener('abort', onAbort, { once: true })
      })
    : null
  // **返回这条 Promise**：调用方要等真正唤起打印再收起弹窗 /
  // 复位「打印中」—— 否则用户看到按钮不转了，纸上却半天没动静。
  try {
    const ready = Promise.all([
      fontsReady(w.document),
      decodeImages(w.document, signal),
    ])
    const timeoutReady = new Promise((_, reject) => {
      timeout = setTimeout(
        () => reject(new Error('print-ready-timeout')), PRINT_READY_TIMEOUT_MS)
    })
    const waits = [ready, timeoutReady]
    if (stopped) waits.push(stopped)
    await Promise.race(waits)
    clearTimeout(timeout)
    timeout = null
    // 等字体与布局稳定再唤起打印，否则 Chrome 偶尔会打出空白页
    await waitForPrintWindow(600, signal)
    if (signal?.aborted) return false
    w.focus()
    w.print()
    return true
  } catch (error) {
    if (error?.name === 'AbortError' || signal?.aborted) return false
    ElMessage.error(
      '发票原件还没加载完，请稍后再打印；若一直这样，请关闭「发票打印」后重试')
    return false
  } finally {
    clearTimeout(timeout)
    if (signal && onAbort) signal.removeEventListener('abort', onAbort)
  }
}

/**
 * 带鉴权下载文件。
 *
 * **不能用 `window.open(拼接出来的 URL)`**：token 存在 localStorage，由 axios 拦截器
 * 注入到请求头，`window.open` 发出去的裸请求没有 Authorization，后端直接 401，
 * 用户看到的是新标签页里一个 JSON 错误，而不是文件。
 * 返回 true 表示已触发保存；失败时已提示并返回 false，调用方可据此保留弹窗。
 */
export async function downloadFile(path, params = {}, fallbackName = '导出.xlsx') {
  let res
  try {
    // 响应体为 blob，错误体由此处解包后统一提示，避免与全局拦截器双弹窗。
    res = await http.get(path, { params, responseType: 'blob', silent: true })
  } catch (e) {
    // 出错时 axios 抛异常，响应体也是 blob，得自己解
    const detail = await blobDetail(e?.response)
    ElMessage.error(detail || failureText(e, '导出失败'))
    return false
  }
  if ((res.headers['content-type'] || '').includes('application/json')) {
    ElMessage.error((await blobDetail(res)) || '导出失败')
    return false
  }
  saveBlob(res.data, filenameOf(res) || fallbackName)
  return true
}

/**
 * 从 blob 响应里取出后端那句中文说明（**取不到就返回 null**，由调用方兜底）。
 *
 * **必须是 async**：`res.data.text()` 返回的是 Promise，不是字符串。
 * 直接 JSON.parse 它会拿到 "[object Promise]" 抛 SyntaxError，被下面的 catch
 * 吞掉，于是**永远**返回 null —— 所有下载失败都只剩一句笼统的「导出失败」，
 * 后端写好的原因（哪一批、为什么不行）一句也传不到界面上。
 */
async function blobDetail(res) {
  try {
    const data = JSON.parse(await res.data.text())
    return (typeof errorText === 'function' ? errorText({ response: { data } }, '') : data?.detail) || null
  } catch {
    return null
  }
}

function filenameOf(res) {
  const cd = res.headers['content-disposition'] || ''
  const star = /filename\*=UTF-8''([^;]+)/i.exec(cd)
  if (star) return decodeURIComponent(star[1])
  const plain = /filename="?([^";]+)"?/i.exec(cd)
  return plain ? decodeURIComponent(plain[1]) : null
}

function saveBlob(data, name) {
  const url = URL.createObjectURL(new Blob([data]))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}
