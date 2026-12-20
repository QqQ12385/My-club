/* 表情包：16 张内置（canvas 现画，不用外部素材，规避版权）+ 用户自己上传 */
import { reactive } from 'vue'
import { idbGet, idbSet } from './idb'

const KEY = 'umc_stickers_vue'

// 内置表情包：emoji + 文案 + 底色，运行时用 canvas 画成 240×240 PNG
export const BUILTIN_STICKERS = [
  { id: 'b1', emoji: '👍', text: '收到', bg: '#f7ebe9' },
  { id: 'b2', emoji: '🙌', text: '好的', bg: '#eef3f8' },
  { id: 'b3', emoji: '🚀', text: '马上办', bg: '#f9f2e1' },
  { id: 'b4', emoji: '🙏', text: '谢谢', bg: '#eef4ef' },
  { id: 'b5', emoji: '💪', text: '辛苦了', bg: '#f5eff6' },
  { id: 'b6', emoji: '⏰', text: '稍等一下', bg: '#f9efe6' },
  { id: 'b7', emoji: '✅', text: '已完成', bg: '#eef4ef' },
  { id: 'b8', emoji: '🤔', text: '有个问题', bg: '#eef3f8' },
  { id: 'b9', emoji: '🎉', text: '搞定', bg: '#f9f2e1' },
  { id: 'b10', emoji: '👏', text: '漂亮', bg: '#f7ebe9' },
  { id: 'b11', emoji: '😅', text: '我看看', bg: '#f5eff6' },
  { id: 'b12', emoji: '☕', text: '先喝口水', bg: '#f9efe6' },
  { id: 'b13', emoji: '📌', text: '记一下', bg: '#eef3f8' },
  { id: 'b14', emoji: '🌙', text: '明天再说', bg: '#f5eff6' },
  { id: 'b15', emoji: '👌', text: '没问题', bg: '#eef4ef' },
  { id: 'b16', emoji: '❤️', text: '多谢', bg: '#f7ebe9' },
]

export const customStickers = reactive([])   // [{ id, custom: true, url }]

const cache = {}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath()
  ctx.moveTo(x + r, y)
  ctx.arcTo(x + w, y, x + w, y + h, r)
  ctx.arcTo(x + w, y + h, x, y + h, r)
  ctx.arcTo(x, y + h, x, y, r)
  ctx.arcTo(x, y, x + w, y, r)
  ctx.closePath()
}

/* 把内置表情画成 PNG dataURL（带缓存） */
export function stickerDataUrl(st, size = 240) {
  const key = `${st.id}_${size}`
  if (cache[key]) return cache[key]
  const c = document.createElement('canvas')
  c.width = size
  c.height = size
  const ctx = c.getContext('2d')
  const k = size / 240

  ctx.fillStyle = st.bg || '#f7ebe9'
  roundRect(ctx, 0, 0, size, size, 40 * k)
  ctx.fill()

  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.font = `${112 * k}px "Segoe UI Emoji","Apple Color Emoji","Noto Color Emoji",sans-serif`
  ctx.fillText(st.emoji, size / 2, size * 0.40)

  ctx.fillStyle = '#3a2e26'
  ctx.font = `bold ${24 * k}px "Microsoft YaHei","PingFang SC",sans-serif`
  ctx.fillText(st.text, size / 2, size * 0.78)

  const url = c.toDataURL('image/png')
  cache[key] = url
  return url
}

/* 任意表情（内置或自定义）→ 可显示的 dataURL */
export function stickerSrc(st) {
  return st.custom ? st.url : stickerDataUrl(st)
}

/* 任意表情 → File（走 /send-file 发出去）
   动图保留原 MIME 与扩展名，钉钉/微信收到的还是动图 */
const EXT_BY_TYPE = {
  'image/jpeg': 'jpg',
  'image/gif': 'gif',
  'image/webp': 'webp',
  'image/png': 'png',
}

export async function stickerToFile(st) {
  const url = stickerSrc(st)
  const blob = await (await fetch(url)).blob()
  const type = blob.type || 'image/png'
  const ext = EXT_BY_TYPE[type] || 'png'
  return new File([blob], `sticker-${st.id}.${ext}`, { type })
}

/* 图片文件 → 居中裁成正方形 → 压缩成 dataURL */
export function fileToSquareDataUrl(file, size = 240, quality = 0.85) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('读取图片失败'))
    reader.onload = () => {
      const img = new Image()
      img.onerror = () => reject(new Error('图片解析失败'))
      img.onload = () => {
        const side = Math.min(img.width, img.height)
        const sx = (img.width - side) / 2
        const sy = (img.height - side) / 2
        const c = document.createElement('canvas')
        c.width = size
        c.height = size
        const ctx = c.getContext('2d')
        // JPEG 不支持透明，先铺白底，否则 PNG 透明区会变黑
        ctx.fillStyle = '#fff'
        ctx.fillRect(0, 0, size, size)
        ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size)
        resolve(c.toDataURL('image/jpeg', quality))
      }
      img.src = reader.result
    }
    reader.readAsDataURL(file)
  })
}

export async function loadCustomStickers() {
  try {
    const rows = await idbGet(KEY)
    if (Array.isArray(rows)) {
      customStickers.splice(0, customStickers.length, ...rows)
    }
  } catch { /* ignore */ }
}

/* 动图（GIF / APNG / 动态 WebP）不能过 canvas —— 会只剩第一帧，必须保留原文件 */
const ANIMATED_TYPES = ['image/gif', 'image/apng', 'image/webp']

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(r.result)
    r.onerror = () => reject(new Error('读取文件失败'))
    r.readAsDataURL(file)
  })
}

export async function addCustomSticker(file) {
  if (!file) return null
  const animated = ANIMATED_TYPES.includes(file.type)
  const limit = animated ? 3 * 1024 * 1024 : 2 * 1024 * 1024

  if (file.size > limit) {
    throw new Error(animated
      ? '动图超过 3MB，请换个小一点的 GIF'
      : '图片超过 2MB，请先压缩')
  }

  // 动图原样保存（保住帧），静态图裁方 + 压缩
  const url = animated ? await readFileAsDataUrl(file) : await fileToSquareDataUrl(file)

  const item = { id: 'c' + Date.now().toString(36), custom: true, url, animated }
  customStickers.unshift(item)
  if (customStickers.length > 24) customStickers.length = 24
  await idbSet(KEY, JSON.parse(JSON.stringify(customStickers)))
  return item
}

export async function removeCustomSticker(id) {
  const i = customStickers.findIndex(s => s.id === id)
  if (i < 0) return
  customStickers.splice(i, 1)
  await idbSet(KEY, JSON.parse(JSON.stringify(customStickers)))
}
