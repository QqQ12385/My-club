/* 个性化偏好：字号 / 配色（含自定义主色） / 聊天背景
   全部存本地，刷新保留；图片类存 IndexedDB，不占 localStorage */
import { reactive } from 'vue'
import { idbGet, idbSet } from './idb'

const KEY = 'umc_prefs_vue'
const BG_KEY = 'umc_chatbg_vue'

export const FONT_STEPS = [
  { key: 's', name: '小', zoom: 0.92 },
  { key: 'm', name: '标准', zoom: 1 },
  { key: 'l', name: '大', zoom: 1.08 },
  { key: 'xl', name: '特大', zoom: 1.16 },
]

// 10 套预设：都是浅色底，避免刺眼；值为 [主色, 背景色]
export const THEMES = [
  { key: 'default', name: '墨红', colors: ['#a3483f', '#fafafa'] },
  { key: 'caramel', name: '奶油焦糖', colors: ['#c8845a', '#faf6f0'] },
  { key: 'gold', name: '暖金', colors: ['#b0812f', '#fdfaf2'] },
  { key: 'mist', name: '雾蓝', colors: ['#5c7fa3', '#f8fafc'] },
  { key: 'sage', name: '豆绿', colors: ['#63826c', '#f8faf8'] },
  { key: 'lilac', name: '藕紫', colors: ['#8a6a92', '#faf8fb'] },
  { key: 'rose', name: '藕粉', colors: ['#b2707f', '#fdf8f9'] },
  { key: 'celadon', name: '青瓷', colors: ['#56807f', '#f8fbfb'] },
  { key: 'slate', name: '石蓝', colors: ['#5f7089', '#f8f9fb'] },
  { key: 'forest', name: '墨绿', colors: ['#4d6b52', '#f7faf8'] },
]

// 各配色的主色（供 ant-design-vue 组件同步）
export const THEME_PRIMARY = {
  default: '#a3483f',
  caramel: '#c8845a',
  gold: '#b0812f',
  mist: '#5c7fa3',
  sage: '#63826c',
  lilac: '#8a6a92',
  rose: '#b2707f',
  celadon: '#56807f',
  slate: '#5f7089',
  forest: '#4d6b52',
}

// 聊天背景预设（纯 CSS 渐变，不依赖图片资源）
export const BG_PRESETS = [
  { id: 'paper', name: '暖纸' },
  { id: 'cream', name: '奶油' },
  { id: 'mist', name: '雾蓝' },
  { id: 'sage', name: '青绿' },
  { id: 'rose', name: '藕粉' },
  { id: 'grid', name: '格纸' },
]

/* ---------- 色彩换算 ---------- */
export function hexToRgb(hex) {
  let h = (hex || '').replace('#', '').trim()
  if (h.length === 3) h = h.split('').map(c => c + c).join('')
  const n = parseInt(h, 16)
  if (Number.isNaN(n)) return { r: 163, g: 72, b: 63 }
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 }
}

export function rgbToHsl({ r, g, b }) {
  const R = r / 255, G = g / 255, B = b / 255
  const max = Math.max(R, G, B), min = Math.min(R, G, B)
  const l = (max + min) / 2
  let h = 0, s = 0
  if (max !== min) {
    const d = max - min
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
    if (max === R) h = ((G - B) / d + (G < B ? 6 : 0)) / 6
    else if (max === G) h = ((B - R) / d + 2) / 6
    else h = ((R - G) / d + 4) / 6
  }
  return { h: h * 360, s, l }
}

const hsl = (h, s, l) =>
  `hsl(${Math.round(h)} ${Math.round(Math.max(0, Math.min(1, s)) * 100)}% ${Math.round(Math.max(0, Math.min(1, l)) * 100)}%)`

/* 用户选的主色 → 限幅（饱和度 ≤55%、亮度 30–46%），保证白字可读、不刺眼 */
export function normalizePrimary(hex) {
  const { h, s, l } = rgbToHsl(hexToRgb(hex))
  const S = Math.min(s, 0.55)
  const L = Math.min(Math.max(l, 0.30), 0.46)
  return { h, s: S, l: L }
}

export function clampedPrimary(hex) {
  const { h, s, l } = normalizePrimary(hex)
  return hsl(h, s, l)
}

const CUSTOM_VARS = [
  '--primary', '--primary-dark', '--primary-soft',
  '--bg', '--card', '--line', '--line-2',
  '--text', '--text-2', '--text-3',
]

