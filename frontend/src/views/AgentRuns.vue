<template>
  <el-card class="card">
    <template #header>
      <div class="panel-head">
        <div>
          <div class="panel-title">Agent 执行记录</div>
          <div class="panel-sub">每次预审的规划方式、工具调用顺序、输入输出摘要与耗时</div>
        </div>
      </div>
    </template>
    <el-table :data="runs" v-loading="loading" class="compact-table" empty-text="还没有执行记录，先在批次中发起一次预审">
      <el-table-column label="记录" width="52">
        <template #default="{ row }"><span class="mono">#{{ row.id }}</span></template>
      </el-table-column>
      <el-table-column label="任务 / 规划方式" min-width="160">
        <template #default="{ row }">
          <div class="task-text" :title="row.task_text">{{ row.task_text }}</div>
          <div class="muted sub-line">批次 #{{ row.batch_id }} · {{ PLANNER_LABEL[row.planner] || row.planner }}</div>
        </template>
      </el-table-column>
      <el-table-column label="状态 / 耗时" width="108">
        <template #default="{ row }">
          <span class="status-text"><span class="status-dot" :class="row.status"></span>{{ row.status === 'success' ? '成功' : row.status === 'failed' ? '失败' : row.status }}</span>
          <div class="muted sub-line">{{ row.steps.length }} 步 · {{ formatMs(totalMs(row)) }}</div>
        </template>
      </el-table-column>
      <el-table-column label="开始时间" width="146">
        <template #default="{ row }"><span class="muted num started">{{ formatTime(row.started_at) }}</span></template>
      </el-table-column>
      <el-table-column label="摘要" min-width="140" show-overflow-tooltip>
        <template #default="{ row }"><span>{{ summaryText(row.summary) }}</span></template>
      </el-table-column>
      <el-table-column label="操作" width="58" fixed="right">
        <template #default="{ row }"><el-button link type="primary" class="op-link" @click="open(row)">查看</el-button></template>
      </el-table-column>
    </el-table>

    <el-drawer v-model="visible" size="min(760px, 92vw)">
      <template #header>
        <div class="drawer-head">
          <div class="drawer-title">执行记录 #{{ current?.id }}</div>
          <div class="drawer-meta">
            <span>{{ PLANNER_LABEL[current?.planner] || current?.planner }}</span>
            <span v-if="current?.started_at">· {{ formatTime(current.started_at) }}</span>
          </div>
        </div>
      </template>
      <template v-if="current">
        <div class="run-summary">{{ summaryText(current.summary) }}</div>
        <div class="step-list">
          <div v-for="st in current.steps" :key="st.step" class="step-item">
            <div class="step-head">
              <span class="step-no">{{ st.step }}</span>
              <span class="step-tool">{{ TOOL_LABEL[st.tool] || st.tool }}</span>
              <span class="muted step-tool-code">{{ st.tool }}</span>
              <span class="step-status" :class="st.status">{{ st.status === 'success' ? '成功' : '失败' }}</span>
              <span class="muted num step-ms">{{ msText(st.duration_ms) }}</span>
            </div>
            <div v-if="inputText(st.tool, st.input)" class="step-line"><span>输入</span>{{ inputText(st.tool, st.input) }}</div>
            <div class="step-line"><span>输出</span>{{ traceText(st.tool, st.summary) }}</div>
            <div v-if="st.error" class="step-line err"><span>错误</span>{{ st.error }}</div>
          </div>
        </div>
      </template>
    </el-drawer>
  </el-card>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import * as api from '../api'
import { PLANNER_LABEL, TOOL_LABEL, inputText, msText, summaryText, traceText } from '../format'

const runs = ref<any[]>([])
const visible = ref(false)
const current = ref<any>(null)
const loading = ref(false)

const formatTime = (s: string) => (s || '').replace('T', ' ').slice(0, 19)
const totalMs = (r: any) => (r.steps || []).reduce((a: number, s: any) => a + (s.duration_ms || 0), 0)
const formatMs = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : msText(ms))

onMounted(async () => {
  runs.value = (await api.listRuns()) as any[]
})
const open = async (row: any) => {
  current.value = await api.getRun(row.id)
  visible.value = true
}
</script>

<style scoped>
.card { margin-bottom: 16px; }
.compact-table :deep(.cell) { padding: 0 10px; }
.task-text { color: var(--ink); font-weight: 500; line-height: 1.5; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.sub-line { font-size: 11.5px; line-height: 1.5; margin-top: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.started { font-size: 11.5px; white-space: nowrap; }
.op-link { padding: 0; }
.status-text { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: #6c736d; }
.status-dot { width: 6px; height: 6px; border-radius: 50%; background: #b9b5aa; }
.status-dot.success { background: #4e8a63; }
.status-dot.failed { background: #b4473f; }
.drawer-head { min-width: 0; }
.drawer-title { font-size: 15px; font-weight: 600; color: var(--ink); }
.drawer-meta { margin-top: 4px; font-size: 12px; color: var(--muted); display: flex; gap: 6px; flex-wrap: wrap; }
.run-summary { background: #faf9f5; border: 1px solid var(--line-soft); border-radius: 8px; padding: 12px 14px; font-size: 13px; line-height: 1.65; color: #465049; margin-bottom: 16px; }
.step-list { display: flex; flex-direction: column; gap: 10px; }
.step-item { border: 1px solid var(--line-soft); border-radius: 8px; padding: 12px 14px; background: #fff; }
.step-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.step-no { width: 20px; height: 20px; border-radius: 50%; background: #f1efe8; color: #6e756f; font-size: 11px; display: inline-flex; align-items: center; justify-content: center; }
.step-tool { font-weight: 600; font-size: 13px; color: var(--ink); }
.step-tool-code { font-family: "Cascadia Mono", Consolas, monospace; font-size: 11px; }
.step-status { font-size: 11.5px; padding: 1px 6px; border-radius: 4px; background: #eaf2ed; color: #3f7a59; }
.step-status.failed { background: #f8ecea; color: #b4473f; }
.step-ms { margin-left: auto; }
.step-line { margin-top: 8px; font-size: 12px; line-height: 1.6; color: #5c655f; white-space: pre-wrap; word-break: break-all; }
.step-line span { display: inline-block; min-width: 34px; color: #9a9f99; margin-right: 6px; }
.step-line.err { color: #b4473f; }
</style>
