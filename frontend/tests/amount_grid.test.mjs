/**
 * 金额格的输入口径（utils/amountGrid.js）。
 *
 * 用户点名的一条：**负号是格子的属性，不是插在数字中间的一个字符**。
 * 光标在哪一位数上都一样，按一下整格翻负、再按一下翻回来；
 * 一个键只管一件事，不必先把光标挪到最前头。
 *
 * 跟 balance_sign 一样：用 vite 的 ssrLoadModule 加载**线上那份源码**，不复制逻辑。
 */
import { createServer } from 'vite'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('../', import.meta.url))
const {
  toggleAmountSign, sanitizeAmount, sanitizeAmountDetailed, amountInputText,
  amountToNumber, caretBoundary, distributeAmount,
  amountDelete, amountRedoDec,
  MAX_INT_DIGITS, MAX_MONEY_INT_DIGITS, inspectAmount,
  moneyCents, centsToText, absMoneyText,
} = await createServer({
  root: ROOT, logLevel: 'error', server: { middlewareMode: true }
}).then(s => s.ssrLoadModule('/src/utils/amountGrid.js'))

let pass = 0, fail = 0
const t = (name, fn) => { try { fn(); console.log('  OK   ' + name); pass++ }
  catch (e) { console.log('  FAIL ' + name + '\n       ' + String(e.message).split('\n')[0]); fail++ } }

t('正数按一下「-」：整格翻负（不是插在光标那儿）', () => {
  assert.equal(toggleAmountSign('1234.56'), '-1234.56')
  assert.equal(toggleAmountSign('5'), '-5')
})
t('已经是负数了再按一下：翻回正', () => {
  assert.equal(toggleAmountSign('-1234.56'), '1234.56')
  assert.equal(toggleAmountSign('-5'), '5')
})
t('空格子按一下「-」：先摆好方向，接着敲的数直接成负数', () => {
  assert.equal(toggleAmountSign(''), '-')
  assert.equal(sanitizeAmount(toggleAmountSign('') + '500'), '-500')
})
t('只有一个负号时按一下：清空（空格 ↔ 负号 来回翻）', () => {
  assert.equal(toggleAmountSign('-'), '')
  assert.equal(toggleAmountSign(toggleAmountSign('')), '')
})
t('零没有方向可谈，按空格子算，不摆「-0.00」这种没人写的数', () => {
  assert.equal(toggleAmountSign('0'), '-')
  assert.equal(toggleAmountSign('0.00'), '-')
  assert.equal(toggleAmountSign('-0.00'), '')
})
t('翻完数位不丢：角分、小数都原样带着', () => {
  for (const v of ['1', '1234.56', '0.05', '303000']) {
    assert.equal(toggleAmountSign(toggleAmountSign(v)), v, v)
  }
})
t('刚敲下、还没跟数字的小数点要留在框里', () => {
  assert.equal(amountInputText('2332.', '2332'), '2332.')
  assert.equal(amountInputText('2332.', '2332.5'), '2332.5')
  assert.equal(amountInputText('2332.5', '2332.5'), '2332.5')
  assert.equal(amountInputText('2332', '2332'), '2332')
})
t('没有负号的输入原样过（这一条不能被新逻辑改坏）', () => {
  assert.equal(sanitizeAmount(''), '')
  assert.equal(sanitizeAmount('1234'), '1234')
  assert.equal(sanitizeAmount('1234.567'), '1234.56', '小数只留两位')
  assert.equal(sanitizeAmount('abc'), '', '字母不留')
  assert.equal(sanitizeAmount('-1'), '-1', '红字冲销的负号一路留到底')
})

console.log('')
console.log('== P2-19 全角 / 中文符号要归一化，不是清空 ==')

