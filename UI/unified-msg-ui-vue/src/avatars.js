/* 自定义头像：按「平台|名称」存本地，支持用户自己 / 联系人或群整组替换
   图片统一居中裁剪成 128×128 的 JPEG dataURL，体积极小（约 5–10KB），
   放在 localStorage 的单一映射里，刷新后仍保留。 */
import { reactive } from 'vue'

const KEY = 'umc_avatars_vue'
export const SELF_KEY = '__me__'

function load() {
  try {
    const m = JSON.parse(localStorage.getItem(KEY) || '{}')
    return m && typeof m === 'object' ? m : {}
  } catch {
    return {}
  }
}

export const avatars = reactive(load())

function save() {
  try { localStorage.setItem(KEY, JSON.stringify(avatars)) } catch { /* 超配额忽略 */ }
}

export function avatarKey(platform, name) {
  return `${platform || ''}|${String(name || '').trim()}`
}

/** 取自定义头像：先精确匹配 平台|名称，再退回仅按名称查（换平台也能沿用） */
export function avatarOf(name, platform) {
  if (!name) return ''
  const k = avatarKey(platform, name)
  if (avatars[k]) return avatars[k]
  const tail = `|${String(name).trim()}`
  const hit = Object.keys(avatars).find(x => x.endsWith(tail))
  return hit ? avatars[hit] : ''
}

export function selfAvatar() {
  return avatars[SELF_KEY] || ''
}

export function setAvatar(platform, name, url) {
  if (name === SELF_KEY) avatars[SELF_KEY] = url
  else avatars[avatarKey(platform, name)] = url
  save()
}

export function removeAvatar(platform, name) {
  if (name === SELF_KEY) delete avatars[SELF_KEY]
  else delete avatars[avatarKey(platform, name)]
  save()
}

/** 文件 → 居中裁剪 128×128 JPEG dataURL */
export function fileToAvatarDataUrl(file, size = 128) {
  return new Promise((resolve, reject) => {
    if (!file) { reject(new Error('没有选择文件')); return }
    if (!/^image\//.test(file.type || '')) { reject(new Error('请选择图片文件')); return }
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('图片读取失败'))
    reader.onload = () => {
      const img = new Image()
      img.onerror = () => reject(new Error('图片解析失败'))
      img.onload = () => {
        const side = Math.min(img.width, img.height)
        const sx = (img.width - side) / 2
        const sy = (img.height - side) / 2
        const canvas = document.createElement('canvas')
        canvas.width = size
        canvas.height = size
        const ctx = canvas.getContext('2d')
        ctx.fillStyle = '#fff'
        ctx.fillRect(0, 0, size, size)
        ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size)
        resolve(canvas.toDataURL('image/jpeg', 0.84))
      }
      img.src = reader.result
    }
    reader.readAsDataURL(file)
  })
}
