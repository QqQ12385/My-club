/* 个性化偏好：字号 + 页面配色（存本地，刷新保留） */
import { reactive } from 'vue'

const KEY = 'umc_prefs_vue'

export const FONT_STEPS = [
  { key: 's', name: '小', zoom: 0.92 },
  { key: 'm', name: '标准', zoom: 1 },
  { key: 'l', name: '大', zoom: 1.08 },
  { key: 'xl', name: '特大', zoom: 1.16 },
]

// 都是浅色系，避免刺眼；值为 [主色, 背景色]
export const THEMES = [
  { key: 'default', name: '墨红', colors: ['#a3483f', '#fafafa'] },
  { key: 'caramel', name: '奶油焦糖', colors: ['#c8845a', '#faf6f0'] },
  { key: 'gold', name: '暖金', colors: ['#b0812f', '#fdfaf2'] },
  { key: 'mist', name: '雾蓝', colors: ['#5c7fa3', '#f8fafc'] },
  { key: 'sage', name: '豆绿', colors: ['#63826c', '#f8faf8'] },
  { key: 'lilac', name: '藕紫', colors: ['#8a6a92', '#faf8fb'] },
]

// 各配色的主色（供 ant-design-vue 组件同步）
export const THEME_PRIMARY = {
  default: '#a3483f',
  caramel: '#c8845a',
  gold: '#b0812f',
  mist: '#5c7fa3',
  sage: '#63826c',
  lilac: '#8a6a92',
}

function load() {
  try {
    const p = JSON.parse(localStorage.getItem(KEY) || '{}')
    return {
      theme: THEMES.some(t => t.key === p.theme) ? p.theme : 'default',
      font: FONT_STEPS.some(f => f.key === p.font) ? p.font : 'm',
    }
  } catch {
    return { theme: 'default', font: 'm' }
  }
}

export const prefs = reactive(load())

export function applyPrefs() {
  const html = document.documentElement
  if (prefs.theme === 'default') html.removeAttribute('data-theme')
  else html.setAttribute('data-theme', prefs.theme)

  const step = FONT_STEPS.find(f => f.key === prefs.font) || FONT_STEPS[1]
  // 整页等比缩放：比逐个改 font-size 更稳，也不会撑出横向滚动条
  document.body.style.zoom = step.zoom === 1 ? '' : String(step.zoom)

  try {
    localStorage.setItem(KEY, JSON.stringify({ theme: prefs.theme, font: prefs.font }))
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

export function resetPrefs() {
  prefs.theme = 'default'
  prefs.font = 'm'
  applyPrefs()
}
