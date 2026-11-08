/**
 * 新增科目弹窗的**上级科目**判定（用户 2026-11-08 批注）。
 *
 * 用户在凭证的科目格里填/点了 **11220402**（那本身就是个已有的下级科目），
 * 再点「＋点击添加」，要的是：
 *   · **上级科目 = 11220402**（人指着的那个）
 *   · **科目编码 = 自动分配一个没用过的**（1122040208），不是把填的号原样当编码
 *
 * 以前：编码留着 11220402、上级退到 112204 —— 保存必被服务端拒（编码重复）；
 * 什么都没填只点了那一行时更糟：上级空着，编码自动接成 '0602' 这种废号。
 *
 * 这里从**真源码**里跑两段判定：utils 的 pointedSubject / nextCode，
 * 以及面板真在用的 onAdd（抠出来装进 new Function 跑）。
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const PICKER = fs.readFileSync(
  new URL('../src/components/SubjectPicker.vue', import.meta.url), 'utf8')
const DIALOG = fs.readFileSync(
  new URL('../src/components/SubjectFormDialog.vue', import.meta.url), 'utf8')
const VOUCHER = fs.readFileSync(
  new URL('../src/views/voucher/VoucherEdit.vue', import.meta.url), 'utf8')

const { createServer } = await import('vite')
const vite = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
})
const { pointedSubject, nextCode } = await vite.ssrLoadModule('/src/utils/subjectCode.js')
await vite.close()

/** 抠出一个函数（从函数头到它在行首的那个右花括号）。 */
function funcBlock(src, header) {
  const a = src.indexOf(header)
  assert.ok(a !== -1, `源码里找不到 ${header}`)
  const b = src.indexOf('\n}\n', a)
  assert.ok(b > a, `源码里找不到 ${header} 的结尾`)
  return src.slice(a, b + 3)
}

const subjects = [
  { id: 1, code: '1001', name: '库存现金', level: 1 },
  { id: 2, code: '1122', name: '应收账款', level: 1 },
  { id: 3, code: '112204', name: '欠物业管理费现用', level: 2 },
  { id: 4, code: '11220402', name: '量体裁商业', level: 3 },
  { id: 5, code: '1122040207', name: '负1层9', level: 4 }
]

let pass = 0, fail = 0
const tests = []
const t = (name, fn) => tests.push([name, fn])

console.log('== 一、人指着的是哪个已有科目 ==')

t('敲进去的号已经存在 → 它就是上级（不是新科目的编码）', () => {
  assert.equal(pointedSubject(subjects, '11220402', '')?.code, '11220402')
})

t('什么都没敲、点了面板里那一行 → 那一行就是上级', () => {
  assert.equal(pointedSubject(subjects, '', '11220402')?.code, '11220402')
})

t('敲进去的号**不存在** → 不是上级（那是人要照着建的新号）', () => {
  assert.equal(pointedSubject(subjects, '11229999', ''), null)
})

t('敲的是名字 → 名字进名称框，上级看点过的那一行', () => {
  assert.equal(pointedSubject(subjects, '工商银行', '11220402')?.code, '11220402')
})

t('什么都没指 → 没有上级', () => {
  assert.equal(pointedSubject(subjects, '', ''), null)
})

console.log('')
console.log('== 二、编码自动分配 ==')

t('上级底下的下一个号：11220402 底下有 …207 → 接 1122040208', () => {
  const parent = {
    id: 4, code: '11220402', level: 3,
    children: [{ id: 5, code: '1122040207' }]
  }
  assert.equal(nextCode('4-2-2-2', parent, subjects), '1122040208')
})

t('没有上级时接的是**一级**科目，不会接出 0602 这种废号', () => {
  const code = nextCode('4-2-2-2', null, [
    { id: 1, code: '1001', level: 1 },
    { id: 6, code: '1122040206', level: 4 }
  ])
  assert.equal(code, '1002',
    `一级接号算成了 ${code} —— 摊平的树里那些十位的号混进来了`)
  assert.match(code, /^\d{4}$/, '一级科目该是四位')
})

console.log('')
console.log('== 三、面板把「人指着的那一行」带出去 ==')

const ON_ADD = funcBlock(PICKER, 'function onAdd() {')
/** 跑面板真在用的那段 onAdd */
function runOnAdd({ keyword = '', lastClicked = null, current = null } = {}) {
  const emitted = []
  const factory = new Function(
    'open', 'keyword', 'lastClicked', 'current', 'emit',
    `${ON_ADD}\nreturn onAdd`)
  factory(
    { value: true },
    { value: keyword },
    { value: lastClicked },
    { value: current },
    (name, payload) => emitted.push([name, payload])
  )()
  return emitted
}

t('敲了字就以字为准（不把人指着的另一行带过去）', () => {
  const emitted = runOnAdd({
    keyword: '11220402', lastClicked: { code: '1001' }, current: { code: '1001' }
  })
  assert.deepEqual(emitted, [['add', { keyword: '11220402', code: '' }]])
})

t('没敲字、点过那一行 → 那一行的编码带出去', () => {
  const emitted = runOnAdd({ keyword: '', lastClicked: { code: '11220402' } })
  assert.deepEqual(emitted, [['add', { keyword: '', code: '11220402' }]])
})

t('没敲字、也没点过 → 用格子里已经填着的那个', () => {
  const emitted = runOnAdd({ keyword: '', current: { code: '1001' } })
  assert.deepEqual(emitted, [['add', { keyword: '', code: '1001' }]])
})

t('面板把点过的那一行记下来了（onRow / toggleRow 都记）', () => {
  assert.match(PICKER, /lastClicked\.value = n/, '点过哪一行没记下来')
  assert.match(PICKER, /const lastClicked = ref\(null\)/, '没有 lastClicked')
})

console.log('')
console.log('== 四、弹窗与凭证页接上了 ==')

t('弹窗有 contextCode（人指着的那个已有科目）', () => {
  assert.match(DIALOG, /contextCode:\s*\{\s*type:\s*String,\s*default:\s*''\s*\}/,
    '弹窗没有 contextCode')
})

t('弹窗用的是那份共用判定（pointedSubject）', () => {
  assert.match(DIALOG, /pointedSubject\(allSubjects\.value, typed, ctx\)/,
    '弹窗没用共用的判定 —— 跟测试里的那份不是一个口径')
})

t('上级下拉一层一层往下带（四级科目也要能选）', () => {
  assert.match(DIALOG, /children: \(n\.children \|\| \[\]\)\.map\(toSelectNode\)/,
    '下拉还是只摆三层 —— 拿三级科目当上级时显示不出来')
})

t('凭证页把 keyword 与 code 两样都带过去', () => {
  assert.match(VOUCHER, /ctx\?\.keyword/, '凭证页没取 keyword')
  assert.match(VOUCHER, /ctx\?\.code/, '凭证页没取指着的那个科目')
  assert.match(VOUCHER, /:context-code="subjectContextCode"/, '凭证页没把 contextCode 传给弹窗')
})

for (const [name, fn] of tests) {
  try {
    fn()
    pass += 1
    console.log(`  OK   ${name}`)
  } catch (e) {
    fail += 1
    console.log(`  FAIL ${name}`)
    console.log(`       ${e.message}`)
  }
}
console.log(`\n通过 ${pass} / 失败 ${fail}`)
if (fail) process.exitCode = 1