t('全角数字是同一个数：认回来，不是当垃圾剔掉', () => {
  assert.equal(sanitizeAmount('１２３'), '123', '以前这一条返回空串 —— 人看着像金额格坏了')
  assert.equal(sanitizeAmount('１，２３４．５６'), '1234.56')
})
t('中文/全角句点是小数点，不是垃圾（丢掉它金额凭空大十倍）', () => {
  assert.equal(sanitizeAmount('1。5'), '1.5')
  assert.equal(sanitizeAmount('1．5'), '1.5')
})
t('U+2212 数学减号按负号处理：冲销不能变成再记一遍', () => {
  // 这一条就是本文件开头点名「记账里最贵的一种错」那一种：
  // 真减号被当垃圾字符剔掉，-300 变 300，方向反了
  assert.equal(sanitizeAmount('−100'), '-100')
  assert.equal(sanitizeAmount('－100'), '-100', '全角连字符')
  assert.equal(sanitizeAmount('− 1 0 0'), '-100', '带空格的数学减号')
  assert.equal(distributeAmount('−100').join('').trim(), '−100', '落格后仍然是负的那一笔')
})
t('正号不产生负号', () => {
  assert.equal(sanitizeAmount('＋100'), '100')
  assert.equal(sanitizeAmount('100'), '100')
})
t('U+2212 也认得出「整格翻负」：翻一次回正，再翻一次回负', () => {
  assert.equal(toggleAmountSign('−100'), '100')
  assert.equal(toggleAmountSign(toggleAmountSign('−100')), '-100')
})

console.log('')
console.log('== P2-19 超长输入必须给出可见反馈 ==')

t('10 位整数**不再被截短**：值原样保留，只说「这一格放不下」', () => {
  // 这一条以前断言的是「10 位照样截到 9 位」—— 把**截断**当成了规范。
  // 那正是 P0-1 能活到今天的原因：金额格只有 9 格是**画格子**的事，
  // 而「把读回来的数改小」是**改数** —— 期初余额往返一次就把余额改小了。
  // 截断不能是期望行为：值必须原样保留，由界面说清楚放不下。
  const { value, notices } = sanitizeAmountDetailed('1234567890')
  assert.equal(value, '1234567890', '值不许被改小')
  assert.equal(sanitizeAmount('1234567890'), '1234567890')
  assert.equal(notices.length, 1)
  assert.equal(notices[0].code, 'INT_OVERFLOW', '这是「放不下」，不是「丢了几位」')
  assert.ok(notices[0].text.includes('9'), '提示里要说出格子的容量：' + notices[0].text)
})
t('小数超过分位：截断 + 说明', () => {
  const { value, notices } = sanitizeAmountDetailed('1234.5678')
  assert.equal(value, '1234.56')
  assert.equal(notices[0].code, 'DEC_CLIPPED')
})
t('末尾接着敲：小数位从后往前顶（0.3567 → 0.67，不是 0.35）', () => {
  // 用户 2026-11-02：「我希望我输入后能不断以从后往前覆盖，期望的效果：0.67」
  const { value, notices } = sanitizeAmountDetailed('0.3567', { tail: true })
  assert.equal(value, '0.67')
  assert.deepEqual(notices, [], '让位不是「丢了东西」，不提示')
})
t('末尾接着敲：顶的只是小数，整数一位都不动', () => {
  assert.equal(sanitizeAmountDetailed('1234.567', { tail: true }).value, '1234.67')
  assert.equal(sanitizeAmountDetailed('1234567890123.45', { tail: true }).value, '1234567890123.45')
})
t('中间插进去的照旧按插入算（顶掉的是原来那一位，要说明白）', () => {
  const { value, notices } = sanitizeAmountDetailed('0.375')
  assert.equal(value, '0.37')
  assert.equal(notices[0].code, 'DEC_CLIPPED')
})
t('顶掉的**全是补出来的零**：什么也没丢，不该报警', () => {
  // 真实来路是「光标停在小数段中间、浏览器原生插入」（粘贴也一样）：
  // 「200.00」在角位后头插一个 9 → 「200.090」→ 顶掉的是那个补出来的 0，
  // 屏幕上还是 200.09 —— 弹一句「金额超位：小数只到分」只会把人唬住。
  // （按「.」再敲一位走的是重打角分，压根到不了这里。）
  const { value, notices } = sanitizeAmountDetailed('200.090')
  assert.equal(value, '200.09')
  assert.deepEqual(notices, [], '零不是数据，丢了它什么也没丢')
  // 粘贴「200.500」也是同一条：顶掉的是那个 0。
  assert.deepEqual(sanitizeAmountDetailed('200.500').notices, [])
})
t('没截断时不啰嗦（提示只对真丢了东西的时候说话）', () => {
  assert.deepEqual(sanitizeAmountDetailed('1234.56').notices, [])
  assert.deepEqual(sanitizeAmountDetailed('１２３').notices, [], '全角归一化没丢东西，不该报警')
  assert.deepEqual(sanitizeAmountDetailed('').notices, [])
  assert.deepEqual(sanitizeAmountDetailed('-').notices, [])
})

