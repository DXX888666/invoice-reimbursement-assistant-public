<template>
  <div>
    <div class="stat-strip">
      <div class="stat-cell" :class="{ major: c.major }" v-for="c in cards" :key="c.label">
        <div class="stat-label">{{ c.label }}</div>
        <div class="stat-value" :class="{ zero: c.zero }">{{ c.value }}</div>
        <div class="stat-hint">{{ c.hint }}</div>
      </div>
    </div>

    <el-card class="card">
      <template #header>
        <div class="panel-head">
          <div>
            <div class="panel-title">最近报销批次</div>
            <div class="panel-sub">点击任一行进入预审中心</div>
          </div>
          <el-button link type="primary" @click="router.push('/batches')">全部批次 <el-icon><ArrowRight /></el-icon></el-button>
        </div>
      </template>
      <el-table :data="batches" class="clickable-table" empty-text="还没有报销批次" @row-click="(r: any) => router.push(`/batches/${r.id}`)">
        <el-table-column label="批次" min-width="220">
          <template #default="{ row }">
            <div class="batch-name">{{ row.name }}</div>
            <div class="muted">{{ row.applicant || '未填申请人' }} · {{ row.department || '未填部门' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="发票" width="64" align="right" prop="invoice_count" />
        <el-table-column label="价税合计" width="104" align="right">
          <template #default="{ row }"><span class="num">¥{{ row.total_amount }}</span></template>
        </el-table-column>
        <el-table-column label="预审结论" width="132">
          <template #default="{ row }">
            <el-tag v-if="row.conclusion" :type="CONCLUSION_TYPE[row.conclusion]" effect="light">{{ CONCLUSION_LABEL[row.conclusion] }}</el-tag>
            <span v-else class="muted">尚未预审</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="160">
          <template #default="{ row }">
            <span class="status-text"><span class="status-dot" :class="row.status"></span>{{ batchStatusText(row) }}</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card class="card">
      <template #header>
        <div class="panel-head">
          <div>
            <div class="panel-title">预审流程与规则命中</div>
            <div class="panel-sub">流程按步骤执行；规则分布统计各批次最新一次预审的命中</div>
          </div>
        </div>
      </template>
      <div class="overview-grid">
        <div class="flow">
          <div class="flow-step" v-for="(step, i) in flow" :key="step.title">
            <div class="flow-no">{{ String(i + 1).padStart(2, '0') }}</div>
            <div>
              <div class="flow-title">{{ step.title }}</div>
              <div class="flow-desc">{{ step.desc }}</div>
            </div>
          </div>
        </div>
        <div class="rule-chart">
          <div class="chart-title">规则命中分布</div>
          <div v-if="ruleRows.length" class="bar-list">
            <div v-for="r in ruleRows" :key="r.code" class="bar-row">
              <span class="bar-label" :title="`${r.code} ${r.label}`"><b class="rule-code">{{ r.code }}</b>{{ r.label }}</span>
              <div class="bar-track"><div class="bar-fill" :style="{ width: `${(r.count / maxRuleCount) * 100}%` }" /></div>
              <span class="bar-count num">{{ r.count }}</span>
            </div>
          </div>
          <div v-else class="empty-rule">暂无规则命中，完成预审后显示</div>
        </div>
      </div>
    </el-card>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight } from '@element-plus/icons-vue'
import { getStats, listBatches } from '../api'
import { CONCLUSION_LABEL, CONCLUSION_TYPE, RULE_LABEL, batchStatusText } from '../format'

const router = useRouter()
const stats = ref<any>({})
const batches = ref<any[]>([])
const sum = (k: string) => batches.value.reduce((a, b) => a + Number(b.summary?.[k] || 0), 0)
const cards = computed(() => {
  const passedAmount = sum('passed_amount')
  const needsReview = sum('needs_review')
  const flagged = sum('flagged')
  const invoices = Number(stats.value.invoices ?? 0)
  return [
    { label: '通过金额', value: `¥${passedAmount.toFixed(2)}`, hint: '已通过校验', major: true, zero: passedAmount === 0 },
    { label: '待复核', value: needsReview, hint: '张发票', major: true, zero: needsReview === 0 },
    { label: '已拦截', value: flagged, hint: '张发票', major: false, zero: flagged === 0 },
    { label: '发票总数', value: invoices, hint: '张已上传', major: false, zero: invoices === 0 }
  ]
})
const ruleRows = computed(() =>
  Object.entries((stats.value.findings_by_rule || {}) as Record<string, number>)
    .map(([code, count]) => ({ code, count: Number(count), label: RULE_LABEL[code] || '规则命中' }))
    .sort((a, b) => b.count - a.count)
)
const maxRuleCount = computed(() => Math.max(1, ...ruleRows.value.map((r) => r.count)))
const flow = [
  { title: '上传发票', desc: '支持 PDF / 图片 / ZIP 批量上传，异常文件自动跳过并说明原因。' },
  { title: '识别与抽取', desc: '读取票面字段并记录置信度，低置信度与两路不一致字段标出。' },
  { title: '规则预审', desc: '查重、字段与报销规则校验，批次级问题单独提示。' },
  { title: '复核与导出', desc: '对照原件复核后导出汇总表与异常清单。' }
]
onMounted(async () => {
  const [st, bs] = await Promise.all([getStats(), listBatches()])
  stats.value = st
  batches.value = bs as any[]
})
</script>

<style scoped>
.card { margin-bottom: 16px; }
.stat-strip {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  background: var(--paper); border: 1px solid var(--line); border-radius: 10px;
  margin-bottom: 16px; box-shadow: 0 1px 2px rgba(31, 42, 36, 0.035);
}
.stat-cell { padding: 18px 22px; border-left: 1px solid var(--line-soft); }
.stat-cell:first-child { border-left: none; }
.stat-label { font-size: 12px; color: #7e857f; letter-spacing: 0.04em; }
.stat-value { font-size: 22px; font-weight: 600; color: var(--ink); line-height: 1.25; margin-top: 6px; font-variant-numeric: tabular-nums; }
.stat-cell.major .stat-value { font-size: 30px; }
.stat-value.zero { color: #a9aea8; font-weight: 500; }
.stat-hint { font-size: 11.5px; color: #9a9f99; margin-top: 4px; }
.clickable-table :deep(.el-table__row) { cursor: pointer; }
.batch-name { font-weight: 550; color: var(--ink); }
.status-text { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: #6c736d; }
.status-dot { width: 6px; height: 6px; border-radius: 50%; background: #b9b5aa; }
.status-dot.reviewing { background: #c28a3c; }
.status-dot.audited { background: #3f7a59; }
.status-dot.exported { background: #215e55; }
.overview-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr); gap: 24px; align-items: start; }
.flow { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.flow-step { display: flex; gap: 8px; }
.flow-no { font-family: "Cascadia Mono", Consolas, monospace; font-size: 10.5px; color: #7c8a84; padding-top: 2px; letter-spacing: 0.03em; }
.flow-title { font-size: 12.5px; font-weight: 600; color: var(--ink); }
.flow-desc { font-size: 11.5px; line-height: 1.55; color: #808680; margin-top: 3px; }
.rule-chart { border-left: 1px solid var(--line-soft); padding-left: 20px; }
.chart-title { font-size: 12px; color: #7e857f; letter-spacing: 0.03em; margin-bottom: 10px; }
.bar-list { display: flex; flex-direction: column; gap: 7px; }
.bar-row { display: flex; align-items: center; gap: 8px; font-size: 12px; color: #5c655f; }
.bar-label { flex: 0 0 138px; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rule-code { font-family: "Cascadia Mono", Consolas, monospace; font-size: 11px; color: #6a5a3e; background: #f5f1e8; border-radius: 3px; padding: 1px 5px; margin-right: 5px; }
.bar-track { flex: 1; min-width: 40px; height: 8px; border-radius: 4px; background: #f1efe8; overflow: hidden; }
.bar-fill { height: 100%; border-radius: 4px; background: #215e55; }
.bar-count { flex: none; width: 24px; text-align: right; font-variant-numeric: tabular-nums; color: var(--ink); }
.empty-rule { font-size: 12px; color: #9a9f99; padding: 10px 0; }
@media (max-width: 900px) {
  .stat-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stat-cell:nth-child(3) { border-left: none; border-top: 1px solid var(--line-soft); }
  .stat-cell:nth-child(4) { border-top: 1px solid var(--line-soft); }
  .overview-grid { grid-template-columns: 1fr; }
  .rule-chart { border-left: none; padding-left: 0; border-top: 1px solid var(--line-soft); padding-top: 14px; }
  .flow { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
