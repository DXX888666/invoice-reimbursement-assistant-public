export const STATUS_TYPE: Record<string, string> = {
  uploaded: 'info', processing: 'info', pending_confirmation: 'warning', reviewing: 'warning',
  passed_initial_check: 'success', needs_review: 'warning', flagged: 'danger', confirmed: 'success',
  rejected: 'danger', exported: 'success', unsupported: 'warning'
}
export const PARSE_STATUS_LABEL: Record<string, string> = {
  uploaded: '待识别', processing: '识别中', parsed: '已识别', failed: '识别失败', unsupported: '不支持该票种',
  pending_confirmation: '待确认'
}
// 列表里的短标签（后端 status_label 较长，窄列会被挤到相邻列）
export const STATUS_TAG_LABEL: Record<string, string> = { pending_confirmation: '待确认', confirmed: '复核通过', needs_review: '待复核' }
export const LEVEL_TYPE: Record<string, string> = { error: 'danger', review: 'warning', warning: 'warning', info: 'info' }
export const DECISION_LABEL: Record<string, string> = { confirmed: '确认通过', false_positive: '标记误报', rejected: '退回' }
export const DECISION_TYPE: Record<string, string> = { confirmed: 'success', false_positive: 'warning', rejected: 'danger' }
export const LEVEL_LABEL: Record<string, string> = { error: '阻断', review: '复核', warning: '警告', info: '提示' }
export const RISK_TYPE: Record<string, string> = { low: 'success', medium: 'warning', high: 'danger' }
export const CONCLUSION_TYPE: Record<string, string> = { PASS: 'success', REVIEW_REQUIRED: 'warning', UNDETERMINED: 'info', FAILED: 'danger' }
export const CONCLUSION_LABEL: Record<string, string> = { PASS: '未发现当前规则异常', REVIEW_REQUIRED: '需要人工复核', UNDETERMINED: '无法判定', FAILED: '审核失败' }
export const BATCH_STATUS_LABEL: Record<string, string> = { created: '待处理', reviewing: '预审中', audited: '已预审', exported: '已导出' }
export const PLANNER_LABEL: Record<string, string> = { llm: 'LLM 规划', deterministic: '确定性流程' }
export const FIELD_LABEL: Record<string, string> = {
  invoice_type: '发票类型', invoice_code: '发票代码', invoice_number: '发票号码', invoice_date: '开票日期', buyer_name: '购买方名称',
  buyer_tax_id: '购买方税号', seller_name: '销售方名称', seller_tax_id: '销售方税号', amount_excluding_tax: '金额(不含税)', tax_amount: '税额', total_amount: '价税合计'
}
export const EXPENSE_TYPES = ['餐饮', '交通', '住宿费', '会议费', '培训费', '办公费', '通讯费', '其他']

// 批次状态：存在待复核 / 已拦截的发票时不能笼统显示“已导出”
export const batchStatusText = (row: any) => {
  const n = (row.summary?.needs_review || 0) + (row.summary?.flagged || 0)
  if (row.status === 'exported' && n) return `部分导出（${n} 张待处理）`
  return BATCH_STATUS_LABEL[row.status] || row.status
}

export const TOOL_LABEL: Record<string, string> = {
  extract_invoice: '识别发票', check_duplicate: '查重', validate_invoice: '校验字段',
  validate_reimbursement: '校验报销规则', explain_findings: '生成异常说明', generate_report: '生成报告',
  retry_low_confidence: '低置信度重试'
}

export const traceText = (tool: string, raw: string) => {
  try {
    const o = JSON.parse(raw)
    const text: Record<string, () => string> = {
      extract_invoice: () => `识别 ${o.total} 张：成功 ${o.parsed}，失败 ${o.failed}，不支持 ${o.unsupported}`,
      check_duplicate: () => `检查 ${o.invoices_checked} 张：确定重复 ${o.confirmed}，疑似 ${o.suspected}`,
      validate_invoice: () => `校验 ${o.validated} 张，命中 ${o.findings} 条（含查重）`,
      validate_reimbursement: () => `校验 ${o.invoices} 张，新增命中 ${o.findings} 条`,
      explain_findings: () => `生成 ${o.explanations} 条说明：模板 ${o.template}，模型 ${o.llm}`,
      retry_low_confidence: () => `发票 #${o.invoice_id ?? '—'} · ${o.strategy || 'manual'}：${o.reason || o.status}`,
      generate_report: () => `通过 ${o.passed} 张，待复核 ${o.needs_review} 张，通过金额 ¥${o.passed_amount}`
    }
    return text[tool]?.() ?? raw
  } catch {
    return raw
  }
}

export const inputText = (tool: string, raw: string) => {
  if (!raw || raw === '{}') return ''
  try {
    const o = JSON.parse(raw)
    if (tool === 'retry_low_confidence') return `发票 #${o.invoice_id ?? '—'} · 策略 ${o.strategy ?? '自动'}`
    if (o && typeof o === 'object' && Object.keys(o).length === 1 && 'batch_id' in o) return ''
  } catch {
    /* 非 JSON 时原样展示 */
  }
  return raw
}

export const msText = (ms: number) => (ms < 1 ? '<1 ms' : `${ms} ms`)

export const summaryText = (s: string) =>
  String(s || '')
    .replace(/REVIEW_REQUIRED/g, '需要人工复核')
    .replace(/UNDETERMINED/g, '无法判定')
    .replace(/FAILED/g, '审核失败')
    .replace(/\bPASS\b/g, '通过')

export const RULE_LABEL: Record<string, string> = {
  R101: '关键字段缺失', R102: '字段置信度低或缺失', R103: '发票号码格式异常', R104: '纳税人识别号校验位异常',
  R201: '金额 + 税额 ≠ 价税合计', R202: '明细合计与金额不一致', R203: '大小写金额不一致',
  R301: '确定重复发票', R302: '疑似重复发票', R401: '开票日期晚于报销日期', R402: '超出报销时限', R403: '开票日期不在报销期间内',
  R501: '购买方抬头不一致', R502: '购买方税号不一致', R503: '单笔金额超限额', R504: '批次总额超限',
  R505: '费用类型不可报销', R506: '需填写事由说明', R507: '住宿费超标准', R508: '疑似拆票规避限额', R601: '重复上传同一文件'
}