console.log('')
console.log('== P0-1 读回来的金额不许被改小（截断不能是期望行为）==')
//
// 这一节以前**一条断言都没有** —— 缺口就在这儿：
// 上面那条「10 位照样截到 9 位」守的是**输入路径的提示**，
// 而**读库路径**（期初页 load()、凭证金额格的显示）从来没被测过，
// 于是「读回来的合法值被改小」一路畅通（审查 P0-1 / P-43）。
//
// 下面每一条都是读库路径的契约：值原样留着，改小一个字符都不行。

t('带小数的 10 位整数原样保留（P0-1 的核心断言）', () => {
  assert.equal(sanitizeAmountDetailed('1234567890.12').value, '1234567890.12')
  assert.equal(sanitizeAmount('1234567890.12'), '1234567890.12')
  assert.equal(sanitizeAmount('1000000000.00'), '1000000000.00')
})

t('模型上限（18 位整数）以内一个字符都不动', () => {
  assert.equal(sanitizeAmountDetailed('999999999999999999.99').value, '999999999999999999.99')
  assert.equal(sanitizeAmount('999999999.99'), '999999999.99', '9 位是安全线')
})

t('超过模型上限（18 位整数）才拒绝：不进值 + MONEY_LIMIT', () => {
  const tooBig = '1' + '0'.repeat(20)
  const { value, notices } = sanitizeAmountDetailed(tooBig)
  assert.notEqual(value, tooBig, '超限的数不许进值')
  assert.equal(value, '', '超限的值一律不进（拒绝，不是截断）')
  assert.ok(notices.some((n) => n.code === 'MONEY_LIMIT'), '必须说清是超了模型上限')
})

t('两个上限各管各的：格容量 9 位、模型上限 18 位', () => {
  assert.equal(MAX_INT_DIGITS, 9, '金额格的物理容量（亿…元 九格）')
  assert.equal(MAX_MONEY_INT_DIGITS, 18, '数据模型上限（与后端 MONEY_LIMIT 对齐）')
  assert.equal(inspectAmount('123456789.12').overGrid, false)
  assert.equal(inspectAmount('1234567890.12').overGrid, true)
  assert.equal(inspectAmount('1234567890.12').overModel, false)
  assert.equal(inspectAmount('999999999999999999.99').overGrid, true)
  assert.equal(inspectAmount('999999999999999999.99').overModel, false)
  assert.equal(inspectAmount('1' + '0'.repeat(20)).overModel, true)
})

t('显示层不许再给出第二个（被改小的）数：放不下就不落格', () => {
  // 落格层以前会把 1234567890.12 摆成另一个数（截小的或截尾的）——
  // 同一屏上分录格与合计行差 10 倍，人只能靠猜哪个对（审查 P1-1）。
  // 现在放不下就**不落格**（由显示层改用「原值 + 角标」摆出来）。
  const cells = distributeAmount('1234567890.12')
  assert.equal(cells.length, 11)
  assert.ok(cells.every((c) => c === ''), '放不下就不落格 —— 宁可不摆，也不摆一个错的数')
  assert.equal(cells[0], '', '第 0 格留空，不显示改小的数')
})

t('定点：一分不差，18 位也不掉精度（浮点会改小）', () => {
  assert.equal(moneyCents('1234567890.12'), 123456789012n)
  assert.equal(moneyCents('1241610200.12'), 124161020012n)
  assert.equal(moneyCents('999999999999999999.99'), 99999999999999999999n)
  assert.equal(moneyCents('0.05'), 5n)
  assert.equal(moneyCents('abc'), 0n)
  assert.equal(moneyCents('-'), 0n)
  assert.equal(centsToText(moneyCents('1234567890.12')), '1234567890.12')
  assert.equal(centsToText(moneyCents('-0.05')), '-0.05')
  // 浮点会把同一个数改小 —— 这正是 P0-1 的另一种形态
  assert.notEqual(String(Number('999999999999999999.99')), '999999999999999999.99')
})

