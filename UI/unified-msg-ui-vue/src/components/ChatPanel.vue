<template>
  <div class="chat-pane">
    <!-- 未选中会话：工作台概览由父组件负责，这里只兜底 -->
    <div v-if="!anchor" class="chat-empty">
      <a-empty description="在左侧选择一条消息，打开会话直接回复" />
      <div style="font-size: 12.5px">回复会自动转换为对方平台格式并发送，状态回流原平台</div>
    </div>

    <template v-else>
      <div class="chat-head">
        <ConvAvatar :msg="anchor" />
        <div>
          <div class="name">{{ anchor.sender }}</div>
          <div class="sub">
            {{ anchor.chat ? '「' + anchor.chat + '」 · ' : '' }}{{ platformName(anchor.platform) }}
            · 主通道 {{ CHANNELS[plan.primary]?.short || plan.primary }}
          </div>
        </div>
        <div class="chat-head-actions">
          <a-tooltip :title="anchor.pinned ? '取消置顶' : '置顶该会话'">
            <a-button size="small" type="text" @click="togglePin(anchor.id)">{{ anchor.pinned ? '📌' : '📍' }}</a-button>
          </a-tooltip>
          <a-tooltip :title="anchor.muted ? '取消免打扰' : '开启免打扰'">
            <a-button size="small" type="text" @click="toggleMute(anchor.id)">{{ anchor.muted ? '🔕' : '🔔' }}</a-button>
          </a-tooltip>
          <a-tooltip title="状态流转记录">
            <a-button size="small" type="text" @click="openTrace">⏱</a-button>
          </a-tooltip>
          <a-dropdown>
            <a-button size="small" type="text">⋯</a-button>
            <template #overlay>
              <a-menu>
                <a-menu-item key="del" @click="onDeleteConv">删除该会话</a-menu-item>
                <a-menu-item key="clear" @click="onClearAll">清空全部聊天记录</a-menu-item>
              </a-menu>
            </template>
          </a-dropdown>
          <a-button size="small" type="text" @click="closeChat">×</a-button>
        </div>
      </div>

      <div ref="threadBox" class="chat-thread">
        <div v-for="(b, i) in bubbles" :key="b.id || i" class="bubble-row" :class="b.from === 'me' ? 'me' : ''">
          <ConvAvatar v-if="b.from !== 'me'" :msg="anchor" />
          <div class="bubble" :class="{ 'me-bubble': b.from === 'me', failed: b.sendStatus === 'failed' }">
            <div v-if="b.from === 'me'" class="bubble-target">→ 回给 {{ anchor.sender }}{{ anchor.chat ? ' · ' + anchor.chat : '' }}</div>

            <!-- 文件 / 图片 -->
            <template v-if="b.fileId">
              <img
                v-if="isImage(b)"
                class="bubble-img"
                :src="fileUrl(b.fileId)"
                :data-fid="b.fileId"
                title="点击查看大图"
                @click="openPreview(b.fileId, fileName(b))"
              />
              <a class="bubble-file" :href="fileUrl(b.fileId, true)">{{ b.text }}</a>
            </template>
            <div v-else>{{ b.text }}</div>

            <div v-if="b.sendStatus === 'failed'" style="font-size: 11px; color: var(--danger); margin-top: 4px">
              发送失败 · {{ b.failReason }}
            </div>

            <div class="bubble-meta">
              <span v-if="b.from === 'me' && b.channel" class="ch-tag">
                {{ CHANNELS[b.channel]?.short || b.channel }}
              </span>
              <span v-if="b.from === 'me'" style="margin-right: 6px">{{ sendStatusText(b) }}</span>
              {{ b.time }}

              <span class="bubble-tools">
                <button
                  v-if="b.from === 'me' && b._mid && (b.sendStatus === 'sent' || b.sendStatus === 'synced')"
                  @click="onRecall(b)"
                >撤回</button>
                <button @click="onDeleteItem(b)">删除</button>
              </span>
            </div>

            <div v-if="b.sendStatus === 'failed'" style="margin-top: 8px; display: flex; gap: 8px">
              <a-button size="small" danger @click="onRetry(b, false)">重试</a-button>
              <a-button size="small" @click="onRetry(b, true)">切换备用通道重试</a-button>
            </div>
          </div>
        </div>

        <div v-if="!bubbles.length" style="color: var(--text-3); font-size: 13px; text-align: center; margin-top: 30px">
          暂无历史往来记录，直接输入即可发送
        </div>
      </div>

      <div class="chat-input-area">
        <!-- AI 建议 -->
        <div v-if="suggestions.length" class="suggest-bar">
          <span class="suggest-label">AI 建议</span>
          <a-tag v-for="(s, i) in suggestions" :key="i" style="cursor: pointer" @click="append(s)">{{ s }}</a-tag>
          <a-button type="text" size="small" @click="suggestions = []">收起</a-button>
        </div>

        <!-- 快捷回复 -->
        <div class="quick-bar">
          <span v-for="q in QUICK_REPLIES" :key="q" class="quick-chip" @click="append(q)">{{ q }}</span>
        </div>

        <!-- 表情 -->
        <div v-if="emojiOpen" class="emoji-panel">
          <span v-for="e in EMOJIS" :key="e" class="emoji" @click="append(e)">{{ e }}</span>
        </div>

        <div class="toolbar">
          <a-tooltip title="表情"><a-button size="small" type="text" @click="emojiOpen = !emojiOpen"><SmileOutlined /></a-button></a-tooltip>
          <a-tooltip title="发送文件"><a-button size="small" type="text" @click="pickFile"><PaperClipOutlined /></a-button></a-tooltip>
          <a-tooltip :title="voiceOn ? '停止语音输入' : '语音输入（转文字）'">
            <a-button size="small" type="text" :class="{ 'tb-on': voiceOn }" @click="toggleVoice"><AudioOutlined /></a-button>
          </a-tooltip>
          <a-tooltip title="截图（暂为占位）"><a-button size="small" type="text" @click="toastTip"><ScissorOutlined /></a-button></a-tooltip>

          <span class="tb-divider"></span>

          <a-button size="small" type="text" :loading="loadingSuggest" @click="loadSuggest">
            <BulbOutlined /> AI 建议
          </a-button>
          <a-button
            size="small" type="text"
            :class="{ 'tb-danger': store.faultPending }"
            title="故障演练：下一次发送在主通道失败"
            @click="toggleFault"
          >
            <WarningOutlined /> 故障演练
          </a-button>

          <span class="ai-toggle">
            <a-switch size="small" :checked="store.autoreply" @change="onAutoreply" />
            AI 自动回复
          </span>
          <span class="toolbar-tip">
            发送时将自动转换为 {{ platformName(anchor.platform) }} 格式{{ anchor.chat ? '，发至「' + anchor.chat + '」' : '' }}
            · Enter 发送 / Shift+Enter 换行
          </span>
        </div>

        <a-textarea v-model:value="draft" :rows="3" placeholder="输入回复内容…" :disabled="sending" @pressEnter="onEnter" />
        <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px">
          <a-button type="primary" :loading="sending" @click="submit">发送</a-button>
        </div>
        <input ref="fileInput" type="file" style="display: none" @change="onFilePicked" />
      </div>
    </template>

    <!-- 状态流转 -->
    <a-modal v-model:open="traceVisible" title="状态流转" :footer="null" width="440px">
      <div class="trace-list">
        <div v-for="(t, i) in traceItems" :key="i" class="trace-item">
          <div class="trace-dot-col">
            <div class="trace-dot"></div>
            <div v-if="i < traceItems.length - 1" class="trace-line"></div>
          </div>
          <div class="trace-content">
            <div class="trace-step">{{ t.step }}</div>
            <div class="trace-detail">{{ t.detail }} · {{ t.time }}</div>
          </div>
        </div>
      </div>
    </a-modal>

    <!-- 图片预览 -->
    <a-modal v-model:open="previewVisible" :title="previewName || '图片预览'" width="720px" :footer="null">
      <img :src="previewSrc" style="max-width: 100%; display: block; margin: 0 auto" />
      <div style="text-align: center; margin-top: 12px">
        <a-button @click="downloadPreview">下载</a-button>
      </div>
    </a-modal>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { message, Modal } from 'ant-design-vue'
