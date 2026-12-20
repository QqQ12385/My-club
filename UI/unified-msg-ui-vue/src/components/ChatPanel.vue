<template>
  <div
    class="chat-pane"
    :class="bg.kind === 'preset' ? 'bg-' + bg.preset : ''"
    :style="bg.kind === 'image' && bg.url ? { backgroundImage: `url(${bg.url})` } : null"
  >
    <!-- 聊天背景蒙层（保证气泡文字可读） -->
    <div
      v-if="bg.kind !== 'none'"
      class="chat-bg-mask"
      :style="{ background: `rgba(255,255,255,${bg.mask})`, backdropFilter: bg.blur ? `blur(${bg.blur}px)` : 'none' }"
    ></div>

    <!-- 未选中会话：工作台概览由父组件负责，这里只兜底 -->
    <div v-if="!anchor" class="chat-empty">
      <a-empty description="在左侧选择一条消息，打开会话直接回复" />
      <div style="font-size: 12.5px">回复会自动转换为对方平台格式并发送，状态回流原平台</div>
    </div>

    <template v-else>
      <div class="chat-head">
        <span class="avatar-edit" title="点击更换头像 / 群头像" @click="pickAvatar">
          <ConvAvatar :msg="anchor" :name="convName(anchor)" />
          <i class="avatar-edit-mask">换</i>
        </span>
        <div>
          <div class="name">{{ convName(anchor) }}</div>
          <div class="sub">
            {{ anchor.chat && anchor.chat !== convName(anchor) ? '「' + anchor.chat + '」 · ' : '' }}{{ platformName(anchor.platform) }}
            · 主通道 {{ CHANNELS[plan.primary]?.short || plan.primary }}
            · <b class="lv-inline" :title="lv.why">
              {{ lv.level }} {{ lv.text }}<template v-if="lv.key === 'l2' && lv.members">（{{ lv.members }} 人）</template>
            </b>
          </div>
        </div>
        <div class="chat-head-actions">
          <a-tooltip v-if="!isFloat && !isNewChat && activeKey" title="在独立小窗中打开（可拖动 / 缩放 / 网页内置顶；不能压过飞书等其它软件窗口）">
            <a-button size="small" type="text" @click="onPopout">⧉</a-button>
          </a-tooltip>
          <a-tooltip v-if="!isNewChat" :title="anchor.pinned ? '取消置顶' : '置顶该会话'">
            <a-button size="small" type="text" @click="togglePin(anchor.id)">{{ anchor.pinned ? '📌' : '📍' }}</a-button>
          </a-tooltip>
          <a-tooltip v-if="!isNewChat" :title="anchor.muted ? '取消免打扰' : '开启免打扰'">
            <a-button size="small" type="text" @click="toggleMute(anchor.id)">{{ anchor.muted ? '🔕' : '🔔' }}</a-button>
          </a-tooltip>
          <a-tooltip title="状态流转记录">
            <a-button size="small" type="text" @click="openTrace">⏱</a-button>
          </a-tooltip>
          <a-dropdown>
            <a-button size="small" type="text">⋯</a-button>
            <template #overlay>
              <a-menu>
                <a-menu-item key="del" @click="onDeleteConv">删除该聊天对话</a-menu-item>
                <a-menu-item key="clear" @click="onClearAll">清空全部聊天记录</a-menu-item>
              </a-menu>
            </template>
          </a-dropdown>
          <a-button size="small" type="text" :title="isFloat ? '关闭小窗' : '关闭会话'" @click="onClose">×</a-button>
        </div>
      </div>

      <!-- AI 洞察：这条消息被 AI 判成什么类型 -->
      <div v-if="aiInsight.mid === anchor.id" class="ai-strip">
        <span class="ai-badge">AI</span>
        <span v-if="aiInsight.loading" class="ai-loading">正在分析这条消息…</span>
        <template v-else>
          <span class="ai-type" :class="aiInsight.type">{{ aiTypeText(aiInsight.type) }}</span>
          <span class="ai-sum">{{ aiInsight.summary }}</span>
          <span class="ai-engine">{{ aiInsight.engine === 'deepseek' ? 'DeepSeek' : '规则引擎' }}</span>
          <a-tooltip v-if="aiInsight.error" :title="aiInsight.error">
            <span class="ai-warn">!</span>
          </a-tooltip>
        </template>
      </div>

      <div ref="threadBox" class="chat-thread">
        <div class="chat-thread-inner">
          <template v-for="(b, i) in bubbles" :key="b.id || i">
            <div v-if="i === dividerIndex" class="unread-divider">
              <span>以下是新消息</span>
            </div>

            <div class="bubble-row" :class="b.from === 'me' ? 'me' : ''">
              <ConvAvatar v-if="b.from !== 'me'" :msg="bubblePeer(b)" />
              <div class="bubble" :class="{ 'me-bubble': b.from === 'me', failed: b.sendStatus === 'failed', recalled: b.recalled }">
                <div v-if="b.from !== 'me' && showSenderName(b)" class="bubble-sender">{{ b._sender }}</div>
                <!-- 已撤回：保留气泡痕迹，不再展示原图/原文件，避免误导。
                     个人微信 RPA / 企业微信智能机器人没有撤回 API，只能本机隐藏，文案必须写明 -->
                <div v-if="b.recalled" class="recalled-text">{{ recallLabel(b) }}</div>
                <template v-else>
                <!-- 引用块：被引用原文的快照，原消息之后被删也不影响阅读 -->
                <div v-if="b.quoteText" class="quote-in-bubble">
                  <b>{{ b.quoteFrom || '对方' }}</b>：{{ wxEmoji(b.quoteText) }}
                </div>
                <!-- 文件 / 图片 / 表情包 -->
                <template v-if="b.localUrl || b.fileId">
                  <img
                    v-if="isImage(b)"
                    class="bubble-img"
                    :class="{ 'bubble-sticker': (b.text || '').includes('[表情]') || (b.text || '').toLowerCase().includes('sticker') }"
                    :src="b.localUrl || fileUrl(b.fileId)"
                    :data-fid="b.fileId"
                    title="点击查看大图"
                    @click="openPreview(b.localUrl || fileUrl(b.fileId), fileName(b))"
                  />
                  <a v-else class="bubble-file" :href="fileUrl(b.fileId, true)">{{ b.text }}</a>
                </template>
                <div v-else>{{ wxEmoji(b.text) }}</div>
                </template>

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
                      v-if="canPrivateChat(b)"
                      title="和这位群成员单聊（机器人单聊窗口，可正常收发）"
                      @click="onPrivateChat(b)"
                    >私聊</button>
                    <button
                      v-if="b._mid && !b._local && !b.recalled"
                      @click="onQuote(b)"
                    >引用</button>
                    <button
                      v-if="b._mid && !b._local && !b.recalled"
                      @click="onToggleTodo(b)"
                    >{{ isTodo(b) ? '取消待办' : '加入待办' }}</button>
                    <button
                      v-if="b.from === 'me' && b._mid && !b.recalled && (b.sendStatus === 'sent' || b.sendStatus === 'synced')"
                      title="撤回并同步到钉钉/飞书（需要平台回执ID）"
                      @click="onRecall(b)"
                    >撤回</button>
                    <!-- 单条已读 / 未读双向切换：看过还能拉回未读，方便回头再处理 -->
                    <button
                      v-if="b._mid && !b._local && !b.recalled"
                      @click="onToggleUnread(b)"
                    >{{ isUnread(b) ? '标为已读' : '标为未读' }}</button>
                    <button
                      v-if="b._mid && !b._local && !b.recalled"
                      title="把这条消息的回复同时发给多个会话 / 联系人"
                      @click="openMultiReply(b)"
                    >回复多人</button>
                    <button @click="onDeleteItem(b)">删除</button>
                  </span>
                </div>

                <div v-if="b.sendStatus === 'failed'" style="margin-top: 8px; display: flex; gap: 8px">
                  <a-button size="small" danger @click="onRetry(b, false)">重试</a-button>
                  <a-button size="small" @click="onRetry(b, true)">切换备用通道重试</a-button>
                </div>
              </div>
            </div>
          </template>

          <div v-if="!bubbles.length" style="color: var(--text-3); font-size: 13px; text-align: center; margin-top: 30px">
            {{ isNewChat ? '这是新会话，输入内容即可发送' : '暂无历史往来记录，直接输入即可发送' }}
            <div
              v-if="isNewChat && store.draftContact && ['dingtalk', 'feishu', 'wecom'].includes(store.draftContact.platform)"
              style="margin-top: 8px; font-size: 12px; color: var(--text-3); line-height: 1.6"
            >
              将通过该平台的「应用 / 机器人单聊窗口」发给
              <b>{{ store.draftContact.name }}</b>，<br />
              你自己客户端里和对方的私人聊天窗口不会出现这条记录；<br />
              对方在那个窗口回复后会同步回到这里。
            </div>
          </div>
        </div>
      </div>

      <div class="chat-input-area">
        <!-- 拖动这条横杠可整体放大 / 缩小整个输入区结构（快捷回复+工具栏+输入框） -->
        <div
          class="input-area-resizer"
          title="按住拖动调整整个输入区高度 · 双击恢复默认"
          @mousedown="startAreaResize"
          @dblclick="resetInputSize"
        ><i></i></div>
        <!-- 引用条：对着会话里任意一条消息作答，正文仍独立发送 -->
        <div v-if="store.quote" class="quote-bar">
          <span class="quote-mark">引用</span>
          <span class="quote-text">
            <b>{{ store.quote.from === 'me' ? '我' : store.quote.from }}</b>：{{ wxEmoji(store.quote.text) }}
          </span>
          <a-button type="text" size="small" title="取消引用" @click="clearQuote">✕</a-button>
        </div>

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

        <div class="toolbar">
          <a-tooltip title="表情 / 表情包">
            <a-button size="small" type="text" :class="{ 'tb-on': panelOpen }" @click="panelOpen = !panelOpen"><SmileOutlined /></a-button>
          </a-tooltip>
          <a-tooltip title="发送文件"><a-button size="small" type="text" @click="pickFile"><PaperClipOutlined /></a-button></a-tooltip>
          <a-tooltip :title="voiceOn ? '停止语音输入' : '语音输入（转文字）'">
            <a-button size="small" type="text" :class="{ 'tb-on': voiceOn }" @click="toggleVoice"><AudioOutlined /></a-button>
          </a-tooltip>
          <a-tooltip title="截屏发送：选窗口/屏幕截一帧 → 预览确认 → 发送">
            <a-button size="small" type="text" :loading="shotting" @click="captureShot"><ScissorOutlined /></a-button>
          </a-tooltip>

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
          <a-tooltip title="一键回复：把同一条消息发给多个会话 / 联系人（可跨平台）">
            <a-button size="small" type="text" @click="openMultiReply()">
              <SendOutlined /> 一键回复
            </a-button>
          </a-tooltip>

          <span class="ai-toggle">
            <a-switch size="small" :checked="store.autoreply" @change="onAutoreply" />
            AI 自动回复
          </span>
          <span class="toolbar-tip">
            发送时将自动转换为 {{ platformName(anchor.platform) }} 格式{{ (anchor.platform === 'user' || anchor.chat) ? '，发至「' + (anchor.platform === 'user' ? convName(anchor) : anchor.chat) + '」' : '' }}
            · Enter 发送 / Shift+Enter 换行
          </span>
        </div>

        <div class="input-row">
          <div class="ta-wrap" :style="taWrapStyle">
            <a-textarea
              v-model:value="draft"
              :style="taStyle"
              placeholder="输入回复内容…"
              :disabled="sending"
              @pressEnter="onEnter"
            />
            <span
              class="ta-grip"
              title="拖动调整输入框大小 · 双击恢复默认"
              @mousedown="startTaResize"
              @dblclick="resetInputSize"
            ></span>
          </div>
          <a-button type="primary" class="send-btn" :loading="sending" @click="submit">发送</a-button>
        </div>
        <input ref="fileInput" type="file" style="display: none" @change="onFilePicked" />
        <input ref="avatarInput" type="file" accept="image/*" style="display: none" @change="onAvatarPicked" />
      </div>

      <!-- 表情 / 表情包：贴在输入框下方，整条铺满（类似微信） -->
      <div v-if="panelOpen" class="emoji-panel">
        <div class="emoji-tabs">
          <button :class="{ on: panelTab === 'emoji' }" @click="panelTab = 'emoji'">表情</button>
          <button :class="{ on: panelTab === 'sticker' }" @click="panelTab = 'sticker'">表情包</button>
          <span class="emoji-tabs-tip">表情包可在「个性化 → 表情包」里上传</span>
          <button class="emoji-close" title="收起" @click="panelOpen = false">×</button>
        </div>

        <div class="emoji-body">
          <template v-if="panelTab === 'emoji'">
            <div class="emoji-cats">
              <button
                v-for="g in EMOJI_GROUPS" :key="g.key"
                :class="{ on: emojiGroup === g.key }"
                @click="emojiGroup = g.key"
              >{{ g.name }}</button>
            </div>

            <template v-if="emojiGroup === 'common' && recentEmojis.length">
              <div class="emoji-section">最近使用</div>
              <div class="emoji-grid recent">
                <span v-for="e in recentEmojis" :key="'r' + e" class="emoji" @click="appendEmoji(e)">{{ e }}</span>
              </div>
            </template>

            <div class="emoji-section">{{ activeGroup.name }} · {{ activeGroup.list.length }} 个</div>
            <div class="emoji-grid">
              <span v-for="e in activeGroup.list" :key="e" class="emoji" @click="appendEmoji(e)">{{ e }}</span>
            </div>
          </template>

          <template v-else>
            <div class="emoji-section">我的表情包</div>
            <div class="stk-panel">
              <button
                v-for="s in BUILTIN_STICKERS" :key="s.id"
                class="stk" :title="s.text" @click="onSendSticker(s)"
              >
                <img :src="stickerDataUrl(s, 120)" alt="" />
              </button>
              <button
                v-for="s in customStickers" :key="s.id"
                class="stk" :title="s.animated ? '动图表情' : '自己上传的表情'" @click="onSendSticker(s)"
              >
                <img :src="s.url" alt="" />
                <span v-if="s.animated" class="stk-gif">动图</span>
              </button>
            </div>
            <div class="stk-hint">想加自己的表情？个性化 → 表情包</div>
          </template>
        </div>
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

    <!-- 截屏预览：截完先看，确认才真的发出去（防误发到真人会话） -->
    <a-modal
      v-model:open="shotVisible"
      title="截屏预览"
      width="760px"
      :mask-closable="false"
      @cancel="closeShot"
    >
      <div class="shot-tip">
        截取自屏幕/窗口，确认无误再发送到
        <b>{{ anchor ? convName(anchor) : '' }}</b>。取消则不会发出任何内容。
      </div>
      <img v-if="shotUrl" class="shot-img" :src="shotUrl" alt="截图预览" />
      <template #footer>
        <a-button @click="closeShot">取消</a-button>
        <a-button @click="downloadShot">下载到本地</a-button>
        <a-button type="primary" :loading="sending" @click="sendShot">发送到「{{ anchor ? convName(anchor) : '' }}」</a-button>
      </template>
    </a-modal>

    <!-- 图片预览 -->
    <a-modal v-model:open="previewVisible" :title="previewName || '图片预览'" width="720px" :footer="null">
      <img :src="previewSrc" style="max-width: 100%; display: block; margin: 0 auto" />
      <div style="text-align: center; margin-top: 12px">
        <a-button @click="downloadPreview">下载</a-button>
      </div>
    </a-modal>

    <!-- 一键回复多人：同一条内容发给多个会话 / 联系人 -->
    <MultiReplyModal
      v-model:open="multiOpen"
      :quote="multiQuote"
      :current-key="activeKey || ''"
      :initial-text="draft"
    />
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { message, Modal } from 'ant-design-vue'
import {
  SmileOutlined, PaperClipOutlined, AudioOutlined, ScissorOutlined,
  BulbOutlined, WarningOutlined, SendOutlined,
} from '@ant-design/icons-vue'
import ConvAvatar from './ConvAvatar.vue'
import MultiReplyModal from './MultiReplyModal.vue'
import {
  store, contactThread, sendReply, retryReply, togglePin, toggleMute, closeChat, STATUS_TEXT,
  platformName, CHANNEL_PLAN, CHANNELS, QUICK_REPLIES, fetchSuggestions, sendFileTo,
  deleteThreadItem, recallThreadItem, deleteConversationByKey, clearAllMessages, traceOf,
  toggleAutoreply, sendStickerTo, getDraft, saveDraft, aiInsight, loadAiInsight, aiTypeText,
  levelOf, sendToFriend, setQuote, clearQuote, toggleMessageTodo, markMessages,
  messagesOfContact, ensureThread, convName, openChat, openPrivateChatWith,
} from '../store'
import { bg } from '../prefs'
import { BUILTIN_STICKERS, customStickers, stickerDataUrl } from '../stickers'
import { wxEmoji } from '../wxEmoji'
import { setAvatar, fileToAvatarDataUrl } from '../avatars'
import { openPipChat, pipSupported } from '../pip'