t('绝对值走字符串：原值一个字符都不动', () => {
  assert.equal(absMoneyText('-1241610200.12'), '1241610200.12')
  assert.equal(absMoneyText('1241610200.12'), '1241610200.12')
  assert.equal(absMoneyText('999999999999999999.99'), '999999999999999999.99')
  assert.equal(absMoneyText(''), '')
})

console.log('')
console.log('== 认不出来的串一律当空格子（期初余额页靠这条，审计 P2-20） ==')

t('单摆着的负号是空格子，不是 NaN', () => {
  assert.ok(Number.isNaN(Number('-')), 'Number("-") 确实是 NaN —— 这正是坑')
  assert.equal(amountToNumber('-'), 0)
  assert.equal(amountToNumber(''), 0)
  assert.equal(amountToNumber('abc'), 0)
  assert.equal(amountToNumber(null), 0)
})
t('金额照常解析：全角先归一化，负数是真负数', () => {
  assert.equal(amountToNumber('１２３'), 123)
  assert.equal(amountToNumber('−100'), -100)
  assert.equal(amountToNumber('1234.56'), 1234.56)
})
t('NaN 不会被「哪些行有余额」的过滤条件选中（这就是「报了 N 条却存成 0」）', () => {
  const dirty = 'abc'
  const before = Number(dirty) !== 0          // 老写法：NaN !== 0 → 这行被选中
  assert.equal(before, true, '老过滤条件确实会选中脏行')
  assert.equal(amountToNumber(dirty) !== 0, false, '新写法必须把它当空格子')
})

console.log('')
console.log('== P3-7 只有负号时光标画错一格 ==')

t('caretBoundary("-", 0) = 9（负号不占位，第一个数字仍落在元位）', () => {
  assert.equal(caretBoundary('-', 0), 9, '以前是 8 —— 光标凭空短一格')
  assert.equal(caretBoundary('-', 1), 9, '负号两侧是同一条缝，它不是数位')
})
t('负数光标位置也不受负号影响', () => {
  assert.equal(caretBoundary('-1234', 5), 9, '末尾 = 元之后')
  assert.equal(caretBoundary('-1234', 1), 5, '负号后首位数之前')
  assert.equal(caretBoundary('-1234', 0), 5, '负号之前也是同一条缝')
  assert.equal(caretBoundary('1234', 4), 9, '不带负号时口径不变')
})
t('光标与落格反推对得上：任取一串，边界必落在 0-11 且非递减', () => {
  for (const v of ['', '-', '1234', '-1234', '1234.56', '-1234.56', '0.05']) {
    const s = sanitizeAmount(v)
    let prev = -1
    for (let p = 0; p <= s.length; p += 1) {
      const b = caretBoundary(v, p)
      assert.ok(b >= 0 && b <= 11, `${v}@${p} → ${b}`)
      assert.ok(b >= prev, `${v}@${p} 边界倒退了：${prev} → ${b}`)
      prev = b
    }
  }
})

console.log('')
console.log('== 鼠标首次点入金额格：不管点哪儿都先落元/角 ==')

t('首次点击的 firstClick 分支排在 x 定位之前', () => {
  const src = fs.readFileSync(
    new URL('../src/components/AmountGrid.vue', import.meta.url), 'utf8')
  assert.match(src, /if \(byMouse\) firstClick = true\s*\n\s*else caretToDecimal\(\)/,
    '鼠标聚焦没有标出「首次点击」')
  const click = src.slice(src.indexOf('function onClick(e)'))
  const first = click.indexOf('if (firstClick)')
  const map = click.indexOf('posFromX(e.clientX)')
  assert.ok(first !== -1 && first < map,
    'firstClick 没有在 x 定位之前拦下首次点击')
  assert.match(click.slice(first, map), /caretToDecimal\(\)/,
    '首次点击没有落到元/角之间')
})

