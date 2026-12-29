<template>
  <el-container class="layout">
    <el-aside width="212px" class="sidebar">
      <div class="brand">
        <div class="logo">票</div>
        <div>
          <div class="title">发票报销助手</div>
          <div class="sub">报销预审工作台</div>
        </div>
      </div>
      <el-menu :default-active="active" router class="nav-menu">
        <el-menu-item index="/"><el-icon><Odometer /></el-icon><span>首页</span></el-menu-item>
        <el-menu-item index="/batches"><el-icon><FolderOpened /></el-icon><span>报销批次</span></el-menu-item>
        <el-menu-item index="/runs"><el-icon><Connection /></el-icon><span>Agent 执行记录</span></el-menu-item>
      </el-menu>
      <div class="sidebar-foot">
        <div class="mode-line">
          <span class="mode-dot" :class="{ on: health?.llm_configured }"></span>
          <span>{{ health?.llm_configured ? '大模型已接入（可选增强）' : '离线规则模式' }}</span>
        </div>
        <div class="foot-note">自动预审结果仅供参考，最终由财务人员确认。</div>
      </div>
    </el-aside>
    <el-container class="shell">
      <el-header class="header">
        <span class="page-title">{{ route.meta.title }}</span>
        <span class="notice">辅助预审 · 不替代人工审批</span>
      </el-header>
      <el-main class="main">
        <div class="main-inner"><router-view /></div>
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Connection, FolderOpened, Odometer } from '@element-plus/icons-vue'
import { getHealth } from './api'

const route = useRoute()
const active = computed(() => (route.path.startsWith('/batches/') ? '/batches' : route.path))
const health = ref<any>(null)
onMounted(async () => {
  health.value = await getHealth()
})
</script>

<style>
:root {
  --ink: #1f2a24;
  --ink-soft: #3f4a43;
  --muted: #878d87;
  --line: #e6e3da;
  --line-soft: #efede6;
  --paper: #ffffff;
  --canvas: #f5f4ef;
  --brand: #215e55;
  --brand-soft: #e9f1ee;

  --el-color-primary: #215e55;
  --el-color-primary-light-3: #558880;
  --el-color-primary-light-5: #82a9a3;
  --el-color-primary-light-7: #b0c9c5;
  --el-color-primary-light-8: #c8dbd8;
  --el-color-primary-light-9: #e4eeec;
  --el-color-primary-dark-2: #18483f;

  --el-color-success: #3f7a59;
  --el-color-success-light-3: #6f9c83;
  --el-color-success-light-5: #97b8a5;
  --el-color-success-light-7: #bfd4c8;
  --el-color-success-light-8: #d3e2d9;
  --el-color-success-light-9: #eaf2ed;
  --el-color-success-dark-2: #315f45;

  --el-color-warning: #b2761f;
  --el-color-warning-light-3: #c99655;
  --el-color-warning-light-5: #d9b487;
  --el-color-warning-light-7: #e7d1b4;
  --el-color-warning-light-8: #eee0cc;
  --el-color-warning-light-9: #f8f2e7;
  --el-color-warning-dark-2: #8d5d16;

  --el-color-danger: #b4473f;
  --el-color-danger-light-3: #c97c75;
  --el-color-danger-light-5: #d9a19c;
  --el-color-danger-light-7: #e8c4c0;
  --el-color-danger-light-8: #efd5d2;
  --el-color-danger-light-9: #f8ecea;
  --el-color-danger-dark-2: #903831;

  --el-color-info: #6b7280;
  --el-color-info-light-3: #979ca5;
  --el-color-info-light-5: #b6bac0;
  --el-color-info-light-7: #d3d5d9;
  --el-color-info-light-8: #e1e2e5;
  --el-color-info-light-9: #f1f2f3;
  --el-color-info-dark-2: #555b66;

  --el-border-radius-base: 6px;
  --el-text-color-primary: #1f2a24;
  --el-text-color-regular: #3f4a43;
  --el-border-color-lighter: #efede6;
  --el-border-color-light: #e6e3da;
}

*, *::before, *::after { box-sizing: border-box; }
html, body, #app { height: 100%; }
body {
  margin: 0;
  background: var(--canvas);
  color: var(--ink-soft);
  font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Helvetica Neue", Arial, sans-serif;
  font-size: 14px;
  -webkit-font-smoothing: antialiased;
}

