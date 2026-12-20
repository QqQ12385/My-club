<template>
  <aside
    class="sidebar"
    :class="{ collapsed: store.sideCollapsed }"
    :style="store.sideCollapsed ? null : { width: width + 'px' }"
  >
    <div class="side-head">
      <span v-if="!store.sideCollapsed" class="side-caption">筛选</span>
      <button
        class="side-toggle"
        :title="store.sideCollapsed ? '展开筛选' : '收起筛选'"
        @click="store.sideCollapsed = !store.sideCollapsed"
      >{{ store.sideCollapsed ? '›' : '‹' }}</button>
    </div>

    <div class="side-block">
      <div class="side-title">平台</div>
      <div class="chips">
        <div
          v-for="p in platformList"
          :key="p.key"
          class="chip"
          :class="{ active: store.filter === p.key }"
          @click="store.filter = p.key"
        >
          {{ p.name }}<span class="n">{{ p.count }}</span>
        </div>
      </div>
    </div>

    <div class="and-hint"><span></span>且<span></span></div>

    <div class="side-block">
      <div class="side-title">状态</div>
      <div class="chips">
        <div
          v-for="s in statusList"
          :key="s.key"
          class="chip"
          :class="{ active: store.statusFilter === s.key }"
          @click="store.statusFilter = s.key"
        >
          {{ s.name }}<span class="n">{{ s.count }}</span>
        </div>
      </div>
    </div>

    <div class="side-block" style="margin-top: auto">
      <div class="side-title" style="margin-bottom: 8px">全局统计</div>
      <div class="stat-card">
        <div class="stat-row stat-row-lead">
          <span>未读消息</span>
          <b>{{ unread }}</b>
        </div>
        <div class="dist-bar">
          <i
            v-for="d in dist"
            :key="d.key"
            :style="{ width: d.pct + '%', background: d.color }"
          ></i>
        </div>
        <div class="stat-sub">飞书 {{ byPlat.feishu }} · 微信 {{ byPlat.wechat }} · 钉钉 {{ byPlat.dingtalk }}</div>

        <div class="stat-row" style="margin-top: 8px">
          <span>待办事项</span><b>{{ todoOpen }}</b>
        </div>
        <div class="stat-row">
          <span>已回复</span><b>{{ replied }}</b>
        </div>
        <div class="stat-row">
          <span>接入平台</span>
          <b>{{ connectedApps }}/{{ store.apps.length }}</b>
        </div>
      </div>
    </div>
  </aside>
</template>

<script setup>
import { computed } from 'vue'
import {
  store, PLATFORMS, matchMessage, todoList, unreadCount, repliedCount, isAlertUnread,
} from '../store'

const props = defineProps({
  width: { type: Number, default: 236 },
})
const width = computed(() => props.width)

const wsLabel = computed(() => {
  if (store.wsState === 'connected') return '已连接后端 · 实时刷新'
  if (store.wsState === 'demo') return '演示模式 · 本地数据'
  return '连接中…'
})

const platformList = computed(() =>
  [{ key: 'all', name: '全部' }, ...Object.keys(PLATFORMS).filter(k => k !== 'all')
    .map(k => ({ key: k, name: PLATFORMS[k].name }))]
    .map(p => ({
      ...p,
      count: store.messages.filter(m =>
        (p.key === 'all' || m.platform === p.key) && matchMessage(m)).length,
    }))
)

const statusList = computed(() => [
  { key: 'all', name: '全部' },
  { key: 'unread', name: '未读' },
  // 已读 / 未读是一对，标了已读还能一键拉回来（后端 unread 字段双向可写）
  { key: 'read', name: '已读' },
  { key: 'pending', name: '待回复' },
  { key: 'done', name: '已回复' },
].map(s => ({
  ...s,
  count: store.messages.filter(m => {
    if (store.filter !== 'all' && m.platform !== store.filter) return false
    if (store.keyword) {
      const k = store.keyword.toLowerCase()
      if (!(m.sender || '').toLowerCase().includes(k) && !(m.content || '').toLowerCase().includes(k)) return false
    }
    if (s.key === 'unread') return m.unread
    if (s.key === 'read') return !m.unread
    if (s.key === 'pending') return m.status === 'received' || m.status === 'processing'
    if (s.key === 'done') return m.status === 'replied' || m.status === 'synced'
    return true
  }).length,
})))

const unread = computed(() => unreadCount())
const replied = computed(() => repliedCount())
const todoOpen = computed(() => todoList().filter(t => !t.done).length)
const connectedApps = computed(() => store.apps.filter(a => a.connected).length)

const byPlat = computed(() => {
  const out = { feishu: 0, wechat: 0, dingtalk: 0, wecom: 0 }
  store.messages.filter(isAlertUnread).forEach(m => {
    if (out[m.platform] !== undefined) out[m.platform] += 1
  })
  return out
})

const dist = computed(() => {
  const total = Object.values(byPlat.value).reduce((a, b) => a + b, 0) || 1
  return [
    { key: 'feishu', color: 'var(--dot-feishu)', pct: (byPlat.value.feishu / total) * 100 },
    { key: 'wechat', color: 'var(--dot-wechat)', pct: (byPlat.value.wechat / total) * 100 },
    { key: 'wecom', color: 'var(--dot-wecom)', pct: (byPlat.value.wecom / total) * 100 },
    { key: 'dingtalk', color: 'var(--dot-dingtalk)', pct: (byPlat.value.dingtalk / total) * 100 },
  ]
})
</script>
