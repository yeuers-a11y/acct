<template>
  <div class="cwq-calc-host no-print">
    <!-- 停靠在主界面右上外侧的开关按钮（展开后隐藏，避免与浮窗叠放） -->
    <button
      v-if="!open"
      type="button"
      class="cwq-calc-launcher"
      title="打开计算器"
      aria-label="打开计算器"
      @click="toggleOpen"
    >
      <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <rect x="3" y="1.8" width="10" height="12.4" rx="2" stroke="currentColor" stroke-width="1.4" />
        <rect x="5" y="3.8" width="6" height="2.2" rx="0.6" fill="currentColor" opacity="0.25" />
        <circle cx="5.6" cy="8.5" r="0.8" fill="currentColor" />
        <circle cx="8" cy="8.5" r="0.8" fill="currentColor" />
        <circle cx="10.4" cy="8.5" r="0.8" fill="currentColor" />
        <circle cx="5.6" cy="11.2" r="0.8" fill="currentColor" />
        <circle cx="8" cy="11.2" r="0.8" fill="currentColor" />
        <circle cx="10.4" cy="11.2" r="0.8" fill="currentColor" />
      </svg>
      <span>计算器</span>
    </button>

    <!-- 可自由拖动位置的计算器浮窗 -->
    <section
      v-if="open"
      ref="panelEl"
      class="cwq-calc-panel"
      :class="{ 'is-dragging': dragging }"
      :style="{ left: `${pos.x}px`, top: `${pos.y}px` }"
      tabindex="0"
      aria-label="计算器（可拖动标题栏调整位置，聚焦后支持键盘输入）"
      @keydown="onCalcKeydown"
    >
      <header
        class="cwq-calc-head"
        title="按住拖动位置，双击归位"
        @pointerdown="onDragStart"
        @dblclick="resetPosition"
      >
        <div class="cwq-calc-drag-title">
          <svg class="cwq-grip-icon" viewBox="0 0 10 14" fill="currentColor" aria-hidden="true">
            <circle cx="2.5" cy="2.5" r="1.1" />
            <circle cx="7.5" cy="2.5" r="1.1" />
            <circle cx="2.5" cy="7" r="1.1" />
            <circle cx="7.5" cy="7" r="1.1" />
            <circle cx="2.5" cy="11.5" r="1.1" />
            <circle cx="7.5" cy="11.5" r="1.1" />
          </svg>
          <span class="cwq-calc-title">计算器</span>
        </div>
        <div class="cwq-calc-actions" @pointerdown.stop>
          <button
            v-if="calc.history.length"
            type="button"
            class="cwq-mini-link"
            @click="showHistory = !showHistory"
          >
            {{ showHistory ? '收起' : `记录(${calc.history.length})` }}
          </button>
          <button
            v-if="hasCustomPos"
            type="button"
            class="cwq-icon-act"
            title="回到默认位置"
            aria-label="回到默认位置"
            @click="resetPosition"
          >
            ↺
          </button>
          <button
            type="button"
            class="cwq-icon-act"
            title="收起计算器"
            aria-label="收起计算器"
            @click="setOpen(false)"
          >
            ×
          </button>
        </div>
      </header>

      <div class="cwq-calc-body">
        <div class="cwq-calc-screen">
          <div class="cwq-calc-expr-row">
            <span v-if="copiedHint === 'num'" class="cwq-copy-badge">已复制</span>
            <div class="cwq-calc-expr num" :title="calc.expression">{{ calc.expression || '\u00A0' }}</div>
          </div>
          <div
            class="cwq-calc-val num"
            :class="{
              'is-error': !!calc.error,
              'is-placeholder': awaitingOperand,
              'is-long': !awaitingOperand && formattedCalcDisplay.length > 13,
            }"
            :title="calc.error || (awaitingOperand ? '等待输入下一个数字' : formattedCalcDisplay)"
          >
            {{ calc.error || (awaitingOperand ? '等待输入…' : formattedCalcDisplay) }}
          </div>
        </div>

        <button
          v-if="chineseAmount"
          type="button"
          class="cwq-rmb-strip"
          :title="`点击复制大写金额：${chineseAmount}`"
          @click="copyChineseAmount"
        >
          <span class="cwq-rmb-label">{{ copiedHint === 'rmb' ? '已复制' : '大写' }}</span>
          <span class="cwq-rmb-text">{{ chineseAmount }}</span>
        </button>
        <div v-else-if="awaitingOperand" class="cwq-rmb-strip is-placeholder" aria-hidden="true">
          <span class="cwq-rmb-label">提示</span>
          <span class="cwq-rmb-text">请输入下一个数字</span>
        </div>

        <div v-if="showHistory && calc.history.length" class="cwq-calc-history">
          <div class="cwq-history-head">
            <span>最近计算（点击回填）</span>
            <button type="button" class="cwq-mini-link" @click="clearCalcHistory">清空</button>
          </div>
          <ul class="cwq-history-list">
            <li
              v-for="(item, idx) in calc.history"
              :key="idx"
              role="button"
              tabindex="0"
              @click="useHistoryItem(item.result)"
              @keydown.enter.stop.prevent="useHistoryItem(item.result)"
            >
              <span class="cwq-h-expr num">{{ item.expr }}</span>
              <span class="cwq-h-res num">= {{ formatCalcDisplay(item.result) }}</span>
            </li>
          </ul>
        </div>

        <div class="cwq-calc-grid">
          <button type="button" class="cwq-key is-fn" @click="pressCalc('C')">C</button>
          <button type="button" class="cwq-key is-fn" title="退格" @click="pressCalc('BACKSPACE')">⌫</button>
          <button type="button" class="cwq-key is-fn" @click="pressCalc('PERCENT')">%</button>
          <button type="button" class="cwq-key is-op" :class="{ active: calc.pendingOp === '/' && calc.overwrite }" @click="pressCalc('/')">÷</button>

          <button type="button" class="cwq-key" @click="pressCalc('7')">7</button>
          <button type="button" class="cwq-key" @click="pressCalc('8')">8</button>
          <button type="button" class="cwq-key" @click="pressCalc('9')">9</button>
          <button type="button" class="cwq-key is-op" :class="{ active: calc.pendingOp === '*' && calc.overwrite }" @click="pressCalc('*')">×</button>

          <button type="button" class="cwq-key" @click="pressCalc('4')">4</button>
          <button type="button" class="cwq-key" @click="pressCalc('5')">5</button>
          <button type="button" class="cwq-key" @click="pressCalc('6')">6</button>
          <button type="button" class="cwq-key is-op" :class="{ active: calc.pendingOp === '-' && calc.overwrite }" @click="pressCalc('-')">−</button>

          <button type="button" class="cwq-key" @click="pressCalc('1')">1</button>
          <button type="button" class="cwq-key" @click="pressCalc('2')">2</button>
          <button type="button" class="cwq-key" @click="pressCalc('3')">3</button>
          <button type="button" class="cwq-key is-op" :class="{ active: calc.pendingOp === '+' && calc.overwrite }" @click="pressCalc('+')">+</button>

          <button type="button" class="cwq-key" @click="pressCalc('NEGATE')">±</button>
          <button type="button" class="cwq-key" @click="pressCalc('0')">0</button>
          <button type="button" class="cwq-key" @click="pressCalc('.')">.</button>
          <button type="button" class="cwq-key is-eq" @click="pressCalc('=')">=</button>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import {
  applyCalcInput,
  applyHistoryValue,
  clampCalcPosition,
  createCalcState,
  defaultCalcPosition,
  formatCalcDisplay,
  toChineseAmount,
} from '@/utils/wingsCalc'