/* 共用同一个聊天面板：主区域直接渲染；独立小窗传 contactKey + floatMode。
   这样小窗里发送、引用、待办、已读、删除、表情、文件、AI 建议等能力与原来完全一致。 */
const props = defineProps({
  contactKey: { type: String, default: '' },
  floatMode: { type: Boolean, default: false },
})
const emit = defineEmits(['close', 'popout'])
const isFloat = computed(() => !!props.floatMode)
const activeKey = computed(() => props.contactKey || store.currentContactKey)

/* 表情分组（微信那种分类），共 100+ 个 */
const EMOJI_GROUPS = [
  {
    key: 'common', name: '常用',
    list: [
      '😀', '😄', '😁', '😊', '🙂', '😉', '😍', '🥰', '😘', '😜',
      '🤪', '😎', '🤗', '🤔', '😅', '😂', '🥲', '😭', '😤', '😴',
      '🤯', '🥳', '🤩', '🙃', '😇', '🤐', '😬', '🫠',
    ],
  },
  {
    key: 'gesture', name: '手势',
    list: [
      '👍', '👎', '👌', '✌️', '🤝', '🙏', '👏', '🙌', '💪', '👋',
      '🫡', '🤙', '👊', '✊', '🖐️', '🤚', '🫰', '☝️', '👉', '👈',
      '🫶', '🤞', '🤟', '👀',
    ],
  },
  {
    key: 'mood', name: '心情',
    list: [
      '❤️', '🧡', '💛', '💚', '💙', '💜', '🖤', '🤍', '💔', '💯',
      '🔥', '✨', '⭐', '🌙', '☀️', '🌈', '❄️', '💧', '🎉', '🎊',
      '🥂', '🎈', '💐', '🌸',
    ],
  },
  {
    key: 'work', name: '工作',
    list: [
      '✅', '❌', '⚠️', '❗', '❓', '📌', '📎', '📝', '📅', '⏰',
      '📊', '📈', '📉', '💡', '🔍', '📁', '📤', '📥', '🔗', '💻',
      '📱', '⌨️', '🖨️', '🧾', '📋', '🗂️', '🖇️', '🔖',
    ],
  },
  {
    key: 'life', name: '生活',
    list: [
      '☕', '🍵', '🍰', '🍜', '🍚', '🍎', '🚗', '🚇', '✈️', '🏠',
      '🎁', '🎂', '🌹', '🌻', '🐱', '🐶', '⚽', '🎮', '🎵', '📷',
      '🎬', '🏃', '🧘', '🛌',
    ],
  },
]

