/**
 * 打印弹窗提交期间的入口与关闭互斥。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'

const DIALOG = fs.readFileSync(
  new URL('../src/components/PrintDialog.vue', import.meta.url), 'utf8')

function grabFn(name) {
  const match = new RegExp(`(?:async\\s+)?function\\s+${name}\\s*\\(`).exec(DIALOG)
  assert.ok(match, `源码里找不到 function ${name}(`)
  const open = DIALOG.indexOf('{', DIALOG.indexOf('(', match.index))
  let depth = 0
  let quote = null
  for (let index = open; index < DIALOG.length; index++) {
    const char = DIALOG[index]
    if (quote) {
      if (char === '\\') { index++; continue }
      if (char === quote) quote = null
      continue
    }
    if (char === "'" || char === '"' || char === '`') {
      quote = char
      continue
    }
    if (char === '{') depth++
    if (char === '}' && --depth === 0) return DIALOG.slice(match.index, index + 1)
  }
  throw new Error(`${name} 的函数体没配平`)
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

function makeHarness(handlers = {}) {
  const calls = { opens: 0, waits: 0 }
  const state = {
    printing: { value: false },
    loading: { value: false },
    error: { value: '' },
    html: { value: '<html>preview</html>' },
    visible: { value: true },
  }
  const doPrint = new Function('deps', `
    const {
      printing, loading, error, html, visible,
      openPrintWindow, printWindow,
    } = deps
    let printSeq = 0
    let printController = null
    ${grabFn('doPrint')}
    return doPrint
  `)({
    ...state,
    openPrintWindow(doc) {
      calls.opens++
      return (handlers.open || (() => ({ doc })))(doc)
    },
    printWindow(window) {
      calls.waits++
      return (handlers.wait || (async () => true))(window)
    },
  })
  return { doPrint, ...state, calls }
}

let pass = 0
let fail = 0
async function test(name, fn) {
  try {
    await fn()
    console.log(`  OK   ${name}`)
    pass++
  } catch (error) {
    console.log(`  FAIL ${name}\n       ${String(error.message).split('\n')[0]}`)
    fail++
  }
}

await test('打印窗口等待期间连续触发只打开一趟，完成后关闭弹窗', async () => {
  const gate = deferred()
  const page = makeHarness({ wait: () => gate.promise })

  const first = page.doPrint()
  await page.doPrint()
  assert.equal(page.calls.opens, 1)
  assert.equal(page.printing.value, true)

  gate.resolve(true)
  await first
  assert.equal(page.printing.value, false)
  assert.equal(page.visible.value, false)
})

await test('打印窗口没唤起或等待失败时保留弹窗并释放写锁', async () => {
  const page = makeHarness({ open: () => null })
  await page.doPrint()
  assert.equal(page.printing.value, false)
  assert.equal(page.visible.value, true)

  const failed = makeHarness({ wait: async () => false })
  await failed.doPrint()
  assert.equal(failed.printing.value, false)
  assert.equal(failed.visible.value, true)
})

await test('打印在途时冻结弹窗关闭、设置表单、取消与再次打印', () => {
  const dialog = (DIALOG.match(/<el-dialog(?=\s)[^>]*>/) || [''])[0]
  assert.match(dialog, /:close-on-press-escape="!printing"/)
  assert.match(dialog, /:show-close="!printing"/)
  assert.match(DIALOG, /<el-form label-position="top" size="default" :disabled="printing">/)
  assert.match(DIALOG, /<el-button :disabled="printing" @click="visible = false">取消<\/el-button>/)
  assert.match(
    DIALOG,
    /:loading="printing" :disabled="printing \|\| loading \|\| !!error \|\| !html" @click="doPrint"/,
  )
})

console.log(`\n${fail === 0 ? 'OK' : 'FAIL'}  print_dialog_action_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
