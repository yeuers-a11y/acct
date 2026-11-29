<template>
  <el-dialog
    :model-value="modelValue"
    :title="title"
    width="440px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-if="!months.length" class="sc-export-empty">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        :title="emptyMessage"
      />
    </div>
    <el-form v-else label-width="84px" class="sc-export-form">
      <el-form-item label="起始期间">
        <el-select v-model="fromMonth" filterable style="width: 100%" placeholder="选择起始期间">
          <el-option v-for="m in months" :key="m" :label="cnPeriod(m)" :value="m" />
        </el-select>
      </el-form-item>
      <el-form-item label="截止期间">
        <el-select v-model="toMonth" filterable style="width: 100%" placeholder="选择截止期间">
          <el-option v-for="m in months" :key="m" :label="cnPeriod(m)" :value="m" />
        </el-select>
      </el-form-item>
      <div class="sc-export-note">
        {{ rangeSummary }}
      </div>
      <div v-if="invalidRange" class="sc-export-error">
        起始期间不能晚于截止期间。
      </div>
    </el-form>

    <template #footer>
      <el-button @click="emit('update:modelValue', false)">取消</el-button>
      <el-button
        type="primary"
        :loading="loading"
        :disabled="!canConfirm"
        @click="submit"
      >
        <el-icon><Download /></el-icon>
        导出 Excel
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Download } from '@element-plus/icons-vue'
import { cnPeriod } from '@/utils/format'
import { monthsInRange } from '../model'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  kind: { type: String, default: 'ledger' }, // 'ledger' | 'flow'
  months: { type: Array, default: () => [] },
  defaultFrom: { type: String, default: '' },
  defaultTo: { type: String, default: '' },
  loading: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'confirm'])

const fromMonth = ref('')
const toMonth = ref('')

watch(
  () => [props.modelValue, props.defaultFrom, props.defaultTo, props.months],
  ([open]) => {
    if (!open) return
    const list = props.months || []
    const last = list.length ? list[list.length - 1] : ''
    fromMonth.value = list.includes(props.defaultFrom) ? props.defaultFrom : last
    toMonth.value = list.includes(props.defaultTo) ? props.defaultTo : last
  },
  { immediate: true },
)

const title = computed(() => (props.kind === 'flow' ? '导出银行流水明细' : '导出账面明细账'))

const emptyMessage = computed(() =>
  props.kind === 'flow'
    ? '还没有银行流水可导出，请先导入对账单。'
    : '还没有账面期间可导出，请确认成员账套已建期且现金科目已有分录或期初。',
)

const invalidRange = computed(() => Boolean(fromMonth.value && toMonth.value && fromMonth.value > toMonth.value))

const pickedMonths = computed(() => monthsInRange(props.months, fromMonth.value, toMonth.value))

const canConfirm = computed(() => Boolean(props.months.length && pickedMonths.value.length && !invalidRange.value))

const rangeSummary = computed(() => {
  if (!fromMonth.value || !toMonth.value) return '请选择导出的起止期间。'
  if (invalidRange.value) return ''
  const rangeText = fromMonth.value === toMonth.value
    ? cnPeriod(fromMonth.value)
    : `${cnPeriod(fromMonth.value)} 至 ${cnPeriod(toMonth.value)}`
  if (props.kind === 'flow') {
    return `导出 ${rangeText} 整卡银行流水（按银行时间排列，多份来源已合并去重）。`
  }
  return `导出 ${rangeText} 各成员账套现金科目逐笔明细（含凭证号、日期、摘要、借贷与整卡滚动余额）。`
})

function submit() {
  if (!canConfirm.value) return
  emit('confirm', pickedMonths.value)
}
</script>

<style scoped>
.sc-export-form {
  margin-top: 4px;
}

.sc-export-note {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--cwq-surface-subtle, #f7f8fa);
  border: 1px solid var(--cwq-hairline, #e8ebf0);
  color: var(--cwq-chrome-text, #5b6472);
  font-size: 12.5px;
  line-height: 1.55;
}

.sc-export-error {
  margin-top: 8px;
  color: var(--cwq-danger, #dc2626);
  font-size: 12.5px;
}
</style>