const emojiGroup = ref('common')
const activeGroup = computed(() => EMOJI_GROUPS.find(g => g.key === emojiGroup.value) || EMOJI_GROUPS[0])

const IMG_RE = /\.(png|jpe?g|gif|webp|bmp|svg)\s*$/i

const draft = ref('')
const sending = ref(false)
const threadBox = ref(null)
const panelOpen = ref(false)
const panelTab = ref('emoji')     // emoji | sticker
const suggestions = ref([])
const loadingSuggest = ref(false)
const fileInput = ref(null)
const avatarInput = ref(null)
const voiceOn = ref(false)
const traceVisible = ref(false)
const previewVisible = ref(false)
const previewSrc = ref('')
const previewName = ref('')

let voiceRec = null

// 从联系人点进来的「新会话」：还没有消息，用占位对象渲染头部与输入框
const isNewChat = computed(() => !props.contactKey && !!store.draftContact && store.currentId === 'new:' + store.draftContact.key)

const anchor = computed(() => {
  // 独立小窗：锚点固定为这个会话最新一条消息，不跟随主界面 currentId 变化
  if (props.contactKey) {
    const msgs = messagesOfContact(props.contactKey)
    return msgs[0] || null
  }
  // 主界面：只要当前会话已经有消息，锚点就取该会话最新一条（不是打开时记下的旧 currentId），
  // 否则新消息到达后网页再回复，回复会挂到旧消息上，气泡顺序错乱。
  const isDraftNew = String(store.currentId || '').startsWith('new:')
  if (!isDraftNew && store.currentContactKey) {
    const latest = messagesOfContact(store.currentContactKey)[0]
    if (latest) return latest
  }
  const m = store.messages.find(x => x.id === store.currentId)
  if (m) return m
  const d = store.draftContact
  if (d && store.currentId === 'new:' + d.key) {
    return {
      id: store.currentId, platform: d.platform, sender: d.name, chat: d.chat,
      time: '', content: '', status: 'received', unread: false, pinned: false, muted: false,
    }
  }
  return null
})
const bubbles = computed(() => (activeKey.value ? contactThread(activeKey.value) : []))
const plan = computed(() => (anchor.value ? (CHANNEL_PLAN[anchor.value.platform] || CHANNEL_PLAN.dingtalk) : CHANNEL_PLAN.dingtalk))
const traceItems = computed(() => (anchor.value ? traceOf(anchor.value.id) : []))
const lv = computed(() => levelOf(anchor.value))