import {
  SmileOutlined, PaperClipOutlined, AudioOutlined, ScissorOutlined,
  BulbOutlined, WarningOutlined,
} from '@ant-design/icons-vue'
import ConvAvatar from './ConvAvatar.vue'
import {
  store, contactThread, sendReply, retryReply, togglePin, toggleMute, closeChat, STATUS_TEXT,
  platformName, CHANNEL_PLAN, CHANNELS, QUICK_REPLIES, fetchSuggestions, sendFileTo,
  deleteThreadItem, recallThreadItem, deleteContactConversation, clearAllMessages, traceOf,
  toggleAutoreply,
} from '../store'

const EMOJIS = [
  '😀', '😄', '😁', '😊', '🙂', '😉', '😍', '🤔',
  '😅', '😂', '🙌', '👍', '👌', '🙏', '💪', '👏',
  '✅', '❌', '⚠️', '📌', '📎', '📝', '📅', '⏰',
  '🚀', '🎉', '🔥', '💡', '❤️', '☕', '🌙', '☀️',
]

const IMG_RE = /\.(png|jpe?g|gif|webp|bmp|svg)\s*$/i

const draft = ref('')
const sending = ref(false)
const threadBox = ref(null)
const emojiOpen = ref(false)
const suggestions = ref([])
const loadingSuggest = ref(false)
const fileInput = ref(null)
const voiceOn = ref(false)
const traceVisible = ref(false)
const previewVisible = ref(false)
const previewSrc = ref('')
const previewName = ref('')

