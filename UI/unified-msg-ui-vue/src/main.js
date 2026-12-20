import { createApp } from 'vue'
import Antd from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import './style.css'
import App from './App.vue'
import { applyPrefs, loadBg } from './prefs'
import { loadCustomStickers } from './stickers'

applyPrefs()          // 进页面先套用上次的字号 / 配色
loadBg()              // 聊天背景（图片存 IndexedDB）
loadCustomStickers()  // 自定义表情包

createApp(App).use(Antd).mount('#app')

/* ---------- 前端版本自检：避免旧标签页一直跑旧代码 ----------
   构建时 vite 会把 BUILD_ID 写进本包，并额外输出 dist/version.json。
   页面打开后定时（以及切回标签页时）拉 version.json，版本不一致说明后端
   已经换了新前端包，自动刷新页面。正在输入时不打断，失焦后再刷新。 */
const UI_BUILD_ID = typeof __UI_BUILD_ID__ !== 'undefined' ? String(__UI_BUILD_ID__) : ''

function isTyping() {
  const el = document.activeElement
  if (!el) return false
  const tag = el.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || !!el.isContentEditable
}

let checking = false
let reloading = false

async function checkUiVersion(force) {
  if (!UI_BUILD_ID || checking || reloading) return
  checking = true
  try {
    const r = await fetch('./version.json?t=' + Date.now(), { cache: 'no-store' })
    if (!r.ok) return
    const v = await r.json()
    if (v && v.id && String(v.id) !== UI_BUILD_ID) {
      if (!force && isTyping()) {
        setTimeout(() => checkUiVersion(false), 8000)
        return
      }
      reloading = true
      location.reload()
    }
  } catch { /* 后端重启中 / 离线时忽略，下次再查 */ } finally {
    checking = false
  }
}

if (UI_BUILD_ID) {
  setInterval(() => checkUiVersion(false), 15000)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') checkUiVersion(true)
  })
  window.addEventListener('focus', () => checkUiVersion(true))
}