console.log('')
console.log('== 退格：零位要跳过（用户 2026-11-09）==')
//
// 角分那两位常常是**补出来的零**（框里只有一个小数点，角分是显示层补的 00）。
// 删掉一个补出来的零，**数一点没变**：「200.00」按一下退格变成「200.0」，
// 屏幕上还是「200.00」—— 人按了两下什么也没看见。
// 所以删的时候要**跳过零位**：一直往左找第一位删了真会改数的。

t('「200.00」按退格：跳过补出来的零，一下删掉一位整数', () => {
  const d = amountDelete('200.00', 4, 'Backspace')   // 光标在角位那一头
  assert.equal(d.value, '20.00', '不是「200.0」（屏幕还是 200.00，等于没删）')
  assert.equal(d.pos, 3)
})
t('一下删一位：20.00 → 2.00 → 整格空', () => {
  assert.equal(amountDelete('20.00', 3, 'Backspace').value, '2.00')
  assert.equal(amountDelete('2.00', 2, 'Backspace').value, '', '整数删完了整格空掉')
})
t('百分位是 0 时也跳过：200.50 末尾退格 → 200.0（删的是十分位）', () => {
  const d = amountDelete('200.50', 6, 'Backspace')
  assert.equal(d.value, '200.0', '百分位那个 0 是补出来的，跳过它去删十分位')
})
t('末尾退格也跳过零：整段都是补出来的零 → 一下删掉整数最后一位', () => {
  // 光标在末位（跑完一遍全零的小数段）也得跳过整段，不能停在「200.0」上。
  assert.equal(amountDelete('200.00', 6, 'Backspace').value, '20.00')
})
t('十分位是 0 但百分位不是 0：这一位有意义，删它（200.05 → 200.5）', () => {
  const d = amountDelete('200.05', 4, 'Backspace')
  assert.equal(d.value, '200.5')
  assert.equal(d.armed, true, '删掉十分位还在小数模式里（用户 2026-11-02）')
})
t('删掉十分位还在小数模式里；角分只剩一位才退出', () => {
  const a = amountDelete('0.35', 2, 'Backspace')
  assert.equal(a.value, '0.5')
  assert.equal(a.armed, true, '用户 2026-11-02：删掉十分位后还得再按一次才退出')
  const b = amountDelete('0.5', 2, 'Backspace')
  assert.equal(b.value, '0')
  assert.equal(b.armed, false)
})
t('小数点绝不能单独没：「200.00」退格绝不会变成「20000」', () => {
  for (const pos of [3, 4, 5, 6]) {
    const d = amountDelete('200.00', pos, 'Backspace')
    if (d) assert.notEqual(d.value, '20000', `光标在 ${pos} 处`)
  }
  const d = amountDelete('200.00', 3, 'Delete')
  assert.notEqual(d.value, '20000', '前删键也不能只删小数点')
  assert.equal(d.value, '200', '前删删的是右边那一段：小数点连小数一起抹掉（金额不变）')
})
t('没有小数点时不归它管：按浏览器默认的来', () => {
  assert.equal(amountDelete('200', 3, 'Backspace'), null)
  assert.equal(amountDelete('', 0, 'Backspace'), null)
})
t('前删键在小数点前头：不能只删那个点（200.00 → 20000，金额大一百倍）', () => {
  const d = amountDelete('1234.56', 4, 'Delete')
  assert.equal(d.value, '1234', '连小数点带小数一起抹掉')
  assert.notEqual(d.value, '123456')
})
t('零位跳过只给退格：前删在角位那一头不许去删整数位', () => {
  // 前删删的是**右边**那一位（角位），右边那个 0 删了不改数；
  // 可它左边是整数位 —— 一起跳过就成了 200.00 → 20.00，金额小十倍。
  assert.equal(amountDelete('200.00', 4, 'Delete').value, '200.0')
  assert.equal(amountDelete('200.00', 4, 'Delete').armed, true, '删掉角位还在小数模式里')
  assert.equal(amountDelete('-200.00', 5, 'Delete').value, '-200.0', '负数同理')
})
t('负号不是数字位：删到整数位没了就整格空，不许留「-0.00」', () => {
  // 「-2.00」按退格：跳过补出来的零、删掉最后一位整数 → 整格空。
  // 照 int.slice(0, -1) 会得到「-」，归一成「-0.00」：再删删不动，
  // 第三次吃掉负号，敲一位就成了正的 50.00 —— 方向都反了。
  assert.equal(amountDelete('-2.00', 3, 'Backspace').value, '')
  assert.equal(amountDelete('-2.00', 5, 'Backspace').value, '')
  const d = amountDelete('-20.00', 6, 'Backspace')
  assert.equal(d.value, '-2.00', '整数位还有就不动负号')
  assert.equal(d.pos, 3, '光标落在角位那一头')
})
t('选中小数点本身再删：连小数一起抹，不许只删那个点（1234.56 → 123456）', () => {
  // Shift+← 从角位那头选过来，选中的就是那个点：浏览器默认会把点单独删掉。
  const d = amountDelete('1234.56', 4, 'Backspace', 5)
  assert.equal(d.value, '1234', '金额不变')
  assert.equal(d.pos, 4)
  assert.equal(amountDelete('-1234.56', 5, 'Delete', 6).value, '-1234', '负数同理')
})
t('选区从整数位就开始了（整格选中）：不归它管，按浏览器默认的清空', () => {
  assert.equal(amountDelete('1234.56', 0, 'Backspace', 7), null)
})

