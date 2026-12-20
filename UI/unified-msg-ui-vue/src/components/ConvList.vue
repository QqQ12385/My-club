<template>
  <div>
    <template v-if="pinned.length">
      <div class="group-title">置顶 · {{ pinned.length }} 个会话</div>
      <ConvRow v-for="it in pinned" :key="it.key" :it="it" @open="open" @float="onFloat" @toggle-read="onToggleRead" @delete="onDeleteConv" />
    </template>

    <template v-for="g in groups" :key="g.key">
      <template v-if="g.list.length">
        <div class="group-title">{{ g.name }} · {{ g.list.length }} 个会话</div>
        <ConvRow v-for="it in g.list" :key="it.key" :it="it" @open="open" @float="onFloat" @toggle-read="onToggleRead" @delete="onDeleteConv" />
      </template>
    </template>

    <!-- 搜索/筛选无结果 -->
    <div v-if="empty && (store.keyword || store.filter !== 'all' || store.statusFilter !== 'all')" class="conv-noresult">
      <SearchOutlined class="nr-ico" />
      <div class="nr-title">
        没有符合条件{{ store.keyword ? `「${store.keyword}」` : '' }}的消息
      </div>
      <div class="nr-tip">换个关键词，或把筛选条件放宽</div>
      <a-button size="small" @click="clearFilter">清除筛选</a-button>
    </div>

    <a-empty v-else-if="empty" description="还没有收到消息" style="margin-top: 48px">
      <template #description>
        <div class="nr-tip">平台收到新消息后会实时出现在这里</div>
      </template>
    </a-empty>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { SearchOutlined } from '@ant-design/icons-vue'
import {
  store, visibleMessages, openChat, messagesOfContact, markContactRead,
  deleteConversationByKey, convName,
} from '../store'
import { message, Modal } from 'ant-design-vue'
import ConvRow from './ConvRow.vue'
import { openFloatChat } from '../floats'
import { openPipChat, pipSupported } from '../pip'

// 每条会话带上该联系人的消息条数（与原版「N 条」一致）
// visibleMessages() 已按「平台+会话」去重，这里只补总数，不再逐条消息一行
function withCount(r) {
  return { ...r, count: messagesOfContact(r.key).length }
}

const pinned = computed(() => visibleMessages().pinned.map(withCount))
const rest = computed(() => visibleMessages().rest.map(withCount))
const empty = computed(() => !pinned.value.length && !rest.value.length)

const groups = computed(() => [
  { key: 'today', name: '今天', list: rest.value.filter(it => (it.m.day || 'today') === 'today') },
  { key: 'yesterday', name: '昨天', list: rest.value.filter(it => it.m.day === 'yesterday') },
  { key: 'earlier', name: '更早', list: rest.value.filter(it => it.m.day === 'earlier') },
])

function open(id) { openChat(id) }

/* 双击会话：优先弹系统级置顶窗（画中画）；浏览器不支持时回退网页内小框 */
function onFloat(row) {
  if (pipSupported()) {
    openPipChat(row.key).catch((e) => {
      message.error('打开置顶小窗失败：' + ((e && e.message) || e))
    })
    return
  }
  openFloatChat(row.key)
}

/* 会话行悬浮按钮：未读 → 标已读；已读 → 拉回未读（写库，刷新后仍然生效） */
async function onToggleRead(row) {
  const unread = !(row.unread > 0)
  const r = await markContactRead(row.key, unread)
  if (!r.ok) message.error(r.reason || '操作失败')
  else message.success(unread ? '已标为未读' : '已标为已读')
}

/* 会话行「删除」：删除整个聊天对话（确认后按会话键精确删库） */
function onDeleteConv(row) {
  const m = row.m || {}
  const name = convName(m)
  const n = Number(row.count || messagesOfContact(row.key).length || 0)
  Modal.confirm({
    title: `删除与「${name}」的聊天对话？`,
    content: `该对话下的 ${n} 条消息记录（含附件）会一并删除，且不可恢复；钉钉 / 飞书 / 微信 / 企业微信里的原始记录不受影响。`,
    okText: '删除',
    okType: 'danger',
    cancelText: '取消',
    onOk: async () => {
      const r = await deleteConversationByKey(row.key, m)
      if (r.ok) message.success(`已删除与「${name}」的聊天对话`)
      else message.error(r.reason || '删除失败')
    },
  })
}

function clearFilter() {
  store.keyword = ''
  store.filter = 'all'
  store.statusFilter = 'all'
}
</script>
