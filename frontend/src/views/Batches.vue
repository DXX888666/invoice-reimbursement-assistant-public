<template>
  <div>
    <el-card class="card">
      <template #header>
        <div class="panel-head">
          <div>
            <div class="panel-title">报销批次</div>
            <div class="panel-sub">按报销事项管理票据与预审结果</div>
          </div>
          <el-button type="primary" :icon="Plus" @click="openCreate">新建批次</el-button>
        </div>
      </template>
      <el-table :data="batches" class="clickable-table compact-table" empty-text="还没有报销批次，点击右上角新建一个" @row-click="(r: any) => router.push(`/batches/${r.id}`)">
        <el-table-column label="批次" min-width="160">
          <template #default="{ row }">
            <div class="batch-name">{{ row.name }}</div>
            <div class="muted sub-line" :title="`${row.applicant || '未填申请人'} · ${row.department || '未填部门'} · ${row.applicant_category || ''}`">{{ row.applicant || '未填申请人' }} · {{ row.department || '未填部门' }} · {{ row.applicant_category || '—' }}</div>
          </template>
        </el-table-column>
        <el-table-column label="报销期间" width="108">
          <template #default="{ row }">
            <template v-if="row.period_start || row.period_end">
              <div class="num period">{{ row.period_start || '—' }}</div>
              <div class="num period">至 {{ row.period_end || '—' }}</div>
            </template>
            <span v-else class="muted">未填写</span>
          </template>
        </el-table-column>
        <el-table-column label="票据 / 价税合计" width="104" align="right">
          <template #default="{ row }">
            <div class="num amount">{{ row.total_amount ? `¥${row.total_amount}` : '—' }}</div>
            <div class="muted sub-line">{{ row.invoice_count }} 张</div>
          </template>
        </el-table-column>
        <el-table-column label="预审结论" width="118">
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
        <el-table-column label="操作" width="88" fixed="right">
          <template #default="{ row }">
            <div class="row-ops">
              <el-button link type="primary" @click.stop="router.push(`/batches/${row.id}`)">查看</el-button>
              <el-button link type="danger" @click.stop="remove(row)">删除</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="visible" title="新建报销批次" width="560px">
      <el-alert
        class="privacy-tip"
        type="warning"
        :closable="false"
        show-icon
        title="隐私提示"
        description="接入外部大模型时，发票原图、OCR 文本及异常说明会发送至模型服务商用于识别与润色；课程演示或真实票据请先脱敏，仅使用样例或已获授权的票据。"
      />
      <el-form :model="form" label-width="100px">
        <el-form-item label="批次名称"><el-input v-model="form.name" placeholder="如：2026 年春季出行费用报销" /></el-form-item>
        <el-row :gutter="12">
          <el-col :span="12"><el-form-item label="申请人"><el-input v-model="form.applicant" placeholder="报销人姓名" /></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="部门"><el-input v-model="form.department" placeholder="所在部门" /></el-form-item></el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12">
            <el-form-item label="人员类别">
              <el-select v-model="form.applicant_category"><el-option value="教师" /><el-option value="其他人员" /></el-select>
            </el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="报销日期"><el-date-picker v-model="form.claim_date" type="date" value-format="YYYY-MM-DD" placeholder="默认审核当天" style="width:100%" /></el-form-item>
          </el-col>
        </el-row>
        <el-row :gutter="12">
          <el-col :span="12"><el-form-item label="报销期间起"><el-date-picker v-model="form.period_start" type="date" value-format="YYYY-MM-DD" style="width:100%" /></el-form-item></el-col>
          <el-col :span="12"><el-form-item label="报销期间止"><el-date-picker v-model="form.period_end" type="date" value-format="YYYY-MM-DD" style="width:100%" /></el-form-item></el-col>
        </el-row>
        <el-form-item label="报销主体"><el-input v-model="form.reimbursing_entity" placeholder="留空使用规则配置中的默认主体" /></el-form-item>
        <el-form-item label="事由说明"><el-input v-model="form.note" type="textarea" :rows="2" placeholder="餐饮费等需填写事由说明" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="visible = false">取消</el-button>
        <el-button type="primary" @click="submit">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import { createBatch, deleteBatch, listBatches } from '../api'
import { CONCLUSION_LABEL, CONCLUSION_TYPE, batchStatusText } from '../format'

const router = useRouter()
const batches = ref<any[]>([])
const visible = ref(false)
const emptyForm = () => ({ name: '', applicant: '', department: '', applicant_category: '其他人员', period_start: '', period_end: '', claim_date: '', reimbursing_entity: '', note: '' })
const form = ref<any>(emptyForm())

const load = async () => (batches.value = (await listBatches()) as any[])
const openCreate = () => {
  form.value = emptyForm()
  visible.value = true
}
const submit = async () => {
  if (!form.value.name || !form.value.name.trim()) return ElMessage.warning('请填写批次名称')
  const b: any = await createBatch(form.value)
  visible.value = false
  router.push(`/batches/${b.id}`)
}
const remove = async (row: any) => {
  await ElMessageBox.confirm(`删除批次「${row.name}」及其全部发票记录？`, '确认删除', { type: 'warning' })
  await deleteBatch(row.id)
  load()
}
onMounted(load)
</script>

<style scoped>
.card { margin-bottom: 16px; }
.privacy-tip { margin-bottom: 14px; }
.clickable-table :deep(.el-table__row) { cursor: pointer; }
.compact-table :deep(.cell) { padding: 0 10px; }
.batch-name { font-weight: 550; color: var(--ink); line-height: 1.5; }
.sub-line { font-size: 11.5px; line-height: 1.5; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.period { font-size: 12px; line-height: 1.55; color: #5c655f; white-space: nowrap; }
.amount { font-weight: 550; color: var(--ink); line-height: 1.5; white-space: nowrap; }
.row-ops { display: flex; align-items: center; gap: 8px; white-space: nowrap; }
.row-ops :deep(.el-button) { padding: 0; margin-left: 0; font-size: 12.5px; }
.status-text { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: #6c736d; }
.status-dot { width: 6px; height: 6px; border-radius: 50%; background: #b9b5aa; }
.status-dot.reviewing { background: #c28a3c; }
.status-dot.audited { background: #3f7a59; }
.status-dot.exported { background: #215e55; }
</style>
