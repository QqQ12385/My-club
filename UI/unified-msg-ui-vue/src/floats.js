/* 独立聊天小窗（浮窗）：双击会话弹出，可拖动、缩放、固定置顶。
   状态存 localStorage，刷新后保留；坐标/大小均为浏览器视口坐标。 */
import { reactive } from 'vue'
import { messagesOfContact, ensureThread, store } from './store'

const KEY = 'umc_floats_vue'
const MIN_W = 340
const MIN_H = 380

function clampPos(w) {
  const vw = window.innerWidth || 1440
  const vh = window.innerHeight || 900
  w.w = Math.max(MIN_W, Math.min(Number(w.w) || 430, Math.max(MIN_W, vw - 40)))
  w.h = Math.max(MIN_H, Math.min(Number(w.h) || 620, Math.max(MIN_H, vh - 40)))
  w.x = Math.max(-w.w + 120, Math.min(Number(w.x) || 0, vw - 120))
  w.y = Math.max(0, Math.min(Number(w.y) || 0, vh - 60))
  return w
}

function load() {
  try {
    const arr = JSON.parse(localStorage.getItem(KEY) || '[]')
    if (!Array.isArray(arr)) return []
    return arr.filter(w => w && w.key).map((w, i) => clampPos({
      key: String(w.key),
      x: Number(w.x) || 60 + i * 26,
      y: Number(w.y) || 80 + i * 22,
      w: Number(w.w) || 430,
      h: Number(w.h) || 620,
      pinned: !!w.pinned,
      z: Number(w.z) || 900 + i,
    }))
  } catch {
    return []
  }
}

export const floatState = reactive({ list: load(), pipKey: '' })

/* 当前被弹出到「浏览器置顶小窗」的会话 key：对应的网页内小窗先隐藏，
   置顶窗关闭后自动恢复显示（位置/大小都保留）。 */
export function setPipKey(key) {
  floatState.pipKey = key || ''
}

let zTop = floatState.list.reduce((m, w) => Math.max(m, w.z || 900), 900)

function nextZ() {
  zTop += 1
  return zTop
}

export function saveFloats() {
  try {
    localStorage.setItem(KEY, JSON.stringify(floatState.list.map(({ key, x, y, w, h, pinned, z }) => (
      { key, x, y, w, h, pinned, z }
    ))))
  } catch { /* ignore */ }
}

export function findFloat(key) {
  return floatState.list.find(w => w.key === key) || null
}

/** 打开独立聊天小窗；已打开则置顶（可同时传 pin=true 直接固定） */
export async function openFloatChat(key, opts = {}) {
  if (!key) return
  const exist = findFloat(key)
  if (exist) {
    exist.z = nextZ()
    if (opts.pin) exist.pinned = true
    saveFloats()
    try { await Promise.all(messagesOfContact(key).map(m => ensureThread(m.id))) } catch { /* ignore */ }
    return
  }
  const vw = window.innerWidth || 1440
  const vh = window.innerHeight || 900
  const w = 430
  const h = Math.min(640, Math.max(MIN_H, vh - 150))
  // 从右下往左上依次错开，避免多个小窗完全重叠
  const n = floatState.list.length
  const x = Math.max(12, vw - w - 36 - (n % 6) * 28)
  const y = Math.max(10, Math.min(96 + (n % 6) * 24, vh - 140))
  const item = clampPos({
    key, x, y, w, h, pinned: !!opts.pin, z: nextZ(),
  })
  floatState.list.push(item)
  saveFloats()
  if (!store.demo) {
    try { await Promise.all(messagesOfContact(key).map(m => ensureThread(m.id))) } catch { /* ignore */ }
  }
}

export function closeFloat(key) {
  const i = floatState.list.findIndex(w => w.key === key)
  if (i >= 0) floatState.list.splice(i, 1)
  saveFloats()
}

export function toggleFloatPin(key) {
  const w = findFloat(key)
  if (!w) return
  w.pinned = !w.pinned
  if (w.pinned) w.z = nextZ()
  saveFloats()
}

export function raiseFloat(key) {
  const w = findFloat(key)
  if (!w) return
  w.z = nextZ()
  saveFloats()
}

export { MIN_W, MIN_H }
