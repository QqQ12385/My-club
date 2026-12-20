<template>
  <a-popover
    v-model:open="open"
    trigger="click"
    placement="bottomRight"
    :overlay-style="{ width: '368px' }"
  >
    <a-tooltip title="个性化：配色、字号、聊天背景、表情包" placement="bottomRight">
      <button class="prefs-trigger" aria-label="个性化">
        <BgColorsOutlined />
      </button>
    </a-tooltip>

    <template #content>
      <div class="prefs">
        <div class="prefs-head">
          <b>个性化</b>
          <span>设置存在本机，换电脑不同步</span>
        </div>

        <div class="prefs-tabs">
          <button
            v-for="t in TABS" :key="t.key"
            :class="{ on: tab === t.key }"
            @click="tab = t.key"
          >{{ t.name }}</button>
        </div>

        <!-- ========== 外观 ========== -->
        <div v-if="tab === 'look'" class="prefs-body">
          <div class="prefs-label">字体大小</div>
          <div class="prefs-seg">
            <button
              v-for="f in FONT_STEPS" :key="f.key"
              :class="{ on: prefs.font === f.key }"
              @click="setFont(f.key)"
            >{{ f.name }}</button>
          </div>

          <div class="prefs-label">页面配色 <i class="prefs-label-tip">10 套预设</i></div>
          <div class="prefs-themes">
            <button
              v-for="t in THEMES" :key="t.key"
              class="prefs-theme"
              :class="{ on: prefs.theme === t.key }"
              @click="setTheme(t.key)"
            >
              <span class="sw">
                <i :style="{ background: t.colors[0] }"></i>
                <i :style="{ background: t.colors[1] }"></i>
              </span>
              <em>{{ t.name }}</em>
            </button>
          </div>

          <div class="prefs-label" style="margin-top: 14px">
            自定义主色
            <i class="prefs-label-tip">自动限幅，避免刺眼</i>
          </div>
          <div class="custom-color">
            <label class="cc-pick">
              <input type="color" :value="prefs.custom" @input="onCustom" />
              <span :style="{ background: clampedPrimary(prefs.custom) }"></span>
            </label>
            <div class="cc-info">
              <b>{{ prefs.theme === 'custom' ? '正在使用自定义色' : '点色块选一个主色' }}</b>
              <span>饱和度上限 55%，亮度 30–46%，保证白字看得清</span>
            </div>
            <a-button v-if="prefs.theme === 'custom'" size="small" type="link" @click="setTheme('default')">取消</a-button>
          </div>
        </div>

        <!-- ========== 聊天背景 ========== -->
        <div v-else-if="tab === 'bg'" class="prefs-body">
          <!-- 实时预览：面板会挡住聊天区，所以这里做一块等比缩小的效果预览 -->
          <div
            class="bg-preview"
            :class="bg.kind === 'preset' ? 'bg-' + bg.preset : ''"
            :style="bg.kind === 'image' && bg.url ? { backgroundImage: `url(${bg.url})` } : null"
          >
            <div
              class="bg-preview-mask"
              :style="{ background: `rgba(255,255,255,${bg.mask})`, backdropFilter: bg.blur ? `blur(${bg.blur}px)` : 'none' }"
            ></div>
            <div class="bg-preview-inner">
              <span class="pb them">这样能看清吗？</span>
              <span class="pb me">可以，很清楚</span>
            </div>
            <span class="bg-preview-tag">实时预览</span>
          </div>

          <div class="prefs-label">内置背景</div>
          <div class="bg-grid">
            <button class="bg-thumb bg-none" :class="{ on: bg.kind === 'none' }" @click="onNoBg">
              <em>无</em>
            </button>
            <button
              v-for="p in BG_PRESETS" :key="p.id"
              class="bg-thumb" :class="['bg-' + p.id, { on: bg.kind === 'preset' && bg.preset === p.id }]"
              @click="setBgPreset(p.id)"
            >
              <em>{{ p.name }}</em>
            </button>
          </div>

          <div style="display: flex; gap: 8px; margin-top: 10px">
            <a-button size="small" style="flex: 1" @click="pickBg">
              <PictureOutlined /> 上传自己的图
            </a-button>
            <a-button v-if="bg.kind === 'image'" size="small" danger @click="onNoBg">清除</a-button>
          </div>
          <input ref="bgInput" type="file" accept="image/*" style="display: none" @change="onBgFile" />
          <div v-if="bg.kind === 'image'" class="bg-note">已使用自定义图片（压缩后存本机，不上传服务器）</div>

          <template v-if="bg.kind !== 'none'">
            <div class="prefs-slider">
              <span>蒙层</span>
              <a-slider :value="Math.round(bg.mask * 100)" :min="0" :max="90" :tooltip-formatter="v => v + '%'" @change="v => setBgMask(v / 100)" />
            </div>
            <div class="prefs-slider">
              <span>模糊</span>
              <a-slider :value="bg.blur" :min="0" :max="16" :tooltip-formatter="v => v + 'px'" @change="setBgBlur" />
            </div>
            <div class="prefs-tip">背景太花时把蒙层拉到 50% 以上，气泡文字更清楚</div>
          </template>
        </div>

        <!-- ========== 表情包 ========== -->
        <div v-else class="prefs-body">
          <div class="prefs-label">
            我的表情包
            <i class="prefs-label-tip">聊天框 😀 面板里也能用</i>
          </div>
          <div class="stk-grid">
            <div v-for="s in BUILTIN_STICKERS" :key="s.id" class="stk" :title="s.text">
              <img :src="stickerDataUrl(s, 120)" alt="" />
            </div>
            <div v-for="s in customStickers" :key="s.id" class="stk" :title="s.animated ? '动图' : ''">
              <img :src="s.url" alt="" />
              <span v-if="s.animated" class="stk-gif">动图</span>
              <button class="stk-del" title="删除" @click="onRemoveSticker(s.id)">×</button>
            </div>
            <button class="stk stk-add" title="上传表情包" @click="pickSticker">+</button>
          </div>
          <input ref="stkInput" type="file" accept="image/*" style="display: none" @change="onStickerFile" />
          <div class="prefs-tip">静态图 ≤2MB，动图（GIF）≤3MB，最多 24 张；点聊天框的 😀 → 表情包，一点即发</div>
        </div>

        <div class="prefs-foot">
          <a-button size="small" type="link" @click="resetAll">恢复默认</a-button>
        </div>
      </div>
    </template>
  </a-popover>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { BgColorsOutlined, PictureOutlined } from '@ant-design/icons-vue'