let voiceRec = null

const anchor = computed(() => store.messages.find(m => m.id === store.currentId) || null)
const bubbles = computed(() => (store.currentContactKey ? contactThread(store.currentContactKey) : []))
const plan = computed(() => (anchor.value ? (CHANNEL_PLAN[anchor.value.platform] || CHANNEL_PLAN.dingtalk) : CHANNEL_PLAN.dingtalk))
const traceItems = computed(() => (anchor.value ? traceOf(anchor.value.id) : []))

function statusText(s) { return STATUS_TEXT[s] || s }
function sendStatusText(b) {
  if (b.sendStatus === 'sending') return '发送中…'
  if (b.sendStatus === 'sent') return '已发送'
  if (b.sendStatus === 'synced') return '已同步到平台'
  if (b.sendStatus === 'failed') return '发送失败'
  return ''
}

function isImage(b) { return !!b.fileId && IMG_RE.test((b.text || '').trim()) }
function fileName(b) { return (b.text || '').replace(/^\s*📎?\s*/, '').replace(/^\[文件\]\s*/, '') }
function fileUrl(fid, download) { return `/api/files/${fid}${download ? '?download=1' : ''}` }

/* ---------- 输入 ---------- */
function append(text) {
  draft.value = draft.value ? draft.value + ' ' + text : text
}

function onEnter(e) {
  if (e && e.shiftKey) return
  e && e.preventDefault && e.preventDefault()
  submit()
}

async function submit() {
  if (!draft.value.trim() || !anchor.value) return
  const text = draft.value.trim()
  draft.value = ''
  sending.value = true
  const res = await sendReply(anchor.value.id, text)
  sending.value = false
  if (res.ok) message.success('已发送')
  else message.error(res.reason || '发送失败')
  scrollBottom()
}

/* ---------- 重试 / 删除 / 撤回 ---------- */
async function onRetry(b, backup) {
  const res = await retryReply(b._mid, b, backup)
  if (res.ok) message.success(backup ? '已切换备用通道重试成功' : '重试成功')
  else message.error('重试仍然失败')
  scrollBottom()
}

async function onDeleteItem(b) {
  Modal.confirm({
    title: '删除这条聊天记录？',
    onOk: async () => { await deleteThreadItem(b); message.success('已删除该条记录') },
  })
}

