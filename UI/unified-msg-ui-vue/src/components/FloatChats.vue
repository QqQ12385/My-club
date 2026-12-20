<template>
  <!-- 独立聊天小窗层：双击会话列表里的会话弹出；切换左侧目录页也不会被遮挡 -->
  <div v-if="floatState.list.length" class="float-layer">
    <div
      v-for="w in floatState.list"
      :key="w.key"
      class="float-win"
      :style="winStyle(w)"
      @mousedown="raiseFloat(w.key)"
    >
      <div class="float-bar" title="按住拖动窗口位置" @mousedown="startDrag(w, $event)">
        <span class="float-dot" :style="{ background: dotOf(w.key) }"></span>
        <span class="float-title">{{ titleOf(w.key) }}</span>
        <span class="float-actions">
          <!-- 置顶：弹出浏览器「文档画中画」窗口，系统级始终置顶，切到飞书/钉钉/其它网页也不被遮挡 -->
          <button
            class="float-pin"
            :title="pipSupported() ? '置顶：弹出系统级置顶小窗（压过飞书/钉钉等其它窗口）' : '当前浏览器不支持置顶小窗，请用 Edge/Chrome 打开'"
            @mousedown.stop
            @click.stop="onPip(w.key)"
          >📌 置顶</button>
          <button class="float-close" title="关闭小窗" @mousedown.stop @click.stop="closeFloat(w.key)">×</button>
        </span>
      </div>

      <div class="float-body">
        <ChatPanel :contact-key="w.key" float-mode @close="closeFloat(w.key)" />
      </div>

      <!-- 鼠标拖动缩放：右边 / 下边 / 右下角 -->
      <div class="float-resize r" title="拖动调整宽度" @mousedown.stop="startResize(w, 'e', $event)"></div>
      <div class="float-resize b" title="拖动调整高度" @mousedown.stop="startResize(w, 's', $event)"></div>
      <div class="float-resize se" title="拖动调整大小" @mousedown.stop="startResize(w, 'se', $event)"></div>
    </div>
  </div>
</template>

<script setup>
import { watch } from 'vue'
import { message } from 'ant-design-vue'
import ChatPanel from './ChatPanel.vue'
import { store, messagesOfContact, convName } from '../store'
import {
  floatState, closeFloat, raiseFloat, saveFloats, findFloat, MIN_W, MIN_H,
} from '../floats'
import { openPipChat, pipSupported } from '../pip'

/* 置顶：弹出浏览器「文档画中画」窗口（系统级始终置顶，无需另起进程） */
function onPip(key) {
  if (!pipSupported()) {
    message.info('当前浏览器不支持置顶小窗，请用 Edge / Chrome 打开本页面；网页内小窗仍可使用')
    return
  }
  openPipChat(key).catch((e) => {
    message.error('打开置顶小窗失败：' + ((e && e.message) || e))
  })
}

// 会话被删除 / 清空记录后自动关掉对应小窗（消息尚未加载完时不处理，避免刷新时误关）
watch(
  () => floatState.list.map(w => [w.key, messagesOfContact(w.key).length]),
  (pairs) => {
    if (!store.messages.length) return
    pairs.forEach(([k, n]) => { if (!n && findFloat(k)) closeFloat(k) })
  },
  { immediate: true }
)

function anchorOf(key) {
  return messagesOfContact(key)[0] || null
}
function titleOf(key) {
  const m = anchorOf(key)
  return m ? convName(m) : key.split('|').slice(1).join('|') || '会话'
}
function dotOf(key) {
  const p = (anchorOf(key) && anchorOf(key).platform) || key.split('|')[0] || ''
  return `var(--dot-${p}, #8d9199)`
}
function winStyle(w) {
  return {
    left: w.x + 'px',
    top: w.y + 'px',
    width: w.w + 'px',
    height: w.h + 'px',
    // 固定窗口始终高于未固定窗口；整体控制在 antd 弹窗(1000)以下，避免挡住确认框
    zIndex: (w.pinned ? 800 : 300) + (Math.abs(w.z) % 150),
  }
}

function zoom() {
  const z = parseFloat(document.body.style.zoom || '1')
  return Number.isFinite(z) && z > 0 ? z : 1
}

function startDrag(w, e) {
  if (e.button !== 0) return
  e.preventDefault()
  const z = zoom()
  const startX = e.clientX
  const startY = e.clientY
  const ox = w.x
  const oy = w.y
  const vw = window.innerWidth || 1440
  const vh = window.innerHeight || 900
  const onMove = (ev) => {
    let nx = ox + (ev.clientX - startX) / z
    let ny = oy + (ev.clientY - startY) / z
    nx = Math.max(-w.w + 120, Math.min(nx, vw - 120))
    ny = Math.max(0, Math.min(ny, vh - 64))
    w.x = Math.round(nx)
    w.y = Math.round(ny)
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    document.body.classList.remove('float-moving')
    saveFloats()
  }
  document.body.classList.add('float-moving')
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

function startResize(w, dir, e) {
  if (e.button !== 0) return
  e.preventDefault()
  const z = zoom()
  const startX = e.clientX
  const startY = e.clientY
  const ow = w.w
  const oh = w.h
  const ox = w.x
  const oy = w.y
  const vw = window.innerWidth || 1440
  const vh = window.innerHeight || 900
  const onMove = (ev) => {
    const dx = (ev.clientX - startX) / z
    const dy = (ev.clientY - startY) / z
    if (dir.includes('e')) {
      w.w = Math.round(Math.min(vw - ox - 8, Math.max(MIN_W, ow + dx)))
    }
    if (dir.includes('s')) {
      w.h = Math.round(Math.min(vh - oy - 8, Math.max(MIN_H, oh + dy)))
    }
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    document.body.classList.remove('float-resizing')
    saveFloats()
  }
  document.body.classList.add('float-resizing')
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
</script>