/* 未读分隔线：插在本次打开时第一条未读消息的气泡之前（只在主区域显示） */
const dividerIndex = computed(() => {
  if (props.contactKey) return -1
  const d = store.unreadDivider
  if (!d || d.key !== activeKey.value || !d.mids.length) return -1
  return bubbles.value.findIndex(b => d.mids.includes(b._mid))
})

function statusText(s) { return STATUS_TEXT[s] || s }
// 个人微信 RPA / 企业微信智能机器人没有平台撤回接口，只能隐藏本机记录
const LOCAL_RECALL_PLATFORMS = ['wecom', 'wechat']
function isLocalOnlyRecall(b) { return LOCAL_RECALL_PLATFORMS.includes(b && b._platform) }
function recallLabel(b) {
  return isLocalOnlyRecall(b)
    ? '（已在本机隐藏，平台不支持撤回，对方仍可见原消息）'
    : '（已撤回一条消息）'
}
function sendStatusText(b) {
  if (b.recalled) return isLocalOnlyRecall(b) ? '仅本机隐藏' : '已撤回'
  if (b.sendStatus === 'sending') return '发送中…'
  if (b.sendStatus === 'sent') return '已发送'
  if (b.sendStatus === 'synced') return '已同步到平台'
  if (b.sendStatus === 'failed') return '发送失败'
  return ''
}

