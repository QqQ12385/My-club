<template>
  <div class="avatar">
    <span>{{ text }}</span>
    <i class="plat-dot" :style="{ background: dotColor }"></i>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { avatarText } from '../store'

const props = defineProps({ msg: { type: Object, required: true } })

const text = computed(() => avatarText(props.msg.sender))
const dotColor = computed(() => `var(--dot-${props.msg.platform}, #8d9199)`)
</script>
