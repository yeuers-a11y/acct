<template>
  <!-- 年度结转的**二次确认**：同一编码在新年度改了名字。

       年度结转按**科目编码**把本年期末余额搬到下一年（编码是跨年唯一稳定的
       对应关系，id 跨年根本不是一回事）。但新年度的科目表可以是用户自己导入的
       另一张 —— 同一个编码在新年度可能是完全不同的科目。

       于是这里摆的是一份**并排对照**：左边是本年那个，右边是下一年那个，
       底下是搬过去的金额。系统判不了语义（同名不同义、同义不同名都判不了），
       只能把差异摆给人看，由人拍板。 -->
  <el-dialog
    v-model="open"
    class="scd"
    width="720px"
    align-center
    :close-on-click-modal="false"
    @close="onCancel"
  >
    <div class="scd__head">
      <span class="scd__icon"><el-icon><Warning /></el-icon></span>
      <div class="scd__text">
        <div class="scd__title">科目名称变了</div>
        <p class="scd__lead">
          {{ fromYear }} → {{ toYear }} 年有 <b>{{ changes.length }}</b> 个科目的名称变了，
          而它们的期末余额非零。结转按<b>科目编码</b>对应科目，于是这些余额会搬到
          {{ toYear }} 年那个<b>同名不同义</b>的新科目上 —— 全程不会报错（借贷仍然平衡），
          但账已经错了。
        </p>
      </div>
    </div>

    <table class="scd__tbl">
      <thead>
        <tr>
          <th class="scd__code">编码</th>
          <th>{{ fromYear }} 年科目</th>
          <th>{{ toYear }} 年科目</th>
          <th class="scd__amt">搬过去的余额</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="c in changes" :key="c.code" class="scd__row">
          <td class="scd__code">{{ c.code }}</td>
          <td class="scd__old">{{ c.old_name }}</td>
          <td class="scd__new">{{ c.new_name }}</td>
          <td class="scd__amt">{{ c.direction }} {{ money(c.amount) }}</td>
        </tr>
      </tbody>
    </table>

    <p class="scd__note">
      确认＝这些余额确实应该搬到新科目上。若不该搬，请先改 {{ toYear }} 年的科目表
      （让编码与名称对上），或把这笔余额清零，再重新结转。
    </p>

    <template #footer>
      <el-button @click="close">取消</el-button>
      <el-button type="warning" @click="$emit('confirm')">确认结转</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed } from 'vue'
import { Warning } from '@element-plus/icons-vue'
import { reportNumber } from '@/utils/format'

const props = defineProps({
  modelValue: Boolean,
  /** 后端给的差异清单，每条 {code, old_name, new_name, amount, direction} */
  changes: { type: Array, default: () => [] },
  fromYear: { type: [Number, String], default: '' },
  toYear: { type: [Number, String], default: '' }
})

const emit = defineEmits(['update:modelValue', 'confirm', 'cancel'])

const open = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v)
})

/**
 * 金额按**字符串**排版（加千分位、两位小数），不转 Number。
 *
 * 后端给的是十进制文本（「50000.00」），而 ``reportNumber`` 全程按字符串处理，
 * 一个浮点都不经过 —— 大额（``999999999999999999.99``）在双精度里已经不是原来
 * 那个数了，而这里显示的正是**要搬走的那笔钱**，显示错了后果很直接。
 */
function money(v) {
  return reportNumber(v)
}

function close() {
  open.value = false
}

function onCancel() {
  emit('cancel')
}
</script>

<style scoped>
.scd__head { display: flex; align-items: flex-start; gap: 11px; }
.scd__icon {
  width: 26px; height: 26px; border-radius: 6px; flex: none;
  display: grid; place-items: center; font-size: var(--cwq-font-md);
  background: var(--cwq-warn-soft); color: var(--cwq-p-amber-600);
}
.scd__text { min-width: 0; padding-top: 1px; }
.scd__title { font-size: var(--cwq-font-md); font-weight: 650; letter-spacing: -0.01em; color: var(--cwq-text); }
.scd__lead {
  margin: 5px 0 0; font-size: var(--cwq-font-sm); line-height: 1.75; color: var(--cwq-muted);
}
.scd__lead b { color: var(--cwq-text); font-weight: 650; }

.scd__tbl {
  width: 100%; margin-top: 14px; border-collapse: collapse; font-size: var(--cwq-font-sm);
}
.scd__tbl th {
  text-align: left; font-weight: 600; color: var(--cwq-muted);
  padding: 7px 9px; border-bottom: 1px solid var(--cwq-border); white-space: nowrap;
}
.scd__tbl td {
  padding: 8px 9px; border-bottom: 1px solid var(--cwq-border);
  color: var(--cwq-text); vertical-align: middle;
}
.scd__row:last-child td { border-bottom: none; }
.scd__code { font-variant-numeric: tabular-nums; white-space: nowrap; }
.scd__old { color: var(--cwq-muted); text-decoration: line-through; }
.scd__new { font-weight: 600; }
.scd__amt {
  text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums;
}

.scd__note {
  margin: 12px 0 0; font-size: var(--cwq-font-sm); line-height: 1.75; color: var(--cwq-muted);
}
</style>
