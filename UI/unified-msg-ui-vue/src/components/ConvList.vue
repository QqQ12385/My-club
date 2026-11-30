<template>
  <div>
    <template v-if="pinned.length">
      <div class="group-title">置顶 · {{ pinned.length }} 个会话</div>
      <ConvRow v-for="it in pinned" :key="it.m.id" :it="it" @open="open" />
    </template>

    <template v-for="g in groups" :key="g.key">
      <template v-if="g.list.length">
        <div class="group-title">{{ g.name }} · {{ g.list.length }} 个会话</div>
        <ConvRow v-for="it in g.list" :key="it.m.id" :it="it" @open="open" />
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
  store, visibleMessages, openChat, messagesOfContact, contactKeyOf,
} from '../store'
import ConvRow from './ConvRow.vue'

// 每条会话带上该联系人的消息条数（与原版「N 条」一致）
function withCount(m) {
  const key = contactKeyOf(m)
  return { m, count: messagesOfContact(key).length }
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

function clearFilter() {
  store.keyword = ''
  store.filter = 'all'
  store.statusFilter = 'all'
}
</script>
