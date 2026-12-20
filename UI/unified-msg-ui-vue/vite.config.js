import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 每次构建生成唯一版本号：写进前端包 + dist/version.json。
// 页面每隔十几秒对比一次 version.json，发现后端换新包就自动刷新，
// 避免用户一直停留在旧标签页里跑旧代码（例如修复后的气泡排序不生效）。
const BUILD_ID = String(Date.now())

function uiVersionPlugin() {
  return {
    name: 'emit-ui-version',
    apply: 'build',
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'version.json',
        source: JSON.stringify({ id: BUILD_ID, builtAt: new Date().toISOString() }),
      })
    },
  }
}

// 开发时把 /api 与 /ws 代理到 FastAPI（8080），
// 这样前端用相对路径即可，既不跨域也不用改后端一行代码。
export default defineConfig({
  plugins: [vue(), uiVersionPlugin()],
  define: {
    __UI_BUILD_ID__: JSON.stringify(BUILD_ID),
  },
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
