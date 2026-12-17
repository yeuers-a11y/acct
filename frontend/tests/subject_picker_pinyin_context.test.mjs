import assert from 'node:assert/strict'
import fs from 'node:fs'

const PICKER = fs.readFileSync(
  new URL('../src/components/SubjectPicker.vue', import.meta.url), 'utf8')

const thenBlock = PICKER.match(
  /ensurePinyin\(\)\.then\(\(([^)]*)\)\s*=>\s*\{([\s\S]*?)\}\)/,
)
assert.ok(thenBlock, '找不到拼音字典加载完成后的回调')

function makeCallback() {
  const dictReady = { value: false }
  const factory = new Function('deps', `
    let alive = true
    const { dictReady } = deps
    return {
      callback: (${thenBlock[1]}) => {${thenBlock[2]}},
      unmount() { alive = false },
    }
  `)
  return { ...factory({ dictReady }), dictReady }
}

let pass = 0
let fail = 0
function test(name, fn) {
  try {
    fn()
    console.log('  OK   ' + name)
    pass++
  } catch (error) {
    console.log('  FAIL ' + name + '\n       ' + String(error.message).split('\n')[0])
    fail++
  }
}

console.log('== 科目选择器：拼音字典的加载与离页 ==')

test('字典加载成功：标记已就绪，让当前搜索重新过滤', () => {
  const page = makeCallback()
  page.callback(() => () => [])
  assert.equal(page.dictReady.value, true)
})

test('字典加载失败：不能置成已就绪，下一次输入仍可重试', () => {
  const page = makeCallback()
  page.callback(null)
  assert.equal(page.dictReady.value, false, '加载失败仍被标成已就绪，之后不会再重试')
})

test('字典晚回时页面已卸载：不再改写旧实例状态', () => {
  const page = makeCallback()
  page.unmount()
  page.callback(() => () => [])
  assert.equal(page.dictReady.value, false, '离页后仍把旧实例标成了已就绪')
})

test('卸载钩子标记失活，并保留监听与 resize 清理', () => {
  const unmount = PICKER.match(/onBeforeUnmount\(\(\) => \{[\s\S]*?\n\}\)/)
  assert.ok(unmount, '找不到科目选择器的卸载钩子')
  assert.match(unmount[0], /alive = false/)
  assert.match(unmount[0], /onResize\.cancel\(\)/)
  assert.match(unmount[0], /removeEventListener\('mousedown'/)
  assert.match(unmount[0], /removeEventListener\('resize'/)
})

console.log(`OK  subject_picker_pinyin_context: ${pass} passed, ${fail} failed`)
process.exit(fail === 0 ? 0 : 1)
