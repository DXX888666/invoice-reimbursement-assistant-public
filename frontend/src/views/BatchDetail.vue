<template>
  <div v-if="batch" class="batch-page">
    <el-card class="card sheet-card">
      <div class="head-top">
        <div class="head-main">
          <div class="title-row">
            <h2 class="batch-name">{{ batch.name }}</h2>
            <span v-if="audit.record" class="conclusion-label">最近一次预审结论</span>
            <el-tag v-if="audit.record" :type="CONCLUSION_TYPE[audit.record.conclusion]" effect="light">{{ CONCLUSION_LABEL[audit.record.conclusion] }}</el-tag>
          </div>
          <div class="meta-row">
            <span>{{ batch.applicant || '未填申请人' }} · {{ batch.department || '未填部门' }} · {{ batch.applicant_category }}</span>
            <span>报销主体：{{ batch.reimbursing_entity || '—' }}</span>
            <span>报销期间：{{ batch.period_start || '—' }} 至 {{ batch.period_end || '—' }}</span>
            <span>报销日期：{{ batch.claim_date || '审核当天' }}</span>
            <span v-if="lastExportedAt">最近导出：{{ formatTime(lastExportedAt) }}</span>
          </div>
        </div>
        <div class="head-actions">
          <el-upload :show-file-list="false" multiple :auto-upload="false" accept=".pdf,.png,.jpg,.jpeg,.zip" :on-change="onFile" class="upload-trigger">
            <el-button :icon="Upload" title="支持 PDF / 图片 / ZIP 压缩包">上传发票</el-button>
          </el-upload>
          <el-button :icon="Search" :loading="busy" :disabled="!batch.invoices.length" @click="extract">识别</el-button>
          <el-button type="primary" :loading="busy" :disabled="!batch.invoices.length" @click="runAuditNow">{{ audit.record ? '重新预审' : '开始预审' }}</el-button>
          <span class="action-divider"></span>
          <el-dropdown trigger="click" class="export-dd" @command="exportAs">
            <el-button :icon="Download" plain>导出报表<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="excel" :disabled="!audit.record">导出 Excel（汇总表 + 异常清单）</el-dropdown-item>
                <el-dropdown-item command="csv" :disabled="!audit.record">导出 CSV</el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
          <el-button :icon="EditPen" text @click="editVisible = true">编辑</el-button>
        </div>
      </div>

      <div v-if="audit.record" class="summary-panel">
        <div class="sum-grid">
          <div class="sum-item"><span>发票总数</span><b class="num" :class="{ zero: !s.total }">{{ s.total }}</b></div>
          <div class="sum-item"><span>通过校验</span><b class="num" :class="s.passed > 0 ? 'ok' : 'zero'">{{ s.passed }}</b></div>
          <div class="sum-item"><span>待复核</span><b class="num" :class="s.needs_review > 0 ? 'warn' : 'zero'">{{ s.needs_review }}</b></div>
          <div class="sum-item"><span>已拦截</span><b class="num" :class="s.flagged > 0 ? 'bad' : 'zero'">{{ s.flagged }}</b></div>
          <div class="sum-item"><span>已退回</span><b class="num" :class="s.rejected > 0 ? 'bad' : 'zero'">{{ s.rejected || 0 }}</b></div>
          <div class="sum-item"><span>识别失败</span><b class="num" :class="{ zero: !s.parse_failed }">{{ s.parse_failed }}</b></div>
          <div class="sum-item"><span>不支持票种</span><b class="num" :class="{ zero: !s.unsupported }">{{ s.unsupported || 0 }}</b></div>
          <div class="sum-item amount"><span>价税合计</span><b class="num" :class="{ zero: !Number(s.total_amount || 0) }">¥{{ s.total_amount }}</b></div>
          <div class="sum-item amount"><span>通过金额</span><b class="num" :class="{ zero: !Number(s.passed_amount || 0) }">¥{{ s.passed_amount }}</b></div>
        </div>
        <div class="summary-note">
          <span>{{ s.disclaimer }}</span>
          <el-tooltip :content="conclusionNote" placement="top" effect="dark">
            <el-icon class="note-tip" :class="{ ready: canRefreshConclusion }"><InfoFilled /></el-icon>
          </el-tooltip>
        </div>
      </div>
      <div v-else class="pre-audit-tip">
        <span>尚未预审</span>上传发票并完成识别后，点击「开始预审」生成汇总与审核发现。
      </div>

      <div v-if="batchFindings.length" class="batch-alerts">
        <el-alert v-for="f in batchFindings" :key="f.id" type="warning" :closable="false" show-icon
                  :title="`整批次规则命中 ${f.rule_code}：${f.title}`">
          <div class="alert-desc">{{ f.description }}</div>
          <div class="alert-action">处理建议：{{ f.suggested_action }}</div>
        </el-alert>
      </div>
    </el-card>

    <el-card class="card list-card">
      <template #header>
        <div class="panel-head">
          <div>
            <div class="panel-title">发票清单</div>
            <div class="panel-sub">点击任意行查看原件与复核</div>
          </div>
          <div class="status-legend">
            <span><i class="lg ok"></i>通过校验</span>
            <span><i class="lg warn"></i>待复核（警告 / 复核项）</span>
            <span><i class="lg bad"></i>已拦截（存在阻断项）</span>
          </div>
        </div>
      </template>
      <div class="list-toolbar">
        <el-select v-model="listFilter" size="small" class="toolbar-select" aria-label="按状态筛选">
          <el-option v-for="o in FILTER_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <el-input v-model="listKeyword" size="small" clearable :prefix-icon="Search" placeholder="搜索发票号码 / 销售方 / 文件名" class="toolbar-search" aria-label="搜索发票号码、销售方或文件名" />
        <el-select v-model="listSort" size="small" class="toolbar-select" aria-label="排序方式">
          <el-option v-for="o in SORT_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <el-button v-if="filtersActive" link type="primary" size="small" @click="resetFilters">重置筛选</el-button>
        <span class="toolbar-count">{{ listCountText }}</span>
      </div>
      <el-table :data="tableInvoices" class="invoice-table compact-table" highlight-current-row v-loading="busy" :row-class-name="rowClass" :empty-text="emptyListText" @row-click="(row: any) => openInvoice(row)">
        <el-table-column label="状态 / 风险" width="102">
          <template #default="{ row }">
            <div class="status-tags">
              <el-tag size="small" :type="STATUS_TYPE[row.review_status]" effect="light">{{ STATUS_TAG_LABEL[row.review_status] || row.status_label }}</el-tag>
              <span v-if="row.exported_at" class="exported-flag muted" :title="`导出于 ${formatTime(row.exported_at)}`">已导出</span>
            </div>
            <div v-if="row.risk_level && row.risk_level !== 'low'" class="risk-text" :class="row.risk_level">
              风险 {{ row.risk_level === 'high' ? '高' : '中' }} · {{ row.risk_score }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="文件 / 发票号码 / 开票日期" min-width="150">
          <template #default="{ row }">
            <div class="file-name" :title="row.file_name">{{ row.file_name }}</div>
            <div v-if="row.invoice_number || row.invoice_date" class="sub-no">
              <span class="mono invoice-no">{{ row.invoice_number || '无号码' }}</span><template v-if="row.invoice_date"> · {{ row.invoice_date }}</template>
            </div>
            <div v-if="row.parse_error" class="parse-err">{{ PARSE_STATUS_LABEL[row.parse_status] || row.parse_status }}：{{ row.parse_error }}</div>
          </template>
        </el-table-column>
        <el-table-column label="销售方 / 费用" min-width="104">
          <template #default="{ row }">
            <div class="seller" :title="row.seller_name">{{ row.seller_name || '—' }}</div>
            <div class="sub-expense">{{ row.expense_type || '费用未分类' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="价税合计" width="84" align="right">
          <template #default="{ row }"><span class="num amount-cell">{{ row.total_amount ? `¥${row.total_amount}` : '—' }}</span></template>
        </el-table-column>
        <el-table-column label="审核发现" min-width="112">          <template #default="{ row }">
            <div v-if="findingsFor(row.id).length" class="finding-cell" @click.stop="openInvoice(row, 'findings')">
              <div v-for="f in findingsFor(row.id)" :key="f.id" class="finding-line" :title="`${f.rule_code} ${f.title}`">
                <span class="rule-code">{{ f.rule_code }}</span>
                <span class="finding-name">{{ f.title }}</span>
              </div>
            </div>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="72" fixed="right">
          <template #default="{ row }">
            <div @click.stop>
              <el-dropdown trigger="click" @command="(cmd: string) => onRowCommand(cmd, row)">
                <el-button link type="primary" size="small">更多<el-icon class="el-icon--right"><ArrowDown /></el-icon></el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item :command="row.parse_status === 'parsed' ? 'reextract' : 'extract'">{{ row.parse_status === 'parsed' ? '重识别' : '识别' }}</el-dropdown-item>
                    <el-dropdown-item command="delete" divided>删除</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card class="card" v-if="runs.length">
      <template #header>
        <div class="panel-head">
          <div>
            <div class="panel-title">执行轨迹</div>
            <div class="panel-sub">本次预审依次调用的工具与耗时</div>
          </div>
        </div>
      </template>
      <el-collapse v-model="traceOpen" class="trace-collapse">
        <el-collapse-item :title="`工具调用步骤（${runs.length} 条执行记录）`" name="trace">
          <el-tabs v-model="runTab">
            <el-tab-pane v-for="r in runs" :key="r.id" :label="`#${r.id} ${PLANNER_LABEL[r.planner] || r.planner}`" :name="String(r.id)">
              <div class="run-meta">{{ r.task_text }} · {{ r.status === 'success' ? '成功' : r.status }} · {{ summaryText(r.summary) }}</div>
              <div class="trace-list">
                <div v-for="st in r.steps" :key="st.step" class="trace-item">
                  <div class="trace-head">
                    <span class="step-no">{{ st.step }}</span>
                    <b class="step-tool-name">{{ TOOL_LABEL[st.tool] || st.tool }}</b>
                    <span class="muted step-tool-code">{{ st.tool }}</span>
                    <span class="step-status" :class="st.status">{{ st.status === 'success' ? '成功' : '失败' }}</span>
                    <span class="muted num trace-ms">{{ msText(st.duration_ms) }}</span>
                  </div>
                  <div class="trace-sum">{{ traceText(st.tool, st.summary) }}</div>
                  <div v-if="st.error" class="parse-err">{{ st.error }}</div>
                </div>
              </div>
            </el-tab-pane>
          </el-tabs>
        </el-collapse-item>
      </el-collapse>
    </el-card>

    <el-drawer v-model="drawer" size="min(1220px, 94vw)" destroy-on-close class="invoice-drawer">
      <template #header>
        <div class="drawer-head">
          <div class="drawer-head-main">
            <div class="drawer-file" :title="current?.file_name">{{ current?.file_name }}</div>
            <div v-if="current" class="drawer-meta">
              <el-tag size="small" :type="STATUS_TYPE[current.review_status]" effect="light">{{ STATUS_TAG_LABEL[current.review_status] || current.status_label }}</el-tag>
              <span v-if="current.exported_at" class="exported-flag muted">已导出 {{ formatTime(current.exported_at) }}</span>
              <el-tag v-if="current.risk_level && current.risk_level !== 'low'" size="small" :type="RISK_TYPE[current.risk_level]" effect="plain">风险：{{ current.risk_level === 'high' ? '高' : '中' }} · {{ current.risk_score }}</el-tag>
              <span class="drawer-hint">{{ reviewHint(current) }}</span>
            </div>
          </div>
          <el-button v-if="current" size="small" :icon="Search" :loading="busy" plain class="drawer-extract" @click="extractOne(current)">
            {{ current.parse_status === 'parsed' ? '重新识别' : '识别此张' }}
          </el-button>
        </div>
      </template>

      <div v-if="current" class="drawer-grid">
        <div class="preview">
          <div class="preview-bar">
            <span>{{ current.file_type === 'pdf' ? '发票原件 · PDF' : '发票原件 · 图片' }}</span>
            <a :href="current.file_url" target="_blank" rel="noopener">在新窗口打开</a>
          </div>
          <div class="preview-body">
            <iframe v-if="current.file_type === 'pdf'" :key="current.id" :src="current.file_url" title="发票原件预览" />
            <img v-else :key="current.id" :src="current.file_url" :alt="current.file_name" />
          </div>
        </div>

        <div class="detail">
          <el-alert v-if="current.parse_error" :title="`${PARSE_STATUS_LABEL[current.parse_status] || current.parse_status}：${current.parse_error}`" type="warning" :closable="false" show-icon class="parse-alert" />
          <el-tabs v-model="activeTab">
            <el-tab-pane label="字段信息" name="fields">
              <div class="field-tip">问题字段与低置信度 / 两路不一致字段已标色，请对照原件核对。</div>
              <el-form label-width="86px" size="small" class="field-form">
                <el-form-item v-for="k in fieldKeys" :key="k" :label="FIELD_LABEL[k]" :class="{ 'is-issue': issueSet.has(k) }">
                  <div class="field-control">
                    <el-input v-model="edit[k]" :class="{ warn: lowSet.has(k) && !mismatchSet.has(k), mismatch: mismatchSet.has(k), issue: issueSet.has(k) && !mismatchSet.has(k) && !lowSet.has(k) }" />
                    <div class="field-meta">
                      <span v-if="mismatchSet.has(k)" class="field-flag bad">两路不一致：{{ mismatchNote(k) }}</span>
                      <span v-else-if="lowSet.has(k)" class="field-flag warn">置信度低于阈值，请对照原件核对</span>
                      <span class="conf muted">{{ confLabel(k) }}</span>
                    </div>
                  </div>
                </el-form-item>
                <el-form-item label="费用类型">
                  <el-select v-model="edit.expense_type" style="width: 180px"><el-option v-for="t in EXPENSE_TYPES" :key="t" :value="t" /></el-select>
                </el-form-item>
              </el-form>
              <div class="save-row">
                <el-button size="small" type="primary" @click="saveFields">保存字段修改</el-button>
                <span class="muted">来源：{{ current.source }} · 人工修改后置信度记为 1.0，重新预审后生效</span>
              </div>
              <el-table v-if="current.items?.length" :data="current.items" size="small" class="items-table">
                <el-table-column prop="name" label="明细" />
                <el-table-column prop="quantity" label="数量" width="76" />
                <el-table-column prop="unit_price" label="单价" width="96" />
                <el-table-column prop="amount" label="金额" width="88" />
                <el-table-column prop="tax_rate" label="税率" width="60" />
                <el-table-column prop="tax" label="税额" width="76" />
              </el-table>
            </el-tab-pane>

            <el-tab-pane :label="`审核发现 (${findings.length})`" name="findings">
              <div v-if="!findings.length" class="empty-block">本次预审未命中规则。仍可对照原件核对字段后给出复核结论。</div>
              <div v-for="f in findings" :key="f.id" class="finding-item">
                <div class="finding-head">
                  <span class="finding-dot" :class="f.finding_level"></span>
                  <span class="rule-code">{{ f.rule_code }}</span>
                  <el-tag v-if="f.resolved" size="small" type="success" effect="plain">已复核</el-tag>
                  <span v-if="f.explanation_source === 'llm'" class="muted model-tag">模型润色</span>
                </div>
                <div class="finding-row" :title="f.description">
                  <span class="finding-key">问题</span>
                  <span class="finding-title">{{ f.title }}</span>
                </div>
                <div class="finding-row">
                  <span class="finding-key">当前值 / 期望值</span>
                  <span class="finding-val actual">{{ evidenceText(f, 'actual') }}</span>
                  <span class="finding-vs">/</span>
                  <span class="finding-val expected">{{ evidenceText(f, 'expected') }}</span>
                </div>
                <div class="finding-row action">
                  <span class="finding-key">建议</span>
                  <span>{{ f.suggested_action }}</span>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane :label="`复核留痕 (${currentReviews.length})`" name="reviews">
              <div class="trail-tip">按时间先后展示本张发票在当前审核记录下的人工复核留痕；重新预审会生成新的审核记录。</div>
              <div v-if="!currentReviews.length" class="empty-block">暂无复核留痕。填写复核人并给出复核结论后，记录会显示在这里。</div>
              <div v-for="rv in currentReviews" :key="rv.id" class="review-log-item">
                <div class="review-log-head">
                  <el-tag size="small" :type="DECISION_TYPE[rv.decision] || 'info'" effect="light">{{ DECISION_LABEL[rv.decision] || rv.decision }}</el-tag>
                  <b class="review-log-by">{{ rv.reviewer }}</b>
                  <span class="review-log-time muted">{{ formatTime(rv.created_at) }}</span>
                </div>
                <div class="review-log-note"><span class="muted">复核意见：</span>{{ rv.note || '未填写' }}</div>
                <div v-if="changeEntries(rv.field_changes).length" class="review-log-changes">
                  <span class="muted">字段修改：</span>
                  <span v-for="[k, v] in changeEntries(rv.field_changes)" :key="k" class="change-chip">{{ FIELD_LABEL[k] || k }}：{{ changeText(v) }}</span>
                </div>
              </div>
            </el-tab-pane>
          </el-tabs>
        </div>
      </div>

      <template #footer v-if="current && audit.record">
        <div class="review-bar">
          <div class="review-lead">
            <div class="review-title-row">
              <span class="review-title">人工复核</span>
              <el-input ref="reviewerInput" v-model="reviewer" size="small" placeholder="请输入复核人" maxlength="20" clearable class="reviewer-input" aria-label="复核人（必填）" />
            </div>
            <div class="review-sub">{{ reviewHint(current) }}</div>
          </div>
          <el-input v-model="reviewNote" placeholder="复核意见（可选）" clearable class="review-input" />
          <div class="review-actions">
            <el-button type="success" plain @click="review('confirmed')">确认通过</el-button>
            <el-button plain @click="review('false_positive')">标记误报</el-button>
            <el-button type="danger" plain @click="review('rejected')">退回</el-button>
          </div>
        </div>
      </template>
    </el-drawer>

    <el-dialog v-model="editVisible" title="编辑批次" width="520px">
      <el-form label-width="96px">
        <el-form-item label="批次名称"><el-input v-model="batch.name" /></el-form-item>
        <el-form-item label="事由说明"><el-input v-model="batch.note" type="textarea" :rows="2" /></el-form-item>
        <el-form-item label="报销日期"><el-date-picker v-model="batch.claim_date" type="date" value-format="YYYY-MM-DD" style="width:100%" /></el-form-item>
        <el-form-item label="人员类别">
          <el-select v-model="batch.applicant_category"><el-option value="教师" /><el-option value="其他人员" /></el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" @click="saveBatch">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, Download, EditPen, InfoFilled, Search, Upload } from '@element-plus/icons-vue'
import * as api from '../api'
import {
  CONCLUSION_LABEL, CONCLUSION_TYPE, DECISION_LABEL, DECISION_TYPE, EXPENSE_TYPES, FIELD_LABEL, PARSE_STATUS_LABEL, PLANNER_LABEL, RISK_TYPE,
  STATUS_TAG_LABEL, STATUS_TYPE, TOOL_LABEL, msText, summaryText, traceText
} from '../format'

const MISMATCH_PREFIX = '[两路不一致] '
const route = useRoute()
const id = Number(route.params.id)
const download = api.download
const batch = ref<any>(null)
const audit = ref<any>({ record: null, findings: [], invoices: [], runs: [] })
const runs = ref<any[]>([])
const runTab = ref('')
const traceOpen = ref<string[]>([])
const busy = ref(false)
const drawer = ref(false)
const current = ref<any>(null)
const edit = ref<any>({})
const reviewNote = ref('')
const savedReviewer = (localStorage.getItem('invoice_reviewer') || '').trim()
const reviewer = ref(savedReviewer === '复核人' ? '' : savedReviewer)
const reviewerInput = ref<any>(null)
const editVisible = ref(false)
const activeTab = ref('fields')
const listFilter = ref('all')
const listKeyword = ref('')
// 默认异常优先：已拦截 → 待复核 → 已退回 → 其他（待确认/识别异常）→ 通过校验
const listSort = ref('status')
const reviews = ref<any[]>([])

const FILTER_OPTIONS = [
  { value: 'all', label: '全部状态' },
  { value: 'needs_review', label: '待复核' },
  { value: 'flagged', label: '已拦截' },
  { value: 'rejected', label: '已退回' },
  { value: 'passed', label: '通过校验' },
  { value: 'other', label: '待确认 / 识别异常' }
]
const SORT_OPTIONS = [
  { value: 'status', label: '异常优先' },
  { value: 'default', label: '默认顺序' },
  { value: 'amount_desc', label: '金额从高到低' },
  { value: 'amount_asc', label: '金额从低到高' }
]

const fieldKeys = Object.keys(FIELD_LABEL)
const s = computed(() => audit.value.record?.summary || {})
const rawInvoices = computed(() => (audit.value.invoices.length ? audit.value.invoices : batch.value?.invoices || []))
const lastExportedAt = computed(() => rawInvoices.value.reduce((m: string, r: any) => (r.exported_at && r.exported_at > m ? r.exported_at : m), ''))
// 列表筛选分组：通过校验 / 复核通过 / 已导出归为通过；待确认、识别失败、不支持票种归为其他
const rowGroup = (row: any): string => {
  if (row.parse_status !== 'parsed') return 'other'
  if (row.review_status === 'needs_review') return 'needs_review'
  if (row.review_status === 'flagged') return 'flagged'
  if (row.review_status === 'rejected') return 'rejected'
  if (['passed_initial_check', 'confirmed', 'exported'].includes(row.review_status)) return 'passed'
  return 'other'
}
const filtersActive = computed(() => listFilter.value !== 'all' || !!listKeyword.value.trim() || listSort.value !== 'status')
const tableInvoices = computed(() => {
  const kw = listKeyword.value.trim().toLowerCase()
  let rows = rawInvoices.value.filter((row: any) => {
    if (listFilter.value !== 'all' && rowGroup(row) !== listFilter.value) return false
    if (!kw) return true
    return [row.invoice_number, row.seller_name, row.file_name].some((v: any) => String(v || '').toLowerCase().includes(kw))
  })
  if (listSort.value === 'status') {
    const rank: Record<string, number> = { flagged: 0, needs_review: 1, rejected: 2, other: 3, passed: 4 }
    rows = [...rows].sort((a: any, b: any) => rank[rowGroup(a)] - rank[rowGroup(b)])
  } else if (listSort.value === 'amount_desc') {
    rows = [...rows].sort((a: any, b: any) => Number(b.total_amount || 0) - Number(a.total_amount || 0))
  } else if (listSort.value === 'amount_asc') {
    rows = [...rows].sort((a: any, b: any) => Number(a.total_amount || 0) - Number(b.total_amount || 0))
  }
  return rows
})
const listCountText = computed(() => (filtersActive.value ? `筛选结果 ${tableInvoices.value.length} / ${rawInvoices.value.length} 张` : `共 ${rawInvoices.value.length} 张`))
const emptyListText = computed(() => (rawInvoices.value.length ? '没有符合当前筛选或搜索条件的发票' : '还没有发票，请先上传 PDF / 图片 / ZIP'))
const rowClass = ({ row }: any) => (rowGroup(row) === 'needs_review' ? 'row-needs-review' : '')
const resetFilters = () => {
  listFilter.value = 'all'
  listKeyword.value = ''
  listSort.value = 'status'
}

const canRefreshConclusion = computed(() => {
  const c = audit.value.record?.conclusion
  if (!c || c === 'PASS') return false
  return Number(s.value.needs_review || 0) === 0 && Number(s.value.flagged || 0) === 0 && Number(s.value.rejected || 0) === 0
})
const conclusionNote = computed(() => (canRefreshConclusion.value
  ? '顶部为最近一次预审结论，人工复核不会自动改写；当前待复核 / 已拦截 / 已退回发票已全部处理，可点击「重新预审」刷新预审结论。'
  : '顶部为最近一次预审结论，人工复核不会自动改写（汇总数据随复核实时更新）；待复核 / 已拦截 / 已退回全部处理完后，可点击「重新预审」刷新预审结论。'))

const currentReviews = computed(() => reviews.value.filter((r: any) => r.invoice_id === current.value?.id))
const changeEntries = (changes: any): [string, any][] => (changes && typeof changes === 'object' && !Array.isArray(changes) ? Object.entries(changes) : [])
const changeText = (v: any) => {
  if (v === null || v === undefined || v === '') return '（空）'
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}
const formatTime = (ts: any) => String(ts || '').replace('T', ' ').replace(/\.\d+/, '')
const findingMap = computed(() => {
  const map: Record<number, any[]> = {}
  for (const f of audit.value.findings || []) {
    if (f.invoice_id) (map[f.invoice_id] ||= []).push(f)
  }
  return map
})
const findingsFor = (invoiceId: number) => findingMap.value[invoiceId] || []
const lowSet = computed(() => new Set<string>(current.value?.low_confidence_fields || []))
// OCR 与模型两路识别结果不一致的字段：红色高亮，悬停显示两边的值。后端在字段备注前加固定前缀，
// 不能按“包含‘不一致’”判断（其他备注里也有这几个字）
const mismatchSet = computed(() => new Set<string>((current.value?.fields || []).filter((x: any) => x.note?.startsWith(MISMATCH_PREFIX)).map((x: any) => x.field_name)))
const mismatchNote = (k: string) => fieldNote(k).replace(MISMATCH_PREFIX, '')
const fieldNote = (k: string) => current.value?.fields?.find((x: any) => x.field_name === k)?.note || ''
const findings = computed(() => findingsFor(current.value?.id))
// 当前发票审核发现涉及的字段：在字段信息表单中标红
const issueSet = computed(() => new Set<string>(findings.value.map((f: any) => f.evidence?.field).filter((k: any) => k && fieldKeys.includes(k))))
const evidenceText = (f: any, key: 'actual' | 'expected') => {
  const v = f.evidence?.[key]
  return v === null || v === undefined || v === '' ? '—' : String(v)
}
// 整批次规则命中（invoice_id 为空，如 R504 批次总额超限）：在批次顶部单独提示，不归属到单张发票
const batchFindings = computed(() => audit.value.findings.filter((f: any) => !f.invoice_id))

const reviewHint = (inv: any): string => {
  if (!inv) return ''
  if (inv.parse_status === 'failed') return '识别失败：请核对文件后重新上传，或在字段中人工补录'
  if (inv.parse_status === 'unsupported') return '不支持票种：不参与通过金额统计，可按对应流程人工处理'
  if (inv.parse_status === 'uploaded') return '文件已上传，尚未识别'
  if (inv.parse_status === 'processing') return '正在识别'
  const status = inv.review_status
  if (status === 'pending_confirmation') return '已完成识别，尚未预审；点击「开始预审」生成审核意见'
  if (status === 'passed_initial_check') return '未命中规则，审核通过；如发现票面问题仍可修改或复核'
  if (status === 'needs_review') return '存在警告或复核项，请对照原件确认后给出复核结论'
  if (status === 'flagged') return '存在阻断项，需核对后修改字段、标记误报或退回'
  if (status === 'confirmed') return '已人工确认通过'
  if (status === 'rejected') return '已退回，需修改或更正后重新提交'
  if (status === 'exported') return '已导出汇总表；如结论有误可重新复核并再次导出'
  return '请查看审核发现后给出复核结论'
}

const load = async () => {
  batch.value = await api.getBatch(id)
  audit.value = await api.getAudit(id)
  runs.value = audit.value.runs || []
  if (runs.value.length && !runTab.value) runTab.value = String(runs.value[runs.value.length - 1].id)
  const recordId = audit.value.record?.id
  if (recordId) {
    try {
      reviews.value = await api.listReviews(recordId)
    } catch {
      reviews.value = []
    }
  } else {
    reviews.value = []
  }
}

const onFile = async (file: any) => {
  const r: any = await api.uploadInvoices(id, [file.raw])
  if (r.skipped.length) {
    ElMessage.warning(`已上传 ${r.saved} 个文件，跳过 ${r.skipped.length} 个：${r.skipped.join('；')}`)
  } else {
    ElMessage.success(`已上传 ${r.saved} 个文件`)
  }
  load()
}
const extract = async () => {
  busy.value = true
  try {
    const r: any = await api.extractBatch(id)
    const msg = `识别完成：成功 ${r.parsed}，失败 ${r.failed}，不支持票种 ${r.unsupported}`
    if (r.failed || r.unsupported) ElMessage.warning(msg)
    else ElMessage.info(msg)
    await load()
  } finally {
    busy.value = false
  }
}
// 单张识别：只调用该发票的 extract 接口，不影响批次内其他发票；已识别的发票先确认再覆盖
const extractOne = async (row: any) => {
  if (!row?.id) return
  if (row.parse_status === 'parsed') {
    try {
      await ElMessageBox.confirm('重新识别将覆盖这张发票当前的字段（包括人工修改的内容），是否继续？', '重新识别', { type: 'warning' })
    } catch {
      return
    }
  }
  busy.value = true
  try {
    const result: any = await api.extractInvoice(row.id)
    await load()
    const list = audit.value.invoices.length ? audit.value.invoices : batch.value.invoices
    const fresh = list.find((i: any) => i.id === row.id)
    if (drawer.value && current.value?.id === row.id && fresh) {
      current.value = fresh
      edit.value = { ...fresh }
    }
    if (result?.parse_status === 'parsed') ElMessage.success('识别成功，重新预审后生效')
    else ElMessage.warning(`识别未成功：${result?.parse_error || '请人工补录字段'}`)
  } finally {
    busy.value = false
  }
}
const exportAs = (cmd: string) => {
  if (!audit.value.record) return ElMessage.warning('请先完成预审，再导出报表')
  download(`/api/v1/reports/${batch.value.id}/${cmd === 'csv' ? 'csv' : 'excel'}`)
}
const runAuditNow = async () => {
  busy.value = true
  try {
    const r: any = await api.startAudit(id)
    ElMessage.success(`预审完成：${CONCLUSION_LABEL[r.record.conclusion]}`)
    await load()
    runTab.value = String(r.run.id)
  } finally {
    busy.value = false
  }
}
const confLabel = (k: string) => {
  const f = current.value?.fields?.find((x: any) => x.field_name === k)
  return f ? `置信度 ${Number(f.confidence).toFixed(2)}` : ''
}
const openInvoice = (row: any, tab: 'fields' | 'findings' = 'fields') => {
  current.value = row
  edit.value = { ...row }
  reviewNote.value = ''
  activeTab.value = tab
  drawer.value = true
}
const saveFields = async () => {
  const fields: any = {}
  fieldKeys.forEach((k) => (fields[k] = edit.value[k] ?? null))
  const updated = await api.updateInvoice(current.value.id, { fields, expense_type: edit.value.expense_type })
  ElMessage.success('已保存，重新预审后生效')
  await load()
  const list = audit.value.invoices.length ? audit.value.invoices : batch.value.invoices
  current.value = list.find((i: any) => i.id === updated.id) || updated
  edit.value = { ...current.value }
}
const review = async (decision: string) => {
  const name = reviewer.value.trim()
  if (!name) {
    ElMessage.warning('请填写复核人')
    reviewerInput.value?.focus?.()
    return
  }
  reviewer.value = name
  localStorage.setItem('invoice_reviewer', name)
  await api.createReview({ audit_record_id: audit.value.record.id, invoice_id: current.value.id, reviewer: name, decision, note: reviewNote.value })
  const text: Record<string, string> = { confirmed: '已确认通过', false_positive: '已标记为误报', rejected: '已退回' }
  ElMessage.success(`${text[decision] || '复核结果已记录'}（复核人：${name}）`)
  await load()
  current.value = audit.value.invoices.find((i: any) => i.id === current.value.id) || current.value
}
const saveBatch = async () => {
  await api.updateBatch(id, batch.value)
  editVisible.value = false
  load()
}
const removeInvoice = async (row: any) => {
  await ElMessageBox.confirm(`删除发票「${row.file_name}」？`, '确认删除', { type: 'warning' })
  await api.deleteInvoice(row.id)
  load()
}
const onRowCommand = (cmd: string, row: any) => {
  if (cmd === 'delete') removeInvoice(row)
  else extractOne(row)
}
watch(() => route.params.id, load)
onMounted(load)
</script>

<style scoped>
.card { margin-bottom: 16px; }
.sheet-card :deep(.el-card__body) { padding-top: 20px; }
.head-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.head-main { min-width: 260px; flex: 1; }
.title-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.conclusion-label { font-size: 11.5px; color: #8a908a; letter-spacing: 0.02em; }
.batch-name { margin: 0; font-size: 19px; font-weight: 600; color: var(--ink); letter-spacing: 0.01em; line-height: 1.4; }
.meta-row { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-top: 8px; font-size: 12.5px; color: #7a817b; }
.meta-row span { white-space: nowrap; }
.head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-start; }
.export-dd { display: inline-flex; margin-left: 0; }
.upload-trigger { display: inline-flex; }
.upload-trigger :deep(.el-upload) { display: inline-flex; }
.action-divider { width: 1px; height: 20px; background: var(--line-soft); margin: 0 2px; }
.summary-panel { margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--line-soft); }
.sum-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px 16px; align-items: end; }
.sum-item { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.sum-item span { font-size: 11.5px; color: #8a908a; letter-spacing: 0.03em; }
.sum-item b { font-size: 17px; font-weight: 600; color: var(--ink); line-height: 1.2; white-space: nowrap; }
.sum-item b.ok { color: #3f7a59; }
.sum-item b.warn { color: #b2761f; }
.sum-item b.bad { color: #b4473f; }
.sum-item b.zero { color: #a9aea8; font-weight: 500; }
.sum-item.amount { border-left: 1px solid var(--line-soft); padding-left: 14px; }
.sum-item.amount b { font-size: 18px; color: var(--brand); }
.sum-item.amount b.zero { color: #a9aea8; }
.summary-note { margin-top: 12px; font-size: 11.5px; color: #9a9f99; display: flex; align-items: center; gap: 6px; }
.note-tip { font-size: 14px; color: #9a9f99; cursor: help; }
.note-tip.ready { color: #b2761f; }
.pre-audit-tip { margin-top: 16px; padding: 10px 14px; border-radius: 8px; background: #faf9f5; border: 1px dashed var(--line); font-size: 12.5px; color: #7a817b; }
.pre-audit-tip span { color: var(--ink); font-weight: 600; margin-right: 8px; }
.batch-alerts { margin-top: 14px; display: flex; flex-direction: column; gap: 8px; }
.alert-desc { margin-top: 2px; }
.alert-action { margin-top: 4px; }
.status-legend { display: flex; gap: 14px; flex-wrap: wrap; font-size: 11.5px; color: #8a908a; align-items: center; }
.status-legend span { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.list-toolbar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.toolbar-select { width: 142px; }
.toolbar-search { width: 232px; }
.toolbar-count { margin-left: auto; font-size: 12px; color: #8a908a; white-space: nowrap; }
.lg { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
.lg.ok { background: #5b9273; }
.lg.warn { background: #c99655; }
.lg.bad { background: #c46a62; }
.invoice-table :deep(.el-table__row) { cursor: pointer; }
.invoice-table :deep(.el-table__body tr.row-needs-review > td.el-table__cell) { background: #fffaf1; }
.invoice-table :deep(.el-table__body tr.row-needs-review > td.el-table__cell:first-child) { box-shadow: inset 3px 0 0 #d9a95e; }
.invoice-table :deep(.el-table__body tr.row-needs-review:hover > td.el-table__cell) { background: #faefdb; }
.invoice-table :deep(.el-table__body tr.row-needs-review.current-row > td.el-table__cell) { background: #f7e9cf; }
.compact-table :deep(.cell) { padding: 0 10px; line-height: 1.4; }
.compact-table :deep(td.el-table__cell), .compact-table :deep(th.el-table__cell) { padding: 5px 0; }
.status-tags { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.exported-flag { font-size: 11px; white-space: nowrap; }
.file-name { color: #6c746e; font-size: 11.5px; line-height: 1.4; word-break: break-all; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.sub-no { margin-top: 2px; font-size: 11.5px; color: #8a908a; line-height: 1.4; }
.invoice-no { font-size: 11.5px; }
.parse-err { margin-top: 3px; color: #b4473f; font-size: 11.5px; line-height: 1.5; }
.risk-text { margin-top: 3px; font-size: 11.5px; font-weight: 500; white-space: nowrap; }
.risk-text.high { color: #b4473f; }
.risk-text.medium { color: #b2761f; }
.risk-text.low { color: #3f7a59; }
.seller { color: var(--ink); font-size: 12.5px; font-weight: 600; line-height: 1.4; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sub-expense { margin-top: 2px; font-size: 11.5px; color: #8a908a; }
.amount-cell { color: var(--ink); font-size: 13px; font-weight: 650; white-space: nowrap; }
.finding-cell { display: flex; flex-direction: column; gap: 4px; cursor: pointer; min-width: 0; }
.finding-line { display: flex; align-items: center; gap: 5px; line-height: 1.45; min-width: 0; }
.rule-code { flex: none; font-family: "Cascadia Mono", Consolas, monospace; font-size: 11px; color: #6a5a3e; background: #f5f1e8; border-radius: 3px; padding: 1px 5px; }
.finding-name { font-size: 12px; color: #4b554e; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.del-link { padding: 0; }
.trace-collapse { border: none; }
.trace-collapse :deep(.el-collapse-item__header) { height: 34px; line-height: 34px; font-size: 12.5px; color: #6c746e; }
.trace-collapse :deep(.el-collapse-item__wrap) { border-bottom: none; }
.step-tool-name { font-size: 12.5px; color: var(--ink); }
.step-tool-code { font-family: "Cascadia Mono", Consolas, monospace; font-size: 11px; }
.run-meta { font-size: 12px; color: #7a817b; line-height: 1.6; }
.trace-list { display: flex; flex-direction: column; gap: 8px; margin-top: 12px; }
.trace-item { border: 1px solid var(--line-soft); border-radius: 8px; padding: 10px 12px; background: #fff; }
.trace-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.step-no { width: 20px; height: 20px; border-radius: 50%; background: #f1efe8; color: #6e756f; font-size: 11px; display: inline-flex; align-items: center; justify-content: center; }
.step-status { font-size: 11.5px; padding: 1px 6px; border-radius: 4px; background: #eaf2ed; color: #3f7a59; }
.step-status.failed { background: #f8ecea; color: #b4473f; }
.trace-ms { margin-left: auto; }
.trace-sum { margin-top: 6px; font-size: 11.5px; color: #6c746e; white-space: pre-wrap; word-break: break-all; }
.drawer-head { min-width: 0; display: flex; align-items: flex-start; gap: 14px; padding-right: 24px; }
.drawer-head-main { min-width: 0; flex: 1; }
.drawer-extract { flex: none; margin-top: 2px; }
.row-ops { display: flex; align-items: center; gap: 10px; white-space: nowrap; }
.row-ops :deep(.el-button) { padding: 0; margin-left: 0; font-size: 12.5px; }
.drawer-file { font-size: 14px; font-weight: 600; color: var(--ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.drawer-meta { margin-top: 6px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.drawer-hint { font-size: 12px; color: #7a817b; }
.drawer-grid { display: grid; grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr); gap: 18px; height: calc(100vh - 206px); min-height: 460px; }
.preview { display: flex; flex-direction: column; min-height: 0; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: #ecebe5; }
.preview-bar { display: flex; align-items: center; justify-content: space-between; padding: 8px 12px; background: #fbfaf7; border-bottom: 1px solid var(--line-soft); font-size: 12px; color: #7a817b; flex: none; }
.preview-bar a { color: var(--brand); text-decoration: none; font-weight: 500; }
.preview-bar a:hover { text-decoration: underline; }
.preview-body { flex: 1; min-height: 0; display: flex; background: #eceae3; }
.preview-body iframe { width: 100%; height: 100%; border: 0; display: block; background: #fff; }
.preview-body img { width: 100%; height: 100%; object-fit: contain; display: block; }
.detail { overflow: auto; min-width: 0; padding-right: 2px; }
.parse-alert { margin-bottom: 10px; }
.field-tip { font-size: 12px; color: #8a908a; margin-bottom: 12px; line-height: 1.5; }
.field-form :deep(.el-form-item) { margin-bottom: 12px; align-items: flex-start; }
.field-form :deep(.el-form-item__label) { font-size: 12.5px; color: #667069; line-height: 30px; }
.field-form :deep(.el-form-item__content) { min-width: 0; line-height: normal; }
.field-control { flex: 1; min-width: 0; width: 100%; }
.field-meta { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 3px; min-height: 16px; font-size: 11px; line-height: 16px; }
.field-flag { color: #b2761f; }
.field-flag.bad { color: #b4473f; }
.conf { margin-left: auto; white-space: nowrap; font-size: 11px; }
.warn :deep(.el-input__wrapper) { box-shadow: 0 0 0 1px #d9b487 inset; }
.mismatch :deep(.el-input__wrapper) { box-shadow: 0 0 0 1px #d9a19c inset; }
.mismatch :deep(.el-input__inner) { color: #b4473f; font-weight: 600; }
.issue :deep(.el-input__wrapper) { box-shadow: 0 0 0 1px #d9a19c inset; }
.issue :deep(.el-input__inner) { color: #b4473f; }
.field-form :deep(.el-form-item.is-issue .el-form-item__label) { color: #b4473f; font-weight: 600; }
.save-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 4px; }
.items-table { margin-top: 12px; }
.empty-block { padding: 22px 14px; text-align: center; font-size: 12.5px; color: #8a908a; border: 1px dashed var(--line); border-radius: 8px; }
.trail-tip { font-size: 12px; color: #8a908a; margin-bottom: 10px; line-height: 1.5; }
.review-log-item { border: 1px solid var(--line-soft); border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #fff; }
.review-log-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.review-log-by { font-size: 12.5px; color: var(--ink); }
.review-log-time { font-size: 11.5px; margin-left: auto; white-space: nowrap; }
.review-log-note { margin-top: 6px; font-size: 12.5px; line-height: 1.6; color: #4e5851; word-break: break-word; }
.review-log-changes { margin-top: 8px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 11.5px; line-height: 1.6; }
.change-chip { background: #f5f1e8; color: #6a5a3e; border-radius: 4px; padding: 1px 6px; word-break: break-all; }
.finding-item { border: 1px solid var(--line-soft); border-left: 3px solid #d9b487; border-radius: 6px; padding: 10px 14px; margin-bottom: 10px; background: #fff; }
.finding-head { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.finding-dot { width: 7px; height: 7px; border-radius: 50%; background: #c99655; }
.finding-dot.error { background: #c46a62; }
.finding-dot.info { background: #8a99a8; }
.finding-title { font-weight: 600; font-size: 13px; color: var(--ink); }
.model-tag { margin-left: 2px; }
.finding-row { display: flex; align-items: baseline; gap: 10px; margin-top: 8px; font-size: 12.5px; line-height: 1.6; color: #4e5851; word-break: break-word; }
.finding-key { flex: none; width: 86px; font-size: 11.5px; color: #9a9f99; }
.finding-val.actual { color: #b4473f; font-weight: 600; }
.finding-val.expected { color: #3f7a59; }
.finding-vs { color: #b9b5aa; }
.finding-row.action { color: #3f7a59; }
.review-bar { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; text-align: left; }
.review-lead { min-width: 170px; flex: 1; }
.review-title-row { display: flex; align-items: center; gap: 8px; }
.review-title { font-size: 13px; font-weight: 600; color: var(--ink); white-space: nowrap; }
.reviewer-input { width: 116px; }
.reviewer-input :deep(.el-input__wrapper) { padding: 1px 8px; }
.review-sub { margin-top: 3px; font-size: 11.5px; color: #8a908a; line-height: 1.5; }
.review-input { width: 230px; }
.review-actions { display: flex; gap: 8px; flex-wrap: wrap; }
@media (min-width: 1320px) {
  .sum-grid { grid-template-columns: repeat(7, minmax(56px, 1fr)) minmax(116px, 1.3fr) minmax(116px, 1.3fr); }
}
@media (max-width: 900px) {
  .drawer-grid { grid-template-columns: 1fr; height: auto; }
  .preview { height: 420px; }
  .detail { overflow: visible; }
}
</style>
