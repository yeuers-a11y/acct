<template>
  <el-dialog
    :model-value="modelValue"
    :title="isCopy ? '复制报表模板' : '新建自定义报表'"
    width="480px"
    :close-on-click-modal="false"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-if="isCopy && source" class="tpl-source-banner">
      <el-icon><DocumentCopy /></el-icon>
      <div>
        <strong>基于「{{ source.name }}」复制</strong>
        <span>将完整复制行、列和全部取数公式，归属当前账套，不影响原报表。</span>
      </div>
    </div>

    <el-form label-position="top" class="tpl-form" @submit.prevent="submit">
      <el-form-item label="报表名称" required>
        <el-input
          v-model="form.name"
          maxlength="128"
          :disabled="submitting"
          :placeholder="isCopy ? '例如：资产负债表（管理口径）' : '例如：费用明细汇总表'"
          @keyup.enter="submit"
        />
      </el-form-item>

      <el-form-item v-if="!isCopy" label="创建底稿">
        <el-select v-model="form.baseCode" class="full-width" :disabled="submitting">
          <el-option value="" label="空白报表（仅含「项目」列，从零设计）" />
          <el-option
            v-for="tpl in baseOptions"
            :key="tpl.code"
            :value="tpl.code"
            :label="`沿用「${tpl.name}」的行、列与公式`"
          />
        </el-select>
        <div class="field-hint">
          {{ form.baseCode ? '以所选报表的结构和公式作为起点，修改只影响新报表。' : '创建空白结构，打开后可直接添加列、行并配置取数公式。' }}
        </div>
      </el-form-item>

      <el-form-item v-if="!isCopy" label="备注说明（选填）">
        <el-input
          v-model="form.remark"
          type="textarea"
          :rows="2"
          maxlength="300"
          :disabled="submitting"
          placeholder="记录这张报表的用途或统计口径"
        />
      </el-form-item>

      <el-form-item class="open-option">
        <el-checkbox v-model="form.openAfter" :disabled="submitting">
          {{ isCopy ? '复制后直接打开新报表' : '创建后直接进入设计模式' }}
        </el-checkbox>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button :disabled="submitting" @click="emit('update:modelValue', false)">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="!form.name.trim()" @click="submit">
        {{ isCopy ? '确认复制' : '确认创建' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { DocumentCopy } from '@element-plus/icons-vue'
import * as api from '@/api/report'
import { useSessionStore } from '@/stores/session'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  mode: { type: String, default: 'create' }, // 'create' | 'copy'
  source: { type: Object, default: null },
  templates: { type: Array, default: () => [] },
})

const emit = defineEmits(['update:modelValue', 'created'])
const store = useSessionStore()
const submitting = ref(false)
let alive = true

onBeforeUnmount(() => {
  alive = false
})

const isCopy = computed(() => props.mode === 'copy')

const baseOptions = computed(() => {
  const seen = new Set()
  const list = []
  for (const item of props.templates || []) {
    if (!item?.code || seen.has(item.code)) continue
    seen.add(item.code)
    list.push(item)
  }
  return list
})

const form = reactive({
  name: '',
  baseCode: 'BALANCE_SHEET',
  remark: '',
  openAfter: true,
})

function resetForm() {
  if (isCopy.value && props.source) {
    form.name = `${props.source.name} 副本`
    form.baseCode = ''
    form.remark = ''
    form.openAfter = true
    return
  }
  form.name = ''
  form.baseCode = baseOptions.value.some((t) => t.code === 'BALANCE_SHEET')
    ? 'BALANCE_SHEET'
    : (baseOptions.value[0]?.code || '')
  form.remark = ''
  form.openAfter = true
}

watch(() => [props.modelValue, props.mode, props.source], ([open]) => {
  if (open) resetForm()
})

async function submit() {
  if (!alive || submitting.value || !store.canWrite) return
  const name = form.name.trim()
  if (!name) {
    ElMessage.warning('请输入报表名称')
    return
  }
  const bookId = store.bookId
  if (!bookId) {
    ElMessage.warning('请先选择账套')
    return
  }
  submitting.value = true
  try {
    let created
    if (isCopy.value) {
      if (!props.source?.id) return
      created = await api.copyTemplate(props.source.id, name, bookId)
    } else {
      created = await api.createTemplate(
        {
          name,
          remark: form.remark.trim(),
          base_code: form.baseCode ? form.baseCode : null,
        },
        bookId,
      )
    }
    if (!alive) return
    if (store.bookId !== bookId) {
      ElMessage.success(isCopy.value ? '已为原账套复制报表' : '已为原账套创建报表')
      emit('update:modelValue', false)
      return
    }
    ElMessage.success(isCopy.value ? '报表副本已创建' : '报表模板已创建')
    emit('update:modelValue', false)
    emit('created', {
      template: created,
      openAfter: form.openAfter,
      enterDesign: !isCopy.value && form.openAfter,
    })
  } catch {
    // 失败原因由统一请求拦截器展示
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.tpl-source-banner {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 16px;
  padding: 10px 12px;
  border-radius: 7px;
  background: #f3f7ff;
  border: 1px solid #d7e6ff;
  color: #244168;
}
.tpl-source-banner .el-icon {
  margin-top: 2px;
  font-size: 16px;
  color: #2563eb;
}
.tpl-source-banner strong {
  display: block;
  font-size: 13px;
}
.tpl-source-banner span {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  color: #5b708f;
}
.tpl-form :deep(.el-form-item) {
  margin-bottom: 16px;
}
.full-width {
  width: 100%;
}
.field-hint {
  margin-top: 5px;
  font-size: 12px;
  line-height: 1.5;
  color: #7c8797;
}
.open-option {
  margin-bottom: 0 !important;
}
</style>
