<template>
  <div class="avatar" :class="{ 'has-img': !!pic }">
    <img v-if="pic" class="avatar-img" :src="pic" alt="" />
    <span v-else>{{ text }}</span>
    <i class="plat-dot" :style="{ background: dotColor }"></i>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { avatarText, convName } from '../store'
import { avatarOf } from '../avatars'

const props = defineProps({
  msg: { type: Object, required: true },
  // 会话头像用会话名（群名）；气泡头像不传，仍用发言人
  name: { type: String, default: '' },
})

const displayName = computed(() => props.name || props.msg.sender || convName(props.msg))
const pic = computed(() => avatarOf(displayName.value, props.msg.platform))
const text = computed(() => avatarText(displayName.value))
const dotColor = computed(() => `var(--dot-${props.msg.platform}, #8d9199)`)
</script>