/* 群聊气泡：换成这条消息真正的发言人做头像 / 显示昵称（旧版全用会话锚点）。
   历史个人微信消息没记到发言人时（sender == 群名），头像/昵称统一用「群成员」，
   不再把群名当成人名，避免名称错乱。 */
function bubblePeer(b) {
  const an = anchor.value
  const platform = (b && b._platform) || (an && an.platform)
  if (!an) return { platform, sender: '对方' }
  const isGroup = (an.chatType || an.chat_type) === 'group'
  let name = (b && b._sender) || ''
  if (!name || (isGroup && name === an.chat)) {
    name = isGroup ? '群成员' : convName(an)
  }
  return { platform, sender: name }
}
function showSenderName(b) {
  if (!b || b.from === 'me') return false
  const an = anchor.value
  if (!an || (an.chatType || an.chat_type) !== 'group') return false
  // 历史个人微信消息未记录发言人时（sender == 群名）宁可不显示，也不把群名当人名
  return !!b._sender && b._sender !== an.chat && b._sender !== '群成员'
}

function isImage(b) {
  // 有 fileId 且是图片扩展名，或文本是微信的「[图片]/[表情]」占位（后端已附 fileId）都按图渲染
  const txt = (b.text || '').trim()
  return !!(b.localUrl || (b.fileId && (IMG_RE.test(txt) || /^📎?\s*\[(图片|表情)\]/.test(txt) || txt === '[图片]' || txt === '[表情]')))
}
function fileName(b) { return (b.text || '').replace(/^\s*📎?\s*/, '').replace(/^\[文件\]\s*/, '') }
function fileUrl(fid, download) { return `/api/files/${fid}${download ? '?download=1' : ''}` }

/* ---------- 头像更换（点击会话头像上传图片，本地保存并全局生效） ---------- */
function pickAvatar() {
  if (avatarInput.value) avatarInput.value.click()
}
async function onAvatarPicked(e) {
  const f = e.target.files && e.target.files[0]
  e.target.value = ''
  if (!f || !anchor.value) return
  try {
    const url = await fileToAvatarDataUrl(f)
    setAvatar(anchor.value.platform, convName(anchor.value), url)
    message.success('头像已更换')
  } catch (err) {
    message.error((err && err.message) || '头像更换失败')
  }
}

