<template>
  <a-config-provider :theme="antdTheme">
    <PopupChat v-if="popupMode" />
    <LoginView v-else-if="!store.loggedIn" />
    <MainView v-else />
  </a-config-provider>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { store, refreshAll, enterDemo, openChat, openContactChat } from './store'
import { setTheme, setFont, setBgPreset, setCustomColor, prefs, THEME_PRIMARY, clampedPrimary } from './prefs'
import { fetchMe, getToken, setToken } from './api'
import LoginView from './views/LoginView.vue'
import MainView from './views/MainView.vue'
import PopupChat from './views/PopupChat.vue'

// 桌面置顶小窗模式：由 desktop_float.py 启动，带 ?popup=1&token=...&key=...
const popupMode = ref(false)

onMounted(async () => {
  const params = new URLSearchParams(location.search)
  // 桌面置顶小窗：用启动器换来的 token 自动登录，只渲染单会话小窗
  if (params.get('popup') === '1') {
    popupMode.value = true
    const tk = params.get('token')
    if (tk) setToken(tk)
    // 地址栏里不保留 token
    try {
      const clean = new URLSearchParams()
      clean.set('popup', '1')
      const k = params.get('key')
      if (k) clean.set('key', k)
      history.replaceState(null, '', location.pathname + '?' + clean.toString())
    } catch { /* ignore */ }
    if (getToken()) {
      try {
        const me = await fetchMe()
        store.user = me
        store.loggedIn = true
        await refreshAll()
      } catch (e) {
        if (e && e.status === 401) {
          setToken('')
          popupMode.value = false
        }
      }
    } else {
      popupMode.value = false
    }
    return
  }
  // ?demo=1 直接进入演示数据（后端没起时看界面用）；&open=d1 可指定打开某个会话
  if (params.get('demo') === '1') {
    enterDemo()
    const openId = params.get('open')
    if (openId) openChat(openId)
    const tab = params.get('tab')
    if (tab) store.tab = tab
    const view = params.get('view')
    if (view) store.page = view
    const page = params.get('page')
    if (page) store.page = page
    if (params.get('nav') === '0') store.navCollapsed = true
    if (params.get('side') === '0') store.sideCollapsed = true
    // 演示/截图用：&theme=caramel&font=l
    const th = params.get('theme')
    if (th) setTheme(th)
    const fs = params.get('font')
    if (fs) setFont(fs)
    const kw = params.get('kw')
    if (kw) store.keyword = kw
    // &chatbg=paper|cream|mist|sage|rose|grid 直接套用聊天背景（截图/演示用）
    const cb = params.get('chatbg')
    if (cb) setBgPreset(cb)
    // &primary=00ff88 预览自定义主色（会被限幅，不会出现荧光色）
    const pc = params.get('primary')
    if (pc) setCustomColor(pc.startsWith('#') ? pc : '#' + pc)
    // &contact=1 直接打开第 N 个联系人的会话（截图/演示用）
    const ct = params.get('contact')
    if (ct) {
      const c = store.contacts[Number(ct) - 1]
      if (c) openContactChat(c)
    }
    return
  }
  // 已有 token 时自动登录（刷新页面不掉线）
  if (getToken()) {
    try {
      const me = await fetchMe()
      store.user = me
      store.loggedIn = true
      await refreshAll()
    } catch (e) {
      // token 失效（后端重启前签发/已登出）：清掉本地 token，回到登录页重新登录
      if (e && e.status === 401) setToken('')
    }
  }
})

// 让 ant-design-vue 的按钮/开关/标签页跟着配色走（自定义主色时也同步）
const antdTheme = computed(() => ({
  token: {
    colorPrimary: prefs.theme === 'custom'
      ? clampedPrimary(prefs.custom)
      : (THEME_PRIMARY[prefs.theme] || THEME_PRIMARY.default),
    borderRadius: 8,
    fontSize: 13,
  },
}))
</script>