.layout { height: 100vh; }
.sidebar { background: #fbfaf7; border-right: 1px solid var(--line); display: flex; flex-direction: column; }
.brand { display: flex; align-items: center; gap: 10px; padding: 22px 18px 18px; }
.logo {
  width: 34px; height: 34px; border-radius: 8px; background: var(--brand); color: #f5f0e4;
  display: flex; align-items: center; justify-content: center; font-weight: 600; font-size: 17px;
  font-family: "Songti SC", "STSong", "SimSun", serif; box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.14);
}
.title { font-weight: 600; font-size: 15px; color: var(--ink); letter-spacing: 0.01em; }
.sub { font-size: 11.5px; color: #8a8e88; margin-top: 3px; letter-spacing: 0.04em; }
.nav-menu { border-right: 0; background: transparent; padding: 6px 10px; flex: 1; }
.nav-menu .el-menu-item {
  position: relative; height: 40px; line-height: 40px; border-radius: 6px; margin: 2px 0;
  color: #5a625c; font-size: 13.5px; padding-left: 12px !important;
}
.nav-menu .el-menu-item .el-icon { font-size: 16px; margin-right: 8px; width: 16px; }
.nav-menu .el-menu-item:hover { background: #f2f0ea; color: var(--ink); }
.nav-menu .el-menu-item.is-active { background: var(--brand-soft); color: var(--brand); font-weight: 600; }
.nav-menu .el-menu-item.is-active::before {
  content: ''; position: absolute; left: 0; top: 10px; bottom: 10px; width: 3px;
  border-radius: 0 3px 3px 0; background: var(--brand);
}
.sidebar-foot { margin: 0 12px; padding: 14px 6px 18px; border-top: 1px solid var(--line-soft); }
.mode-line { display: flex; align-items: center; gap: 7px; font-size: 12px; color: #5f6660; }
.mode-dot { width: 7px; height: 7px; border-radius: 50%; background: #b9b5aa; box-shadow: 0 0 0 2px rgba(185, 181, 170, 0.18); flex: none; }
.mode-dot.on { background: #4e8a63; box-shadow: 0 0 0 2px rgba(78, 138, 99, 0.16); }
.foot-note { margin-top: 7px; font-size: 11px; line-height: 1.55; color: #9a9d96; }

.shell { min-width: 0; }
.header {
  height: 56px; background: #fff; border-bottom: 1px solid var(--line);
  display: flex; align-items: center; justify-content: space-between; padding: 0 24px;
}
.page-title { font-size: 15px; font-weight: 600; color: var(--ink); letter-spacing: 0.02em; }
.notice { font-size: 12px; color: #8a8f89; }
.main { padding: 20px 24px 32px; }
.main-inner { max-width: 1360px; margin: 0 auto; }

/* 通用文本与面板头 */
.mono { font-family: "Cascadia Mono", Consolas, "SFMono-Regular", monospace; }
.num { font-variant-numeric: tabular-nums; }
.muted { color: var(--muted); font-size: 12px; }
.panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.panel-title { font-size: 14px; font-weight: 600; color: var(--ink); }
.panel-sub { margin-top: 3px; font-size: 12px; color: var(--muted); font-weight: 400; }

/* Element Plus 统一收敛为纸面风格 */
.el-card {
  --el-card-border-color: var(--line);
  --el-card-border-radius: 10px;
  --el-card-padding: 18px 20px;
  border: 1px solid var(--line);
  background: var(--paper);
  box-shadow: 0 1px 2px rgba(31, 42, 36, 0.035);
}
.el-card__header { padding: 14px 20px; border-bottom: 1px solid var(--line-soft); color: var(--ink); }
.el-card.is-always-shadow { box-shadow: 0 1px 2px rgba(31, 42, 36, 0.035); }
.el-button { border-radius: 6px; font-weight: 500; }
.el-button--small { border-radius: 5px; }
.el-tag { border-radius: 4px; font-weight: 500; }
.el-table {
  --el-table-border-color: #edeae3;
  --el-table-header-bg-color: #faf9f5;
  --el-table-header-text-color: #7b817b;
  --el-table-text-color: #37423c;
  --el-table-row-hover-bg-color: #f6faf8;
  font-size: 13px;
}
.el-table th.el-table__cell { font-weight: 600; font-size: 12px; }
.el-table .cell { line-height: 1.55; }
.el-table__empty-text { color: #999; font-size: 13px; }
.el-tabs__item { font-size: 13.5px; color: #6b716c; font-weight: 500; }
.el-tabs__item.is-active { color: var(--brand); font-weight: 600; }
.el-tabs__active-bar { background: var(--brand); height: 2px; }
.el-tabs__nav-wrap::after { height: 1px; background: var(--line-soft); }
.el-dialog { border-radius: 10px; }
.el-dialog__header { padding-bottom: 14px; border-bottom: 1px solid var(--line-soft); margin-right: 0; }
.el-dialog__title { font-size: 15px; font-weight: 600; color: var(--ink); }
.el-drawer { --el-drawer-padding-primary: 22px; }
.el-drawer__header { padding: 16px 22px; margin-bottom: 0; border-bottom: 1px solid var(--line-soft); color: var(--ink); }
.el-drawer__body { padding: 18px 22px; }
.el-drawer__footer { padding: 14px 22px; border-top: 1px solid var(--line-soft); }
.el-empty__description p { color: var(--muted); }
</style>
