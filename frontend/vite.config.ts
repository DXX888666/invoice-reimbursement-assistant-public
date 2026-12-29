import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发：npm run dev（5173，/api 与 /health 代理到 8010）
// 构建：npm run build，产物直接输出到后端 static 目录，由 FastAPI 托管
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8010', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:8010', changeOrigin: true }
    }
  },
  build: {
    outDir: '../backend/app/static',
    emptyOutDir: true,
    // Element Plus 体积较大，拆分为独立 vendor chunk 便于浏览器缓存，并避免单文件 chunk 告警干扰构建输出
    chunkSizeWarningLimit: 1100,
    rollupOptions: {
      output: {
        manualChunks: {
          vue: ['vue', 'vue-router', 'axios'],
          element: ['element-plus', '@element-plus/icons-vue']
        }
      }
    }
  }
})