const STORAGE_OPEN = 'cwq_calc_open_v1'
const STORAGE_POS = 'cwq_calc_pos_v2'
const LEGACY_STORAGE_POS = 'cwq_calc_pos_v1'
const DEFAULT_W = 264
const DEFAULT_H = 380

function readJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : fallback
  } catch {
    return fallback
  }
}

function writeStorage(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // 隐私模式或存储配额满时静默忽略
  }
}

function removeStorage(key) {
  try {
    localStorage.removeItem(key)
  } catch {
    // ignore
  }
}

function viewportSize() {
  return {
    w: typeof window !== 'undefined' ? window.innerWidth : 1920,
    h: typeof window !== 'undefined' ? window.innerHeight : 1080,
  }
}

function initialOpen() {
  const saved = readJson(STORAGE_OPEN, null)
  if (typeof saved === 'boolean') return saved
  return viewportSize().w >= 1840
}

function loadInitialPos() {
  removeStorage(LEGACY_STORAGE_POS)
  const saved = readJson(STORAGE_POS, null)
  const { w, h } = viewportSize()
  if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
    return {
      pos: clampCalcPosition(saved.x, saved.y, DEFAULT_W, DEFAULT_H, w, h),
      custom: true,
    }
  }
  return {
    pos: defaultCalcPosition(DEFAULT_W, DEFAULT_H, w, h),
    custom: false,
  }
}

