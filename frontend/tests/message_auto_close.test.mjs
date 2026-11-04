import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC = fileURLToPath(new URL('../src/', import.meta.url))
const CSS = fs.readFileSync(path.join(SRC, 'styles/main.css'), 'utf8')

function sourceFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(file)
    return /\.(js|vue)$/.test(entry.name) ? [file] : []
  })
}

test('全站消息提示不接收鼠标事件，悬停不会暂停自动关闭', () => {
  assert.match(CSS, /\.el-message \{ pointer-events: none; \}/)
})

test('没有任何消息被配置成常驻', () => {
  for (const file of sourceFiles(SRC)) {
    const source = fs.readFileSync(file, 'utf8')
    assert.doesNotMatch(source, /duration\s*:\s*0\b/, `${file} 仍有常驻消息`)
  }
})