/* ---------- 关闭 / 弹出独立小窗 ---------- */
function onClose() {
  if (isFloat.value) emit('close')
  else closeChat()
}
function onPopout() {
  const key = activeKey.value
  if (!key) return
  if (!pipSupported()) {
    message.info('当前浏览器不支持系统置顶小窗，已改为网页内小窗；请用 Edge / Chrome 打开本页面')
    emit('popout', key)
    return
  }
  openPipChat(key).catch((e) => {
    message.error('打开置顶小窗失败：' + ((e && e.message) || e))
  })
}

/* ---------- 输入区 / 输入框拖拽缩放 ----------
   · 输入区顶部横杠：上下拖动调整整个输入区高度（也就是输入框高度）
   · 输入框右下角小三角：可同时拖动改宽高
   尺寸存本地，刷新后保留；双击握柄恢复默认。 */
const SIZE_KEY = 'umc_input_size_vue'
function loadInputSize() {
  try {
    const s = JSON.parse(localStorage.getItem(SIZE_KEY) || '{}')
    return { h: Number(s.h) || 84, w: Number(s.w) || 0 }
  } catch { return { h: 84, w: 0 } }
}
const inputSize = reactive(loadInputSize())
function saveInputSize() {
  try { localStorage.setItem(SIZE_KEY, JSON.stringify({ h: inputSize.h, w: inputSize.w })) } catch { /* ignore */ }
}
const taStyle = computed(() => ({ height: inputSize.h + 'px', width: '100%' }))
const taWrapStyle = computed(() => (inputSize.w
  ? { flex: `0 0 ${inputSize.w}px`, width: inputSize.w + 'px' }
  : { flex: '1 1 0' }))

function _zoom() {
  const z = parseFloat(document.body.style.zoom || '1')
  return Number.isFinite(z) && z > 0 ? z : 1
}
function startAreaResize(e) {
  e.preventDefault()
  const z = _zoom()
  const startY = e.clientY
  const startH = inputSize.h
  const onMove = (ev) => {
    inputSize.h = Math.round(Math.min(560, Math.max(56, startH - (ev.clientY - startY) / z)))
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    document.body.classList.remove('ta-resizing')
    saveInputSize()
  }
  document.body.classList.add('ta-resizing')
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
function startTaResize(e) {
  e.preventDefault()
  e.stopPropagation()
  const z = _zoom()
  const startX = e.clientX
  const startY = e.clientY
  const startH = inputSize.h
  const wrap = e.target.closest('.ta-wrap')
  const row = wrap ? wrap.parentElement : null
  const startW = inputSize.w || (wrap ? wrap.getBoundingClientRect().width / z : 320)
  const maxW = row ? Math.max(220, row.getBoundingClientRect().width / z - 96) : 1200
  const onMove = (ev) => {
    inputSize.h = Math.round(Math.min(560, Math.max(56, startH + (ev.clientY - startY) / z)))
    inputSize.w = Math.round(Math.min(maxW, Math.max(180, startW + (ev.clientX - startX) / z)))
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    document.body.classList.remove('ta-resizing')
    saveInputSize()
  }
  document.body.classList.add('ta-resizing')
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
function resetInputSize() {
  inputSize.h = 84
  inputSize.w = 0
  saveInputSize()
}

/* ---------- 输入 ---------- */
function append(text) {
  draft.value = draft.value ? draft.value + ' ' + text : text
}

/* 最近使用的表情（存本地，最多 8 个） */
const RECENT_KEY = 'umc_recent_emoji_vue'
function loadRecent() {
  try {
    const a = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]')
    return Array.isArray(a) ? a.slice(0, 8) : []
  } catch { return [] }
}
const recentEmojis = ref(loadRecent())

function appendEmoji(e) {
  draft.value = draft.value + e
  const arr = recentEmojis.value.filter(x => x !== e)
  arr.unshift(e)
  recentEmojis.value = arr.slice(0, 8)
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(recentEmojis.value)) } catch { /* ignore */ }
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
  const quoteSnapshot = store.quote   // sendReply 会把 store.quote 清掉，失败时要还回来

  let res
  try {
    if (isNewChat.value) {
      // 新会话：走「给联系人发消息」，成功后把会话切到真实消息上
      const d = store.draftContact
      res = await sendToFriend({
        platform: d.platform, sender: d.name, chat: d.chat,
        to_id: d.ext_id || '', text,
      })
      if (res && res.ok) {
        store.draftContact = null
        // 优先定位这条单聊，不能误命中同名发送人在群里的历史消息
        const target = store.messages.find(m => m.platform === d.platform && m.sender === d.name && m.chatType === 'p2p')
          || store.messages.find(m => m.platform === d.platform && m.sender === d.name)
        if (target) openChat(target.id)
        else { store.currentId = null; store.currentContactKey = null }
      }
    } else {
      res = await sendReply(anchor.value.id, text)
    }
  } catch (e) {
    res = { ok: false, reason: (e && e.message) || '发送失败' }
  } finally {
    // 无论成功、失败还是异常都必须复位，否则按钮会一直转圈「发送中」
    sending.value = false
  }

  if (res && res.ok) {
    if (res.duplicate) message.info('60 秒内重复内容已自动去重，未重复发送')
    else message.success('已发送')
  }
  else message.error((res && res.reason) || '发送失败')
  scrollBottom()
  // 发送失败时把引用保留回来，方便直接改一改再发
  if (!(res && res.ok) && quoteSnapshot) store.quote = quoteSnapshot
}

