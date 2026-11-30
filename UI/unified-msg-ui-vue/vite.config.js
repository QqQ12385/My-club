import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发时把 /api 与 /ws 代理到 FastAPI（8080），
// 这样前端用相对路径即可，既不跨域也不用改后端一行代码。
export default defineConfig({
  plugins: [vue()],
  base: './',
  build: {
    // 关闭自动清空：某些环境（沙箱/安全软件）会拦截删除操作导致构建失败。
    // 正常环境想彻底清干净，手动删掉 dist 再 build 即可。
    emptyOutDir: false,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8080', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8080', ws: true },
    },
  },
  preview: {
    port: 4173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8080', changeOrigin: true },
      '/ws': { target: 'ws://127.0.0.1:8080', ws: true },
    },
  },
})