const open = ref(initialOpen())
const panelEl = ref(null)

const initPos = loadInitialPos()
const pos = ref(initPos.pos)
const hasCustomPos = ref(initPos.custom)
const dragging = ref(false)

let dragOrigin = null

function panelSize() {
  return {
    w: panelEl.value?.offsetWidth || DEFAULT_W,
    h: panelEl.value?.offsetHeight || DEFAULT_H,
  }
}

function syncPositionBounds() {
  if (!open.value) return
  const { w: vw, h: vh } = viewportSize()
  const { w: bw, h: bh } = panelSize()
  if (hasCustomPos.value) {
    pos.value = clampCalcPosition(pos.value.x, pos.value.y, bw, bh, vw, vh)
  } else {
    pos.value = defaultCalcPosition(bw, bh, vw, vh)
  }
}

function setOpen(next) {
  open.value = next
  writeStorage(STORAGE_OPEN, next)
  if (next) {
    void nextTick(() => syncPositionBounds())
  }
}

function toggleOpen() {
  setOpen(!open.value)
}

function resetPosition() {
  hasCustomPos.value = false
  removeStorage(STORAGE_POS)
  const { w: vw, h: vh } = viewportSize()
  const { w: bw, h: bh } = panelSize()
  pos.value = defaultCalcPosition(bw, bh, vw, vh)
}

function onDragStart(e) {
  if (e.button !== 0) return
  if (e.target.closest?.('button')) return
  e.preventDefault()
  dragging.value = true
  dragOrigin = {
    startX: e.clientX,
    startY: e.clientY,
    baseX: pos.value.x,
    baseY: pos.value.y,
  }
  window.addEventListener('pointermove', onDragMove)
  window.addEventListener('pointerup', onDragEnd)
  window.addEventListener('pointercancel', onDragEnd)
}

function onDragMove(e) {
  if (!dragging.value || !dragOrigin) return
  const { w: vw, h: vh } = viewportSize()
  const { w: bw, h: bh } = panelSize()
  const nextX = dragOrigin.baseX + (e.clientX - dragOrigin.startX)
  const nextY = dragOrigin.baseY + (e.clientY - dragOrigin.startY)
  pos.value = clampCalcPosition(nextX, nextY, bw, bh, vw, vh)
}

function onDragEnd() {
  if (!dragging.value) return
  dragging.value = false
  dragOrigin = null
  hasCustomPos.value = true
  writeStorage(STORAGE_POS, pos.value)
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', onDragEnd)
  window.removeEventListener('pointercancel', onDragEnd)
}

/* ── 计算器状态机与键盘交互 ───────────────────────────────────────── */
const calc = ref(createCalcState())
const showHistory = ref(false)

const awaitingOperand = computed(() => Boolean(calc.value.pendingOp && calc.value.display === '' && !calc.value.error))
const formattedCalcDisplay = computed(() => formatCalcDisplay(calc.value.display))
const chineseAmount = computed(() => {
  if (calc.value.error || awaitingOperand.value) return ''
  return toChineseAmount(calc.value.display)
})

function pressCalc(token) {
  const next = applyCalcInput(calc.value, token)
  calc.value = next
  // 算出结果就复制（lastResult 只在「这一步算出了东西」的那一帧有值）。
  // 复制的是**原始数值**（不带千分位），粘进金额框才是对的。
  if (next.lastResult) {
    void copyText(next.lastResult, 'num')
  }
}

function useHistoryItem(val) {
  calc.value = applyHistoryValue(calc.value, val)
}

function clearCalcHistory() {
  calc.value = { ...calc.value, history: [] }
  showHistory.value = false
}

function onCalcKeydown(e) {
  if (e.metaKey || e.ctrlKey || e.altKey || e.isComposing || e.keyCode === 229) return
  // 焦点停在头部按钮、大写复制条或历史列表内时，回车应激活当前控件而非被劫持成 "="。
  if (e.key === 'Enter' && e.target?.closest?.('.cwq-calc-actions, .cwq-rmb-strip, .cwq-calc-history')) return
  const k = e.key
  let token = ''
  if (/^[0-9]$/.test(k)) token = k
  else if (k === '.' || k === '+' || k === '-' || k === '*' || k === '/') token = k
  else if (k === 'Enter' || k === '=') token = '='
  else if (k === 'Backspace') token = 'BACKSPACE'
  else if (k === 'Escape' || k === 'Delete') token = 'C'
  else if (k === '%') token = 'PERCENT'
  if (!token) return
  e.preventDefault()
  pressCalc(token)
}

