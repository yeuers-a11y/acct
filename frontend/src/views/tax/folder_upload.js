/**
 * 「上传文件夹」的文件挑选与批量上传（src/views/tax/folder_upload.js）。
 *
 * **递归是浏览器给的**：`webkitdirectory` 选目录时，浏览器把整棵目录树摊平成
 * 一个文件列表 —— 子目录里的 PDF 一样在里面，路径留在 `webkitRelativePath`。
 * 所以这里不需要自己递归目录，只需要挑出 PDF。
 *
 * 两条容易踩的：
 *
 *  ① **并发不能开满**：一份申报表 PDF 的解析是 CPU 密集的（逐字取坐标），
 *     一次几十份同时打过来只会把后端 worker 队列堵死。固定 3 份。
 *  ② **一份坏的不该拖累其余**：逐份成败，失败的记下来最后一起说。
 */

/** 只要 PDF：申报表导出件就是 PDF，其余（图片、Excel）不参与比对。 */
export function pickPdfs(files) {
  return (files || []).filter((f) => /\.pdf$/i.test(f.name || ''))
}

/** 给人看的名字：目录里的相对路径（根目录下的文件就是文件名）。 */
export function displayName(file) {
  return file.webkitRelativePath || file.name || ''
}

/**
 * 固定并发的跑批：窗口一直占着，但同时在飞的不超过 limit 份。
 *
 * **逐个成败**：worker 抛出的错会被记下，不中断整批。
 *
 * @returns {Promise<{ok: number, failed: {name: string, error: string}[]}>}
 */
export async function uploadFolder(files, { upload, limit = 3, onProgress } = {}) {
  const items = pickPdfs(files)
  const failed = []
  let ok = 0
  let cursor = 0
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (cursor < items.length) {
      const file = items[cursor++]
      try {
        await upload(file)
        ok += 1
      } catch (e) {
        failed.push({
          name: displayName(file),
          error: e?.response?.data?.detail || e?.message || '上传失败',
        })
      }
      onProgress?.(ok + failed.length, items.length)
    }
  })
  await Promise.all(runners)
  return { ok, failed, total: items.length }
}
