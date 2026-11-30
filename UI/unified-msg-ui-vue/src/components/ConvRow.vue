<template>
  <div
    class="conv-item"
    :class="{ active: it.m.id === store.currentId, unread: it.m.unread, fresh: store.freshId === it.m.id }"
    @click="$emit('open', it.m.id)"
  >
    <ConvAvatar :msg="it.m" />

    <div class="conv-main">
      <div class="conv-top">
        <span class="conv-name">{{ it.m.sender }}</span>
        <PushpinFilled v-if="it.m.pinned" class="conv-flag" title="已置顶" />
        <BellOutlined v-if="it.m.muted" class="conv-flag muted" title="免打扰" />
        <span v-if="it.m.unread" class="conv-unread" title="未读"></span>
        <span class="conv-time">{{ it.m.time }}</span>
      </div>

      <div class="conv-bot">
        <span class="conv-preview">{{ it.m.content }}</span>
        <span v-if="it.count > 1" class="conv-cnt">{{ it.count }} 条</span>
        <span class="badge-status" :class="it.m.status">{{ statusText(it.m.status) }}</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { PushpinFilled, BellOutlined } from '@ant-design/icons-vue'
import { store, STATUS_TEXT } from '../store'
import ConvAvatar from './ConvAvatar.vue'

defineProps({
  it: { type: Object, required: true },
})
defineEmits(['open'])

function statusText(s) {
  return STATUS_TEXT[s] || s
}
</script>
