// 用生产产物起一个本地服务（/api 代理到本地后端 8000），供生产行为复现。
// 用法：node tools/uitest/serve_dist.mjs [端口]
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = fs.realpathSync(fileURLToPath(new URL('../../frontend/dist/', import.meta.url)))
const PORT = Number(process.argv[2] || 5180)

const TYPES = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.woff2': 'font/woff2', '.woff': 'font/woff', '.ttf': 'font/ttf', '.ico': 'image/x-icon'
}

http.createServer((req, res) => {
  if (req.url.startsWith('/api/')) {
    const p = http.request({
      host: '127.0.0.1', port: 8000, path: req.url, method: req.method,
      headers: { ...req.headers, host: '127.0.0.1:8000' }
    }, (up) => { res.writeHead(up.statusCode, up.headers); up.pipe(res) })
    p.on('error', () => { res.writeHead(502); res.end('{}') })
    req.pipe(p)
    return
  }
  let clean = req.url.split('?')[0]
  try { clean = decodeURIComponent(clean) } catch { res.writeHead(400); res.end(); return }
  let file = path.resolve(ROOT, clean.replace(/^[/\\]+/, ''))
  if (!(file === ROOT || file.startsWith(ROOT + path.sep))) { res.writeHead(404); res.end(); return }
  if (!fs.existsSync(file) || fs.statSync(file).isDirectory()) file = path.join(ROOT, 'index.html')
  file = fs.realpathSync(file)
  if (!(file === ROOT || file.startsWith(ROOT + path.sep))) { res.writeHead(404); res.end(); return }
  const ext = path.extname(file)
  res.writeHead(200, { 'Content-Type': TYPES[ext] || 'application/octet-stream' })
  fs.createReadStream(file).pipe(res)
}).listen(PORT, '127.0.0.1', () => console.log('dist served at http://127.0.0.1:' + PORT))