async function onRecall(b) {
  Modal.confirm({
    title: '撤回这条消息？',
    content: '记录会保留并标记为「已撤回」',
    onOk: async () => {
      const r = await recallThreadItem(b)
      if (r.ok) message.success('已撤回')
      else message.error(r.reason || '撤回失败')
    },
  })
}

function onDeleteConv() {
  Modal.confirm({
    title: '删除该会话的全部聊天记录？',
    content: '此操作不可恢复',
    onOk: async () => {
      const r = await deleteContactConversation()
      if (r.ok) message.success(`已删除与「${r.sender}」的会话`)
    },
  })
}

function onClearAll() {
  Modal.confirm({
    title: '清空全部聊天记录？',
    content: '所有会话都会被删除，此操作不可恢复',
    onOk: async () => {
      const r = await clearAllMessages()
      if (r.ok) message.success('已清空全部聊天记录')
    },
  })
}

/* ---------- 状态流转 ---------- */
function openTrace() { traceVisible.value = true }

/* ---------- 图片预览 ---------- */
function openPreview(fid, name) {
  previewSrc.value = fileUrl(fid)
  previewName.value = name || '图片预览'
  previewVisible.value = true
}
function downloadPreview() {
  const a = document.createElement('a')
  a.href = previewSrc.value + '?download=1'
  a.click()
}

/* ---------- AI 建议 ---------- */
async function loadSuggest() {
  if (!anchor.value) return
  loadingSuggest.value = true
  suggestions.value = await fetchSuggestions(anchor.value.id)
  loadingSuggest.value = false
  if (!suggestions.value.length) message.info('暂无建议，可先配置后端 AI Key')
}

/* ---------- 故障演练 ---------- */
function toggleFault() {
  store.faultPending = !store.faultPending
  if (store.faultPending) message.warning('已开启故障演练：下一次发送会在主通道失败')
  else message.info('已关闭故障演练')
}

/* ---------- AI 自动回复 ---------- */
async function onAutoreply(checked) {
  const r = await toggleAutoreply(checked)
  if (r.ok) message.success(checked ? '已开启 AI 自动回复' : '已关闭 AI 自动回复')
  else message.error('设置失败，后端不可达')
}

/* ---------- 文件 ---------- */
function pickFile() { fileInput.value && fileInput.value.click() }

async function onFilePicked(e) {
  const file = e.target.files && e.target.files[0]
  e.target.value = ''
  if (!file || !anchor.value) return
  sending.value = true
  const res = await sendFileTo(anchor.value.id, file)
  sending.value = false
  if (res.ok) message.success('文件已发送')
  else message.error(res.reason || '文件发送失败')
  scrollBottom()
}

/* ---------- 语音输入（Web Speech API） ---------- */
function toggleVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition
  if (!SR) { message.info('当前浏览器不支持语音识别，请用 Chrome/Edge，或直接文字输入'); return }
  if (voiceOn.value) { try { voiceRec && voiceRec.stop() } catch { /* ignore */ } voiceOn.value = false; return }
  try {
    voiceRec = new SR()
    voiceRec.lang = 'zh-CN'
    voiceRec.interimResults = false
    voiceRec.onresult = (ev) => {
      const t = ev.results[0][0].transcript
      append(t)
    }
    voiceRec.onend = () => { voiceOn.value = false }
    voiceRec.onerror = () => { voiceOn.value = false; message.warning('语音识别失败，请重试') }
    voiceRec.start()
    voiceOn.value = true
    message.info('正在听… 说完自动填入输入框')
  } catch {
    voiceOn.value = false
    message.warning('语音识别启动失败')
  }
}

function toastTip() {
  message.info('演示环境：截图能力依赖各平台客户端，统一入口保留该扩展位')
}

function scrollBottom() {
  nextTick(() => { if (threadBox.value) threadBox.value.scrollTop = threadBox.value.scrollHeight })
}

watch(() => store.currentId, scrollBottom)
watch(() => bubbles.value.length, scrollBottom)
</script>
