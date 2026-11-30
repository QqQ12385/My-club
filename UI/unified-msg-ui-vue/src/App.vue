<template>
  <a-config-provider :theme="antdTheme">
    <LoginView v-if="!store.loggedIn" />
    <MainView v-else />
  </a-config-provider>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { store, refreshAll, enterDemo, openChat } from './store'
import { setTheme, setFont, prefs, THEME_PRIMARY } from './prefs'
import { fetchMe, getToken } from './api'
import LoginView from './views/LoginView.vue'
import MainView from './views/MainView.vue'

onMounted(async () => {
  // ?demo=1 直接进入演示数据（后端没起时看界面用）；&open=d1 可指定打开某个会话
  const params = new URLSearchParams(location.search)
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
    return
  }
  // 已有 token 时自动登录（刷新页面不掉线）
  if (getToken()) {
    try {
      const me = await fetchMe()
      store.user = me
      store.loggedIn = true
      await refreshAll()
    } catch {
      /* token 失效，回到登录页 */
    }
  }
})

// 让 ant-design-vue 的按钮/开关/标签页跟着配色走
const antdTheme = computed(() => ({
  token: {
    colorPrimary: THEME_PRIMARY[prefs.theme] || THEME_PRIMARY.default,
    borderRadius: 8,
    fontSize: 13,
  },
}))
</script>