console.log('')
console.log('== 进小数模式只有一条路：按「.」（用户 2026-11-09）==')
//
// 下面这几条是**源码文本断言**（读 .vue 源码、正则匹配）：给 .vue 装一个挂载
// harness 要新引 jsdom / @vue/test-utils，这个仓库没有那套底子。
// 所以它们只守「接线还在」，真正跑行为的是 tools/uitest/ui_voucher.mjs
// （浏览器里真按真敲；它不进 CI，见 tools/uitest/README.md）。
// shortcut: 组件接线只有源码文本断言守着，要进 CI 守行为得补挂载 harness — 挪 UI 层再补。

/** 源码切片：两个锚点都得找到、顺序得对 —— 找不到会静默切到不相干的一段 */
function cut(text, from, to) {
  const a = text.indexOf(from)
  const b = text.indexOf(to)
  assert.ok(a !== -1, `没找到起点「${from}」`)
  assert.ok(b > a, `没找到终点「${to}」（或者跑到起点前头去了）`)
  return text.slice(a, b)
}

t('点角分那一段不再进小数模式（点格子只许把模式关掉）', () => {
  const src = fs.readFileSync(
    new URL('../src/components/AmountGrid.vue', import.meta.url), 'utf8')
  const click = cut(src, 'function onClick(e)', '/** 鼠标 x →')
  assert.ok(click.length > 0, '没找到 onClick')
  // 钉的是**赋值本身**，不是某个写法：老代码 `armed = (e.clientX - r.left) / r.width
  // > 9 / 11 && ...` 里压根没有 "armed = true"，拿负向正则去守等于没守。
  const assigns = [...click.matchAll(/\barmed\s*=\s*([^\n;]+)/g)].map((m) => m[1].trim())
  assert.deepEqual(assigns, ['false'],
    '点格子时 armed 只许赋 false —— 点角分那一段就进小数模式，正是 2026-11-09 要改掉的那件事')
  const redo = [...click.matchAll(/\bredoDec\s*=\s*([^\n;]+)/g)].map((m) => m[1].trim())
  assert.deepEqual(redo, ['null'], '点了别的地方，「重打角分」得作废')
})
t('按「.」才进小数模式；框里已经有小数点时进「重打角分」', () => {
  const src = fs.readFileSync(
    new URL('../src/components/AmountGrid.vue', import.meta.url), 'utf8')
  const dot = cut(src, "if (e.key === '.')", '// 小数输入模式')
  assert.match(dot, /armed = true/, '按小数点没有进小数模式')
  assert.match(dot, /redoDec = ''/, '框里已经有小数点时没有进「重打角分」')
  assert.match(dot, /setSelectionRange\(dot \+ 1, dot \+ 1\)/,
    '光标没有落在角位那一头')
})
t('重打角分的接线还在：数字键走 amountRedoDec，三个出口都把模式清掉', () => {
  const src = fs.readFileSync(
    new URL('../src/components/AmountGrid.vue', import.meta.url), 'utf8')
  const branch = cut(src, 'if (armed && /^[0-9]$/', '// 别的键')
  assert.match(branch, /amountRedoDec\(v, redoDec, digit\)/,
    '数字键没有走重打角分 —— 「按『.』改角位」等于没了')
  assert.match(branch, /redoDec \+= digit/, '重打角分没有记住人已经敲了几位')
  assert.match(src, /const digit = normalizeAmountText\(e\.key\)/,
    '全角数字没折成半角：输入法里打出来的 ９ 会绕过重打、被原生插入顶到分位')
  // 粘贴 / 拖放不走 keydown：得靠 onInput 把重打清掉，不然下一键按老位置改数。
  assert.match(src, /if \(e\.inputType\) \{\s*armed = false\s*redoDec = null/,
    '粘贴、拖放没把重打角分清掉')
  // 选区得递进去：选中小数点再删，规则在 amountDelete 里（否则浏览器只删那个点）。
  assert.match(src, /amountDelete\(inp\.value, s, e\.key, inp\.selectionEnd \?\? s\)/,
    '删除没把选区递进去：选中小数点再删会把金额放大一百倍')
  // 切到「别的键」那几行本身：只拿整份源码去匹配的话，负号和 onBlur 那两处
  // 同样能喂饱它 —— 删掉这个出口照样全绿（变异实验里漏过网）。
  const other = cut(src, '// 别的键', '// 光标走到这一头的边界上')
  assert.match(other, /redoDec = null/, '按别的键时没把重打清掉')
  assert.match(src, /function onBlur\(\)[\s\S]*?redoDec = null/, '离开格子时没把重打清掉')
  const sign = cut(src, "if (e.key === '-')", '// 小数点：')
  assert.match(sign, /redoDec = null/, '按负号时没把重打清掉')
})

console.log('')
console.log('== 按「.」重打角分（用户 2026-11-09）==')
//
// 「1234.56」按「.」再敲 9，人要的是 **1234.96**（换掉角位、分位留着）。
// 靠浏览器原生插入做不到：插进去小数位成了三位（1234.596），
// 再按「只到分」从**后头**丢 —— 丢掉的正是分位，角位还是原来那个（1234.59）。

t('头一个数换掉角位、分位留着：1234.56 → 1234.96', () => {
  assert.equal(amountRedoDec('1234.56', '', '9'), '1234.96')
})
t('第二个数换掉分位：1234.96 → 1234.90', () => {
  assert.equal(amountRedoDec('1234.96', '9', '0'), '1234.90')
})
t('敲满两位再敲，新敲的从后往前顶（跟末尾接着敲的老规矩一样）', () => {
  assert.equal(amountRedoDec('1234.01', '90', '1'), '1234.01')
})
t('角位是唯一的数时：1234.5 → 1234.9（分位本来是补出来的 0）', () => {
  assert.equal(amountRedoDec('1234.5', '', '9'), '1234.9')
})
t('框里没有小数点就不归它管', () => {
  assert.equal(amountRedoDec('1234', '', '9'), null)
})
t('整数按「.」后框里还留着那个点：1234. → 1234.9', () => {
  assert.equal(amountRedoDec('1234.', '', '9'), '1234.9')
})
t('分位是补出来的零也要换掉：1234.50 + 9 → 1234.90', () => {
  assert.equal(amountRedoDec('1234.50', '', '9'), '1234.90')
})
t('角位只有一位时敲第二个数，分位就是新敲的那个：1234.9 + 0 → 1234.90', () => {
  assert.equal(amountRedoDec('1234.9', '9', '0'), '1234.90')
})
t('红字格照样重打：-1234.56 + 9 → -1234.96', () => {
  assert.equal(amountRedoDec('-1234.56', '', '9'), '-1234.96')
})

console.log('')
console.log(`通过 ${pass} / 失败 ${fail}`)
process.exit(fail === 0 ? 0 : 1)
