import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  { path: '/', name: 'dashboard', component: () => import('../views/Dashboard.vue'), meta: { title: '首页' } },
  { path: '/batches', name: 'batches', component: () => import('../views/Batches.vue'), meta: { title: '报销批次' } },
  { path: '/batches/:id', name: 'batch', component: () => import('../views/BatchDetail.vue'), meta: { title: '预审中心' } },
  { path: '/runs', name: 'runs', component: () => import('../views/AgentRuns.vue'), meta: { title: 'Agent 执行记录' } }
]

export default createRouter({ history: createWebHistory(), routes })
