<template>
  <div
    class="conv-item"
    :class="{ active: it.key === store.currentContactKey, unread: it.unread > 0, fresh: store.freshId === it.m.id }"
    title="单击打开会话 · 双击弹出置顶小窗"
    @click="$emit('open', it.m.id)"
    @dblclick="$emit('float', it)"
  >
    <ConvAvatar :msg="it.m" :name="convName(it.m)" />

    <div class="conv-main">
      <div class="conv-top">
        <span class="conv-name">{{ convName(it.m) }}</span>
        <PushpinFilled v-if="it.pinned" class="conv-flag" title="已置顶" />
        <BellOutlined v-if="it.muted" class="conv-flag muted" title="免打扰" />
        <span class="conv-time">{{ it.m.time }}</span>
        <!-- 悬浮才出现：一键把整个会话标已读 / 拉回未读（@click.stop 不触发打开会话） -->
        <button
          class="conv-act"
          :title="it.unread > 0 ? '标为已读' : '标为未读'"
          @click.stop="$emit('toggle-read', it)"
        >{{ it.unread > 0 ? '已读' : '未读' }}</button>
        <button
          class="conv-act danger"
          title="删除该聊天对话"
          @click.stop="$emit('delete', it)"
        >删除</button>
      </div>

      <div class="conv-bot">
        <span class="conv-preview" :title="previewText">{{ previewText }}</span>
        <span class="lv-tag" :class="lv.key" :title="lv.why">{{ lv.text }}</span>
        <span v-if="it.count > 1" class="conv-cnt">{{ it.count }} 条</span>
        <span class="st-badge" :class="st.key" :title="rawTitle">{{ st.text }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { PushpinFilled, BellOutlined } from '@ant-design/icons-vue'
import { store, levelOf, displayStatus, STATUS_TEXT, convName } from '../store'
import { wxEmoji } from '../wxEmoji'
import ConvAvatar from './ConvAvatar.vue'

const props = defineProps({
  it: { type: Object, required: true },
})
defineEmits(['open', 'toggle-read', 'delete', 'float'])

const lv = computed(() => levelOf(props.it.m))
// 会话级未读优先：只要还有未读，就显示「未读」，不因为最新一条已回复而变「已回复」
const st = computed(() => (props.it.unread > 0
  ? { key: 'unread', text: '未读' }
  : displayStatus(props.it.m)))
// 悬停显示后端原始状态，方便排查，不占视觉
const rawTitle = computed(() => `后端状态：${STATUS_TEXT[props.it.m.status] || props.it.m.status}`)

// 群聊预览带上发言人，避免「名称对不上」：列表里只看到一句没头没尾的话
const previewText = computed(() => {
  const m = props.it.m || {}
  const body = wxEmoji(m.content || '')
  if ((m.chatType || m.chat_type) === 'group') {
    const s = (m.sender || '').trim()
    if (s && s !== m.chat) return `${s}：${body}`
  }
  return body
})
</script>
