<template>
  <div class="popup-root">
    <!-- 桌面置顶小窗（pywebview 壳加载本页）：只放一条会话，不渲染主界面导航 -->
    <div class="popup-bar">
      <span class="popup-pin" title="由桌面壳设置系统级置顶，可压在飞书/钉钉等窗口之上">📌 桌面置顶</span>
      <select class="popup-select" :value="currentKey" @change="onPick($event.target.value)">
        <option v-for="c in conversations" :key="c.key" :value="c.key">
          {{ platformName(c.platform) }} · {{ c.name }}
        </option>
      </select>
      <button class="popup-btn" title="刷新当前会话" @click="reload">⟳</button>
      <button class="popup-btn" title="关闭小窗" @click="closeWin">×</button>
    </div>
    <div v-if="!store.loggedIn" class="popup-tip">正在连接后端…</div>
    <ChatPanel
      v-else-if="currentKey"
      :contact-key="currentKey"
      float-mode
      @close="closeWin"
    />
    <div v-else class="popup-tip">暂无会话，请先在主页面收发一条消息</div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ChatPanel from '../components/ChatPanel.vue'
import { connectWS } from '../api'
import {
  store, contactKeyOf, messagesOfContact, convName, platformName,
  refreshAll, refreshThread, ensureThread, applyRecall, belongsToCurrentUser,
} from '../store'

const params = new URLSearchParams(location.search)
const initialKey = params.get('key') || ''
const currentKey = ref('')

/* 会话下拉：按 store.messages（最新在前）去重，得到每个会话一条 */
const conversations = computed(() => {
  const map = new Map()
  store.messages.forEach(m => {
    const key = contactKeyOf(m)
    if (!key || map.has(key)) return
    map.set(key, { key, name: convName(m), platform: m.platform })
  })
  return Array.from(map.values())
})

function openByKey(key) {
  if (!key) return
  const msgs = messagesOfContact(key)
  if (!msgs.length) return
  currentKey.value = key
  store.currentContactKey = key
  store.currentId = msgs[0].id
  msgs.forEach(m => ensureThread(m.id))
}

function onPick(key) { openByKey(key) }

async function reload() {
  await refreshAll().catch(() => {})
  const key = currentKey.value || initialKey || (conversations.value[0] && conversations.value[0].key)
  if (key) {
    await Promise.all(messagesOfContact(key).map(m => refreshThread(m.id))).catch(() => {})
    openByKey(key)
  }
}

function closeWin() {
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.close) {
      window.pywebview.api.close()
      return
    }
  } catch { /* ignore */ }
  // 浏览器画中画置顶窗：页面在同源 iframe 里，由父页面关闭置顶窗口
  try {
    if (window.parent && window.parent !== window) {
      window.parent.postMessage({ type: 'umc-pip-close' }, location.origin)
      return
    }
  } catch { /* ignore */ }
  window.close()
}

/* 消息加载完 / 当前会话被删后，自动选一个会话 */
watch(
  () => [store.loggedIn, store.messages.length],
  () => {
    if (!store.loggedIn || !store.messages.length) return
    if (currentKey.value && messagesOfContact(currentKey.value).length) return
    const preferred = initialKey && messagesOfContact(initialKey).length
      ? initialKey
      : (conversations.value[0] && conversations.value[0].key)
    if (preferred) openByKey(preferred)
  },
  { immediate: true }
)

let socket = null
onMounted(() => {
  if (store.demo) return
  socket = connectWS((payload) => {
    if (!payload || !payload.type) return
    if (payload.type === 'new_message' && payload.data) {
      const msg = payload.data
      if (!belongsToCurrentUser(msg)) return
      if (!store.messages.some(m => m.id === msg.id)) {
        store.messages.unshift({ ...msg, _ws: true, unread: msg.unread !== false })
        ensureThread(msg.id)
      }
    } else if (payload.type === 'thread_update' && payload.data && payload.data.id) {
      refreshThread(payload.data.id)
    } else if (payload.type === 'msg_updated' && payload.data) {
      const m = store.messages.find(x => x.id === payload.data.id)
      if (m && payload.data.type) m.type = payload.data.type
    } else if (payload.type === 'status_update' && payload.data) {
      const m = store.messages.find(x => x.id === payload.data.id)
      if (m) m.status = payload.data.status
    } else if (payload.type === 'msg_recalled' && payload.data && payload.data.id) {
      applyRecall(payload.data.id)
      refreshThread(payload.data.id).catch(() => {})
    }
  }, () => {}, () => { refreshAll().catch(() => {}) })
})

onBeforeUnmount(() => { try { socket && socket.close() } catch { /* ignore */ } })
</script>

<style scoped>
.popup-root {
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg);
}
.popup-root :deep(.chat-pane) { min-height: 0; }
.popup-bar {
  height: 34px; flex-shrink: 0; display: flex; align-items: center; gap: 6px;
  padding: 0 8px; background: #fff7e6; border-bottom: 1px solid #f0d9a8;
  font-size: 12px; color: #7a5a17;
}
.popup-pin { flex-shrink: 0; font-weight: 600; white-space: nowrap; }
.popup-select {
  flex: 1; min-width: 0; height: 24px; border: 1px solid #e5c98f; border-radius: 6px;
  background: #fff; color: #5f4410; font-size: 12px; padding: 0 4px;
}
.popup-btn {
  width: 24px; height: 24px; flex-shrink: 0; border: 1px solid #e5c98f; border-radius: 6px;
  background: #fff; color: #7a5a17; cursor: pointer; line-height: 1;
}
.popup-btn:hover { background: #ffedcc; }
.popup-tip { flex: 1; display: flex; align-items: center; justify-content: center; color: var(--text-3); font-size: 13px; }
</style>
