import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      }
    }
  },
  build: {
    outDir: '../backend/frontend/dist',
    // outDir 不在项目根内，Vite 默认不清空，旧产物会一直堆着误导人
    // （曾出现 517KB 的旧 bundle 与 146KB 的新 bundle 并存）
    emptyOutDir: true,
  }
})