function applyCustom(hex) {
  const html = document.documentElement
  const { h, s, l } = normalizePrimary(hex)
  const softS = Math.min(s, 0.5) * 0.45
  html.style.setProperty('--primary', hsl(h, s, l))
  html.style.setProperty('--primary-dark', hsl(h, s, Math.max(0.16, l - 0.10)))
  html.style.setProperty('--primary-soft', hsl(h, softS, 0.955))
  html.style.setProperty('--bg', hsl(h, Math.min(s, 0.35) * 0.22, 0.977))
  html.style.setProperty('--card', hsl(h, 0.20, 0.995))
  html.style.setProperty('--line', hsl(h, 0.15, 0.925))
  html.style.setProperty('--line-2', hsl(h, 0.15, 0.87))
  html.style.setProperty('--text', hsl(h, 0.12, 0.14))
  html.style.setProperty('--text-2', hsl(h, 0.10, 0.34))
  html.style.setProperty('--text-3', hsl(h, 0.08, 0.47))
}

/* ---------- 状态 ---------- */
function load() {
  try {
    const p = JSON.parse(localStorage.getItem(KEY) || '{}')
    const themeOk = p.theme === 'custom' || THEMES.some(t => t.key === p.theme)
    return {
      theme: themeOk ? p.theme : 'default',
      font: FONT_STEPS.some(f => f.key === p.font) ? p.font : 'm',
      custom: /^#[0-9a-f]{6}$/i.test(p.custom || '') ? p.custom : '#a3483f',
    }
  } catch {
    return { theme: 'default', font: 'm', custom: '#a3483f' }
  }
}

export const prefs = reactive(load())

export const bg = reactive({
  kind: 'none',     // none | preset | image
  preset: 'paper',
  mask: 0.35,       // 0~0.9，越大越盖住背景（保证文字可读）
  blur: 0,          // 0~16px
  url: '',          // 自定义图片 dataURL
})

function saveBgMeta() {
  try {
    const { kind, preset, mask, blur } = bg
    localStorage.setItem(BG_KEY, JSON.stringify({ kind, preset, mask, blur }))
  } catch { /* ignore */ }
}

export async function loadBg() {
  try {
    const m = JSON.parse(localStorage.getItem(BG_KEY) || '{}')
    if (m.kind) bg.kind = m.kind
    if (m.preset) bg.preset = m.preset
    if (typeof m.mask === 'number') bg.mask = m.mask
    if (typeof m.blur === 'number') bg.blur = m.blur
    if (bg.kind === 'image') {
      const url = await idbGet('chatbg')
      if (url) bg.url = url
      else bg.kind = 'none'
    }
  } catch { /* ignore */ }
}

export function setBgPreset(id) {
  const switching = bg.kind !== 'preset'
  bg.kind = 'preset'
  bg.preset = id
  // 内置背景本身很浅，蒙层压低一点，让背景看得出来
  if (switching && bg.mask > 0.4) bg.mask = 0.2
  saveBgMeta()
}

export async function setBgImage(dataUrl) {
  bg.kind = 'image'
  bg.url = dataUrl
  // 照片类背景默认盖得厚一点，保证气泡文字可读
  if (bg.mask < 0.5) bg.mask = 0.6
  await idbSet('chatbg', dataUrl)
  saveBgMeta()
}

export function setBgMask(v) {
  bg.mask = v
  saveBgMeta()
}

export function setBgBlur(v) {
  bg.blur = v
  saveBgMeta()
}

export async function clearBg() {
  bg.kind = 'none'
  bg.url = ''
  await idbSet('chatbg', null)
  saveBgMeta()
}

/* ---------- 应用 ---------- */
export function applyPrefs() {
  const html = document.documentElement
  if (prefs.theme === 'custom') {
    html.removeAttribute('data-theme')
    applyCustom(prefs.custom)
  } else {
    CUSTOM_VARS.forEach(v => html.style.removeProperty(v))
    if (prefs.theme === 'default') html.removeAttribute('data-theme')
    else html.setAttribute('data-theme', prefs.theme)
  }

  const step = FONT_STEPS.find(f => f.key === prefs.font) || FONT_STEPS[1]
  // 整页等比缩放：比逐个改 font-size 更稳，也不会撑出横向滚动条
  document.body.style.zoom = step.zoom === 1 ? '' : String(step.zoom)

  try {
    localStorage.setItem(KEY, JSON.stringify({
      theme: prefs.theme, font: prefs.font, custom: prefs.custom,
    }))
  } catch { /* ignore */ }
}

export function setTheme(key) {
  prefs.theme = key
  applyPrefs()
}

export function setFont(key) {
  prefs.font = key
  applyPrefs()
}

export function setCustomColor(hex) {
  prefs.custom = hex
  prefs.theme = 'custom'
  applyPrefs()
}

export function resetPrefs() {
  prefs.theme = 'default'
  prefs.font = 'm'
  prefs.custom = '#a3483f'
  applyPrefs()
}