import {
  prefs, FONT_STEPS, THEMES, setTheme, setFont, setCustomColor, resetPrefs,
  clampedPrimary,
  bg, BG_PRESETS, setBgPreset, setBgImage, setBgMask, setBgBlur, clearBg,
} from '../prefs'
import {
  BUILTIN_STICKERS, customStickers, stickerDataUrl, addCustomSticker, removeCustomSticker,
} from '../stickers'

const TABS = [
  { key: 'look', name: '外观' },
  { key: 'bg', name: '聊天背景' },
  { key: 'sticker', name: '表情包' },
]

const open = ref(false)
const tab = ref('look')
const bgInput = ref(null)
const stkInput = ref(null)

onMounted(() => {
  const q = new URLSearchParams(location.search)
  if (q.get('prefs') === '1') open.value = true
  const t = q.get('prefsTab')
  if (t) { open.value = true; tab.value = t }
})

function onCustom(e) {
  setCustomColor(e.target.value)
}

function onNoBg() {
  clearBg()
  message.success('已恢复无背景')
}

/* 背景图：等比缩到宽 1600 以内，JPEG 压缩，避免撑爆存储 */
function fileToBgDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('读取失败'))
    reader.onload = () => {
      const img = new Image()
      img.onerror = () => reject(new Error('图片解析失败'))
      img.onload = () => {
        const maxW = 1600
        const scale = Math.min(1, maxW / img.width)
        const c = document.createElement('canvas')
        c.width = Math.round(img.width * scale)
        c.height = Math.round(img.height * scale)
        const ctx = c.getContext('2d')
        ctx.fillStyle = '#fff'   // JPEG 不支持透明，先铺白底
        ctx.fillRect(0, 0, c.width, c.height)
        ctx.drawImage(img, 0, 0, c.width, c.height)
        resolve(c.toDataURL('image/jpeg', 0.82))
      }
      img.src = reader.result
    }
    reader.readAsDataURL(file)
  })
}

function pickBg() { bgInput.value && bgInput.value.click() }

async function onBgFile(e) {
  const file = e.target.files && e.target.files[0]
  e.target.value = ''
  if (!file) return
  if (file.size > 12 * 1024 * 1024) { message.warning('图片太大，建议 12MB 以内'); return }
  try {
    const url = await fileToBgDataUrl(file)
    await setBgImage(url)
    message.success('聊天背景已更新')
  } catch (err) {
    message.error(err.message || '设置失败')
  }
}

function pickSticker() { stkInput.value && stkInput.value.click() }

async function onStickerFile(e) {
  const file = e.target.files && e.target.files[0]
  e.target.value = ''
  if (!file) return
  try {
    await addCustomSticker(file)
    message.success('表情包已添加')
  } catch (err) {
    message.error(err.message || '添加失败')
  }
}

async function onRemoveSticker(id) {
  await removeCustomSticker(id)
  message.success('已删除')
}

function resetAll() {
  resetPrefs()
  onNoBg()
  message.success('已恢复默认样式')
}
</script>