/* ---------- 一键回复多人（同一条内容发给多个会话） ---------- */
const multiOpen = ref(false)
const multiQuote = ref(null)
function openMultiReply(bubble) {
  if (bubble && bubble._mid) {
    const an = anchor.value
    multiQuote.value = {
      from: bubble.from === 'me' ? 'me' : (bubble._sender || (an ? convName(an) : '对方')),
      text: (bubble.text || '').slice(0, 120),
    }
  } else {
    multiQuote.value = null
  }
  multiOpen.value = true
}

/* ---------- 引用回复 / 加入待办 ---------- */
function onQuote(b) {
  setQuote(b)
  message.success('已引用，输入框里写你的回复')
}
function onToggleTodo(b) {
  const mid = b._mid
  const msg = store.messages.find(m => m.id === mid)
  toggleMessageTodo(mid, !(msg && msg.is_todo)).then(r => {
    if (r.ok) message.success(r.is_todo ? '已加入待办' : '已取消待办')
    else message.error(r.reason || '操作失败')
  })
}
function isTodo(b) {
  const msg = store.messages.find(m => m.id === b._mid)
  return !!(msg && msg.is_todo)
}

/* 单条消息的已读 / 未读：_mid 是这条消息本身，不是会话 */
function isUnread(b) {
  const msg = store.messages.find(m => m.id === b._mid)
  return !!(msg && msg.unread)
}
async function onToggleUnread(b) {
  const next = !isUnread(b)   // 当前未读 → 标已读；当前已读 → 拉回未读
  const r = await markMessages([b._mid], next)
  if (!r.ok) message.error(r.reason || '操作失败')
  else message.success(next ? '已标为未读' : '已标为已读')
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

/* 群聊里对方发的消息才显示「私聊」入口（单聊/自己发的/非钉飞企平台不显示） */
function canPrivateChat(b) {
  if (!b || b.from !== 'them' || b._local || b.recalled) return false
  const msg = store.messages.find(m => m.id === b._mid)
  if (!msg) return false
  if (!['dingtalk', 'feishu', 'wecom'].includes(msg.platform)) return false
  return (msg.chatType || msg.chat_type) !== 'p2p'
}

/* 从群聊发言人发起私聊：解析平台个人ID后进入单聊新会话（或打开已有单聊） */
async function onPrivateChat(b) {
  const msg = store.messages.find(m => m.id === b._mid)
    || { platform: b._platform, sender: b._sender }
  const r = await openPrivateChatWith(msg)
  if (!r || !r.ok) { message.error((r && r.reason) || '无法发起私聊'); return }
  if (r.opened) openChat(r.id)
  else message.success(`已打开与「${msg.sender || b._sender}」的私聊，输入内容即可发送`)
  scrollBottom()
}

async function onRecall(b) {
  const localOnly = isLocalOnlyRecall(b) || LOCAL_RECALL_PLATFORMS.includes(anchor.value && anchor.value.platform)
  Modal.confirm({
    title: localOnly ? '仅在本机隐藏这条消息？' : '撤回这条消息？',
    content: localOnly
      ? '该平台（个人微信 RPA / 企业微信智能机器人）没有撤回接口：只会在本机隐藏，对方客户端仍能看到原消息。'
      : '记录会保留并标记为「已撤回」，平台侧同步撤回。',
    okText: localOnly ? '仅本机隐藏' : '撤回',
    onOk: async () => {
      const r = await recallThreadItem(b)
      if (!r.ok) {
        message.error(r.reason || '撤回失败')
      } else if (r.platformSynced === false || r.warning) {
        message.warning(r.warning || '已在本机标记，平台原消息未撤回')
      } else {
        message.success('已撤回并同步到平台')
      }
    },
  })
}

function onDeleteConv() {
  const name = anchor.value ? convName(anchor.value) : '该'
  const key = activeKey.value
  Modal.confirm({
    title: `删除与「${name}」的聊天对话？`,
    content: '该对话下的全部消息记录（含附件）会一并删除，且不可恢复；平台上的原始聊天记录不受影响。',
    okText: '删除',
    okType: 'danger',
    cancelText: '取消',
    onOk: async () => {
      const r = await deleteConversationByKey(key, anchor.value)
      if (r.ok) message.success(`已删除与「${name}」的聊天对话`)
      else message.error(r.reason || '删除失败')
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
function openPreview(src, name) {
  previewSrc.value = src
  previewName.value = name || '图片预览'
  previewVisible.value = true
}
function downloadPreview() {
  const a = document.createElement('a')
  a.href = previewSrc.value.startsWith('data:') ? previewSrc.value : previewSrc.value + '?download=1'
  a.download = previewName.value || 'image.png'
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
  if (!r.ok) { message.error('设置失败，后端不可达'); return }
  if (checked && r.ai_ready === false) {
    message.warning(`已开启，但 ${r.ai_reason || 'AI 服务不可用'}`, 6)
  } else {
    message.success(checked ? '已开启 AI 自动回复' : '已关闭 AI 自动回复')
  }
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

/* ---------- 表情包 ---------- */
async function onSendSticker(s) {
  if (!anchor.value) return
  panelOpen.value = false
  sending.value = true
  const res = await sendStickerTo(anchor.value.id, s)
  sending.value = false
  if (res.ok) message.success('表情已发送')
  else message.error(res.reason || '表情发送失败')
  scrollBottom()
}

/* ---------- 草稿：切换会话不丢 ---------- */
let draftTimer = null
watch(draft, (v) => {
  if (!activeKey.value) return
  clearTimeout(draftTimer)
  draftTimer = setTimeout(() => saveDraft(activeKey.value, v), 300)
})
watch(activeKey, (k) => {
  draft.value = getDraft(k)
  panelOpen.value = false
  scrollBottom()
}, { immediate: true })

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

/* ---------- 截屏发送 ----------
   网页没有系统级截屏权限，用 getDisplayMedia 让用户自己选窗口/屏幕，
   抓一帧画到 canvas 转 PNG；先给预览，确认后才真正发送。
   只在安全上下文（localhost / https）可用，Chrome / Edge 支持。 */
const shotVisible = ref(false)
const shotUrl = ref('')
const shotBlob = ref(null)
const shotting = ref(false)

async function captureShot() {
  if (!anchor.value) return
  if (isNewChat.value) { message.info('先发一条消息建立会话，再截屏'); return }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
    message.info('当前浏览器不支持截屏，请用 Chrome / Edge 打开本页')
    return
  }
  shotting.value = true
  let stream = null
  try {
    stream = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: 30 }, audio: false })
    const video = document.createElement('video')
    video.srcObject = stream
    video.muted = true
    video.playsInline = true
    await video.play()
    await new Promise(r => setTimeout(r, 200))   // 首帧可能还是黑的
    const w = video.videoWidth || 1280
    const h = video.videoHeight || 720
    const canvas = document.createElement('canvas')
    canvas.width = w
    canvas.height = h
    canvas.getContext('2d').drawImage(video, 0, 0, w, h)
    const blob = await new Promise(res => canvas.toBlob(res, 'image/png'))
    if (!blob) throw new Error('生成图片失败')
    if (shotUrl.value) URL.revokeObjectURL(shotUrl.value)
    shotBlob.value = blob
    shotUrl.value = URL.createObjectURL(blob)
    shotVisible.value = true
  } catch (e) {
    if (e && (e.name === 'NotAllowedError' || e.name === 'AbortError')) message.info('已取消截屏')
    else message.error('截屏失败：' + ((e && e.message) || e))
  } finally {
    shotting.value = false
    if (stream) stream.getTracks().forEach(t => t.stop())
  }
}

function closeShot() {
  shotVisible.value = false
  if (shotUrl.value) { URL.revokeObjectURL(shotUrl.value); shotUrl.value = '' }
  shotBlob.value = null
}

function shotName() {
  return `截图_${new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)}.png`
}

function downloadShot() {
  if (!shotUrl.value) return
  const a = document.createElement('a')
  a.href = shotUrl.value
  a.download = shotName()
  a.click()
}

async function sendShot() {
  if (!shotBlob.value || !anchor.value) return
  const file = new File([shotBlob.value], shotName(), { type: 'image/png' })
  sending.value = true
  const res = await sendFileTo(anchor.value.id, file)
  sending.value = false
  if (res && res.ok) {
    message.success('截图已发送')
    closeShot()
  } else {
    message.error((res && res.reason) || '截图发送失败')
  }
  scrollBottom()
}

function scrollBottom() {
  nextTick(() => { if (threadBox.value) threadBox.value.scrollTop = threadBox.value.scrollHeight })
}

watch(() => store.currentId, scrollBottom)
watch(() => (anchor.value && anchor.value.id) || '', scrollBottom)
watch(() => bubbles.value.length, scrollBottom)

// 当前会话里只要出现还没有 thread 的消息（WebSocket 实时推送、或刷新后新增），
// 就补拉它的气泡数据；否则列表显示有「5」，气泡区却是空的。
watch(
  () => {
    const key = activeKey.value
    if (!key) return ''
    return messagesOfContact(key).map(m => m.id).join(',')
  },
  () => {
    const key = activeKey.value
    if (!key || store.demo) return
    messagesOfContact(key).forEach(m => {
      if (!store.threads[m.id]) ensureThread(m.id)
    })
  },
  { immediate: true }
)

// 打开会话就让 AI 给这条消息做一次分类（接口不可用时前端规则兜底）
watch(() => (anchor.value && anchor.value.id) || '', (id) => { if (id) loadAiInsight(id) }, { immediate: true })

onMounted(() => {
  // 演示/截图用：&panel=sticker 直接展开表情包面板
  const p = new URLSearchParams(location.search).get('panel')
  if (p === 'sticker' || p === 'emoji') {
    panelOpen.value = true
    panelTab.value = p
  }
})
</script>