/* ── 剪贴板复制反馈 ───────────────────────────────────────────────── */
const copiedHint = ref('')
let copyTimer = null
let alive = true

async function copyText(text, kind) {
  if (!text) return
  let ok = false
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      ok = true
    }
  } catch {
    ok = false
  }
  if (!alive) return
  if (!ok) {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      ok = document.execCommand('copy')
      document.body.removeChild(ta)
    } catch {
      ok = false
    }
  }
  if (!alive) return
  if (ok) {
    copiedHint.value = kind
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      if (alive) copiedHint.value = ''
    }, 1400)
  }
}

function copyChineseAmount() {
  void copyText(chineseAmount.value, 'rmb')
}

onMounted(() => {
  if (open.value) {
    void nextTick(() => {
      if (alive) syncPositionBounds()
    })
  }
  window.addEventListener('resize', syncPositionBounds)
})

onUnmounted(() => {
  alive = false
  clearTimeout(copyTimer)
  window.removeEventListener('resize', syncPositionBounds)
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', onDragEnd)
  window.removeEventListener('pointercancel', onDragEnd)
})
</script>

<style scoped>
.cwq-calc-host {
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 35;
}

.cwq-calc-launcher {
  position: fixed;
  left: calc(50% + 640px + 12px);
  right: auto;
  top: 68px;
  transform: none;
  pointer-events: auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  width: 58px;
  padding: 8px 6px;
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.94);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 11px;
  font-weight: 500;
  box-shadow: var(--cwq-shadow-sm, 0 1px 2px rgba(20, 28, 40, .04), 0 6px 16px -4px rgba(20, 28, 40, .05));
  cursor: pointer;
  transition: border-color .14s ease, color .14s ease, background-color .14s ease, box-shadow .14s ease;
}
.cwq-calc-launcher svg {
  width: 18px;
  height: 18px;
}
.cwq-calc-launcher:hover,
.cwq-calc-launcher.active {
  border-color: var(--cwq-primary, #2563eb);
  color: var(--cwq-primary, #2563eb);
  background: #fff;
}

@media (max-width: 1439px) {
  .cwq-calc-launcher {
    left: auto;
    top: auto;
    bottom: 16px;
    right: 16px;
    transform: none;
    flex-direction: row;
    width: auto;
    padding: 7px 11px;
    border-radius: 999px;
  }
}

.cwq-calc-panel {
  position: fixed;
  width: 264px;
  pointer-events: auto;
  z-index: 40;
  background: rgba(255, 255, 255, 0.98);
  backdrop-filter: blur(10px);
  border: 1px solid var(--cwq-border, #e4e7ed);
  border-radius: 12px;
  box-shadow: var(--cwq-shadow-lg, 0 12px 32px -6px rgba(20, 28, 40, .14), 0 4px 10px -2px rgba(20, 28, 40, .06));
  overflow: hidden;
  user-select: none;
}
.cwq-calc-panel:focus-visible {
  outline: 2px solid rgba(37, 99, 235, 0.35);
  outline-offset: 1px;
}
.cwq-calc-panel.is-dragging {
  box-shadow: 0 18px 40px -8px rgba(15, 23, 42, 0.22);
  border-color: rgba(37, 99, 235, 0.45);
}

.cwq-calc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 9px 11px;
  border-bottom: 1px solid var(--cwq-hairline, #e8ebf0);
  background: #f8fafd;
  cursor: grab;
  touch-action: none;
}
.cwq-calc-panel.is-dragging .cwq-calc-head {
  cursor: grabbing;
}
.cwq-calc-drag-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.cwq-grip-icon {
  width: 9px;
  height: 13px;
  color: var(--cwq-faint, #9aa5b4);
  flex: none;
}
.cwq-calc-title {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--cwq-chrome-strong, #1f2733);
}
.cwq-calc-actions {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
}

.cwq-mini-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--cwq-primary, #2563eb);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
}
.cwq-mini-link:hover:not(:disabled) { text-decoration: underline; }
.cwq-mini-link:disabled { color: var(--cwq-faint, #9aa5b4); cursor: not-allowed; }

.cwq-icon-act {
  display: inline-grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--cwq-muted, #909399);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  transition: background-color .12s, color .12s;
}
.cwq-icon-act:hover {
  background: #e9eef6;
  color: var(--cwq-chrome-strong, #1f2733);
}

.cwq-calc-body {
  padding: 11px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cwq-calc-screen {
  padding: 8px 10px;
  border-radius: 8px;
  background: #f5f7fb;
  border: 1px solid var(--cwq-hairline, #e8ebf0);
  text-align: right;
}
.cwq-calc-expr-row {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  min-height: 15px;
}
.cwq-copy-badge {
  flex: none;
  padding: 0 5px;
  border-radius: 3px;
  background: rgba(37, 99, 235, 0.12);
  color: var(--cwq-primary, #2563eb);
  font-size: 10.5px;
  line-height: 15px;
}
.cwq-calc-expr {
  flex: 1;
  min-width: 0;
  font-size: 11px;
  color: var(--cwq-muted, #909399);
  min-height: 15px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cwq-calc-val {
  margin-top: 2px;
  min-height: 27px;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.2;
  color: var(--cwq-chrome-strong, #1f2733);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cwq-calc-val.is-long { font-size: 17px; }
.cwq-calc-val.is-placeholder {
  font-size: 14px;
  font-weight: 500;
  line-height: 27px;
  color: var(--cwq-faint, #9aa5b4);
}
.cwq-calc-val.is-error { font-size: 14px; color: var(--cwq-danger, #dc2626); }

.cwq-rmb-strip {
  display: flex;
  align-items: baseline;
  gap: 6px;
  width: 100%;
  padding: 5px 8px;
  border: 1px dashed #d6e2fb;
  border-radius: 7px;
  background: #f7faff;
  text-align: left;
  cursor: pointer;
  transition: background-color .14s;
}
.cwq-rmb-strip:hover:not(.is-placeholder) { background: #edf3ff; }
.cwq-rmb-strip.is-placeholder {
  border-color: var(--cwq-hairline, #e8ebf0);
  background: #fafbfe;
  cursor: default;
}
.cwq-rmb-strip.is-placeholder .cwq-rmb-label {
  color: var(--cwq-muted, #909399);
}
.cwq-rmb-strip.is-placeholder .cwq-rmb-text {
  color: var(--cwq-faint, #9aa5b4);
}
.cwq-rmb-label {
  flex: none;
  font-size: 10.5px;
  font-weight: 600;
  color: var(--cwq-primary, #2563eb);
}
.cwq-rmb-text {
  font-size: 11px;
  line-height: 1.4;
  color: var(--cwq-chrome-text, #5b6472);
  word-break: break-all;
}

.cwq-calc-history {
  padding: 6px 8px;
  border-radius: 7px;
  background: #fafbfe;
  border: 1px solid var(--cwq-hairline, #e8ebf0);
}
.cwq-history-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10.5px;
  color: var(--cwq-muted, #909399);
  margin-bottom: 4px;
}
.cwq-history-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.cwq-history-list li {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 3px 5px;
  border-radius: 5px;
  font-size: 11px;
  cursor: pointer;
}
.cwq-history-list li:hover { background: #eef3fc; }
.cwq-h-expr {
  color: var(--cwq-muted, #909399);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cwq-h-res {
  flex: none;
  font-weight: 600;
  color: var(--cwq-chrome-strong, #1f2733);
}

.cwq-calc-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 5px;
}
.cwq-key {
  height: 33px;
  border: 1px solid var(--cwq-hairline, #e8ebf0);
  border-radius: 7px;
  background: #fff;
  color: var(--cwq-chrome-strong, #1f2733);
  font-size: 13.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition: background-color .1s, transform .08s, border-color .12s;
}
.cwq-key:hover { background: #f2f5fa; border-color: var(--cwq-border-strong, #cbd6e2); }
.cwq-key:active { transform: scale(0.95); }
.cwq-key.is-fn { background: #f5f7fb; color: var(--cwq-chrome-text, #5b6472); font-size: 12.5px; }
.cwq-key.is-op { background: #eff4ff; border-color: #dbe6fe; color: var(--cwq-primary, #2563eb); }
.cwq-key.is-op.active { background: #2563eb; color: #fff; }
.cwq-key.is-eq { background: var(--cwq-primary, #2563eb); border-color: var(--cwq-primary, #2563eb); color: #fff; }
.cwq-key.is-eq:hover { background: #1d4ed8; }

@media (prefers-reduced-motion: reduce) {
  .cwq-calc-launcher,
  .cwq-icon-act,
  .cwq-rmb-strip,
  .cwq-key {
    transition: none;
  }
}
</style>
