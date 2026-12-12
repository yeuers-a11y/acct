<template>
  <!--
    带「点一下插入占位符」的输入框。

    设计器里有好几处格式串（凭证字号分页格式、账簿页脚三段、页码格式、
    凭证文本元素的文字），以前都是一个裸输入框 + 一段常驻灰字讲 {xxx} 是什么。
    用户要先读完说明、再记住拼写、再手敲花括号 —— 拼错一个字母纸上就是空的。

    现在：输入框获得焦点时下面出一排中文标签，点哪个就在光标处插入对应的
    {key}。标签悬停显示原始占位符，懂语法的人照样可以手敲。
    失焦后标签收起，不常驻占地方。
  -->
  <div class="tk" :class="{ open: showChips }" @focusin="focused = true" @focusout="onFocusOut">
    <el-input ref="inp" :model-value="modelValue" :type="type" :rows="rows" :autosize="autosize"
              size="small" :disabled="disabled" :placeholder="placeholder"
              @update:model-value="onInput" @change="(v) => emit('change', v)" />
    <div v-if="showChips" class="tk-chips" role="toolbar" aria-label="插入占位符">
      <!-- mousedown.prevent：点标签时输入框不失焦，光标位置还在，插入才落在对的地方 -->
      <button v-for="t in tokens" :key="t.key" type="button" class="tk-chip"
              :title="`插入 {${t.key}}`" @mousedown.prevent @click="insert(t.key)">
        {{ t.label }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'
import { insertToken } from '@/utils/printInspector'

const props = defineProps({
  modelValue: { type: String, default: '' },
  /** [{ key, label }]：key 是占位符名（不带花括号），label 是给人看的中文。 */
  tokens: { type: Array, default: () => [] },
  type: { type: String, default: 'text' },
  rows: { type: Number, default: 2 },
  autosize: { type: [Boolean, Object], default: false },
  disabled: { type: Boolean, default: false },
  placeholder: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'input', 'change'])

const inp = ref(null)
const focused = ref(false)
const showChips = computed(() => focused.value && !props.disabled && props.tokens.length > 0)

function onInput(v) {
  emit('update:modelValue', v)
  emit('input', v)
}

/** 焦点移到本组件内部（比如标签按钮）不算失焦。 */
function onFocusOut(e) {
  if (!e.currentTarget.contains(e.relatedTarget)) focused.value = false
}

/** el-input 暴露 input / textarea 两个原生节点，取当前在用的那一个。 */
function nativeEl() {
  const c = inp.value
  return c?.textarea || c?.input || null
}

/**
 * 在光标处插入 {key}，有选区就替换选区。
 * 插完把光标放到插入内容之后，连续点几个标签就是按顺序拼起来。
 */
function insert(key) {
  if (props.disabled) return
  const el = nativeEl()
  const { value, caret } = insertToken(props.modelValue, el?.selectionStart, el?.selectionEnd, key)
  onInput(value)
  emit('change', value)
  nextTick(() => {
    const n = nativeEl()
    if (!n) return
    n.focus()
    n.setSelectionRange?.(caret, caret)
  })
}

defineExpose({ insert })
</script>

<style scoped>
.tk { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.tk-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.tk-chip {
  height: 22px;
  padding: 0 7px;
  border: 1px dashed var(--cwq-border, #dcdfe6);
  border-radius: 11px;
  background: #fff;
  font-size: 11.5px;
  line-height: 20px;
  color: var(--cwq-text, #303133);
  cursor: pointer;
  transition: border-color .15s, color .15s, background .15s;
}
.tk-chip::before { content: '+'; margin-right: 2px; color: var(--cwq-muted, #909399); }
.tk-chip:hover { border-color: var(--cwq-primary, #409eff); border-style: solid; color: var(--cwq-primary, #409eff); background: #f5f8ff; }
</style>
