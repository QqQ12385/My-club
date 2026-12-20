<template>
  <div class="app-shell">
    <!-- 顶栏 -->
    <div class="topbar">
      <div class="brand">
        <span class="brand-mark">消</span>
        <div>
          <div class="brand-title">统一消息中心</div>
          <div class="brand-sub">多平台连接器 · 一个入口处理所有消息</div>
        </div>
      </div>

      <div class="topbar-mid">
        <a-input
          ref="searchRef"
          v-model:value="store.keyword"
          placeholder="搜索发送人、消息内容…"
          allow-clear
          class="search-box"
        >
          <template #suffix>
            <span class="kbd">Ctrl K</span>
          </template>
        </a-input>
      </div>

      <div class="topbar-right">
        <PrefsPanel />

        <a-button size="small" class="tb-btn" title="应用连接" @click="store.page = 'apps'">
          <ApiOutlined />
          <span>应用连接</span>
          <b class="tb-count">{{ connectedApps }}/{{ store.apps.length }}</b>
        </a-button>

        <a-button size="small" class="tb-btn" title="功能说明" @click="store.page = 'help'">
          <QuestionCircleOutlined />
          <span>功能说明</span>
        </a-button>

        <a-dropdown placement="bottomRight" :trigger="['click']">
          <a-button size="small" class="tb-btn tb-more" title="更多">
            <MoreOutlined />
          </a-button>
          <template #overlay>
            <a-menu @click="onMore">
              <a-menu-item key="export">
                <DownloadOutlined /> 导出记录
              </a-menu-item>
              <a-menu-item key="clear">
                <DeleteOutlined /> 清空聊天记录
              </a-menu-item>
            </a-menu>
          </template>
        </a-dropdown>

        <div class="user-chip" @click="store.page = 'profile'">
          <span class="u-av">
            <img v-if="selfPic" :src="selfPic" alt="我的头像" />
            <template v-else>{{ (store.user?.name || '?').slice(0, 1) }}</template>
          </span>
          <div>
            <b>{{ store.user?.name || store.user?.cnName || '我的资料' }}</b>
            <i>{{ store.user?.role || '用户' }}</i>
          </div>
        </div>
      </div>
    </div>

    <!-- 主体：左侧目录 + 右侧整页 -->
    <div class="nav-body">
      <nav
        class="nav-toc"
        :class="{ collapsed: store.navCollapsed }"
        :style="store.navCollapsed ? null : { width: panelWidths.nav + 'px' }"
      >
        <div class="nav-head">
          <span v-if="!store.navCollapsed" class="nav-title">目录</span>
          <button class="nav-toggle" :title="store.navCollapsed ? '展开目录' : '收起目录'" @click="store.navCollapsed = !store.navCollapsed">
            {{ store.navCollapsed ? '›' : '‹' }}
          </button>
        </div>
        <a
          v-for="n in NAV"
          :key="n.key"
          class="nav-item"
          :class="{ active: store.page === n.key }"
          :title="n.name"
          @click="store.page = n.key"
        >
          <span class="no">{{ n.no }}</span>
          <span class="nm">{{ n.name }}</span>
          <b v-if="n.count !== undefined">{{ n.count }}</b>
        </a>
        <div class="nav-conn" :title="wsLabel">
          <i class="dot" :style="{ background: store.wsState === 'connected' ? 'var(--primary)' : '#c9924a' }"></i>
          <span v-if="!store.navCollapsed">{{ wsLabel }}</span>
        </div>
      </nav>
      <div v-if="!store.navCollapsed" class="col-resizer" title="拖动调节目录宽度" @mousedown="startDrag('nav', $event)"></div>

      <main class="nav-content">
        <!-- 01 消息：页内保留 筛选 / 列表 / 会话 三栏 -->
        <div v-if="store.page === 'messages'" class="page-msg">
          <Sidebar :width="panelWidths.side" />
          <div v-if="!store.sideCollapsed" class="col-resizer" title="拖动调节筛选栏宽度" @mousedown="startDrag('side', $event)"></div>

          <div class="list-pane" :style="{ width: panelWidths.list + 'px' }">
            <div class="list-head">
              <div class="list-tabs">
                <div class="list-tab" :class="{ active: store.tab === 'messages' }" @click="store.tab = 'messages'">
                  消息<span class="n">{{ matchedCount }}</span>
                </div>
                <div class="list-tab" :class="{ active: store.tab === 'todos' }" @click="store.tab = 'todos'">
                  待办<span class="n">{{ todoOpen }}</span>
                </div>
                <div class="list-tab" :class="{ active: store.tab === 'contacts' }" @click="openContacts">
                  联系人<span class="n">{{ store.contacts.length }}</span>
                </div>
              </div>
              <a-button v-if="store.tab !== 'contacts'" size="small" type="text" @click="onClearAll">清空记录</a-button>
              <a-button v-if="store.tab !== 'contacts'" size="small" type="text" @click="markAllRead">全部已读</a-button>
            </div>

            <div class="list-scroll">
              <ConvList v-if="store.tab === 'messages'" />
              <TodoPanel v-else-if="store.tab === 'todos'" />
              <ContactsPanel v-else />
            </div>
          </div>
          <div class="col-resizer" title="拖动调节会话列表宽度" @mousedown="startDrag('list', $event)"></div>

          <div v-if="!store.currentId" class="msg-empty">
            <div class="empty-inner">
              <InboxOutlined class="empty-ico" />
              <div class="empty-title">选择左侧一条会话开始回复</div>
              <div class="empty-tip">回复会自动转换成对方平台的格式，发送状态再回流原平台</div>

              <div class="empty-actions">
                <a-button size="small" @click="store.page = 'todos'">待办 {{ todoOpen }}</a-button>
                <a-button size="small" @click="store.page = 'overview'">工作台概览</a-button>
                <a-button size="small" type="text" @click="store.tab = 'contacts'">联系人 {{ store.contacts.length }}</a-button>
              </div>

              <div class="empty-recent">
                <div class="er-head">
                  未读消息 <b>{{ unread }}</b> 条
                  <span v-if="recentUnread.length">· 点一条直接打开</span>
                </div>
                <div
                  v-for="m in recentUnread"
                  :key="m.id"
                  class="er-item"
                  @click="openChat(m.id)"
                >
                  <span class="er-dot" :style="{ background: platColor(m.platform) }"></span>
                  <span class="er-name">{{ convName(m) }}</span>
                  <span class="er-text">{{ m.content }}</span>
                  <span class="er-time">{{ m.time }}</span>
                </div>
                <div v-if="!recentUnread.length" class="er-none">没有未读消息，都处理完了</div>
              </div>
            </div>
          </div>
          <ChatPanel v-else @popout="openFloatChat" />
        </div>

        <!-- 06 工作台概览 -->
        <OverviewPanel v-else-if="store.page === 'overview'" />

        <!-- 02 待办 -->
        <div v-else-if="store.page === 'todos'" class="page-card">
          <div class="page-head">
            <b>待办事项</b>
            <span>带【待办】标记的消息自动入列；也可以在下面输入框里自己添加</span>
          </div>
          <div class="page-body"><TodoPanel /></div>
        </div>

        <!-- 03 联系人 -->
        <div v-else-if="store.page === 'contacts'" class="page-card">
          <div class="page-head">
            <b>联系人</b>
            <span>站内好友与平台联系人，可直接发消息</span>
          </div>
          <div class="page-body"><ContactsPanel /></div>
        </div>

        <!-- 04 应用连接 -->
        <AppsView v-else-if="store.page === 'apps'" @close="store.page = 'messages'" />

        <!-- 05 个人资料 -->
        <ProfileView
          v-else-if="store.page === 'profile'"
          @close="store.page = 'messages'"
          @openUsers="store.page = 'users'"
        />

        <UsersView v-else-if="store.page === 'users'" @close="store.page = 'profile'" />

        <!-- 07 运行监控（高可用 / 投递留痕） -->
        <MonitorView v-else-if="store.page === 'monitor'" />

        <!-- 06 功能说明 -->
        <HelpView v-else-if="store.page === 'help'" @close="store.page = 'messages'" />
      </main>
    </div>

    <!-- 独立聊天小窗（双击会话弹出；固定后切页面也不被遮挡） -->
    <FloatChats />
  </div>
</template>

<script setup>
import { computed, onMounted, onBeforeUnmount, ref } from 'vue'
import { message, Modal } from 'ant-design-vue'
import {
  ApiOutlined, QuestionCircleOutlined, MoreOutlined, DownloadOutlined,
  DeleteOutlined, InboxOutlined,
} from '@ant-design/icons-vue'
import Sidebar from '../components/Sidebar.vue'
import ConvList from '../components/ConvList.vue'
import ChatPanel from '../components/ChatPanel.vue'
import TodoPanel from '../components/TodoPanel.vue'
import OverviewPanel from '../components/OverviewPanel.vue'
import ContactsPanel from '../components/ContactsPanel.vue'
import AppsView from './AppsView.vue'
import ProfileView from './ProfileView.vue'
import UsersView from './UsersView.vue'
import HelpView from './HelpView.vue'
import MonitorView from './MonitorView.vue'
import PrefsPanel from '../components/PrefsPanel.vue'
import FloatChats from '../components/FloatChats.vue'
import { openFloatChat } from '../floats'
import { selfAvatar } from '../avatars'
import { store, matchMessage, todoList, refreshAll, loadAutoreply, loadContacts, clearAllMessages, panelWidths, saveWidths, openChat, unreadCount, ensureThread, refreshThread, convName, belongsToCurrentUser, applyRecall, contactKeyOf } from '../store'
import { connectWS } from '../api'
import { exportUrl } from '../api'
import { markRead } from '../api'

let socket = null

const wsLabel = computed(() => {
  if (store.wsState === 'connected') return '已连接后端 · 实时刷新'
  if (store.wsState === 'demo') return '演示模式 · 本地数据'
  return '连接中…'
})

const NAV = computed(() => [
  { key: 'messages', no: '01', name: '消息', count: store.messages.filter(matchMessage).length },
  { key: 'todos', no: '02', name: '待办', count: todoList().filter(t => !t.done).length },
  { key: 'contacts', no: '03', name: '联系人', count: store.contacts.length },
  { key: 'apps', no: '04', name: '应用连接', count: `${connectedApps.value}/${store.apps.length}` },
  { key: 'profile', no: '05', name: '个人资料' },
  { key: 'overview', no: '06', name: '工作台概览' },
  // 高可用不是文档里的名词：熔断器、通道评分、逐跳投递留痕、Outbox 全在这页
  { key: 'monitor', no: '07', name: '运行监控' },
])

const connectedApps = computed(() => store.apps.filter(a => a.connected).length)
const matchedCount = computed(() => store.messages.filter(matchMessage).length)
const todoOpen = computed(() => todoList().filter(t => !t.done).length)
const unread = computed(() => unreadCount())
const selfPic = computed(() => selfAvatar())

// 空状态里给的「最近未读」快捷入口
const recentUnread = computed(() =>
  store.messages.filter(m => m.unread && !m.muted).slice(0, 3)
)
function platColor(p) {
  return `var(--dot-${p}, #8d9199)`
}

/* 搜索框快捷键 */
const searchRef = ref(null)
function onKeydown(e) {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    const input = searchRef.value && searchRef.value.input
    if (input) input.focus()
  }
}

/* 更多菜单 */
function onMore({ key }) {
  if (key === 'export') exportMessages()
  if (key === 'clear') onClearAll()
}

const wsText = computed(() => {
  if (store.wsState === 'connected') return '已连接后端 · 实时刷新'
  if (store.wsState === 'demo') return '后端未连接 · 本地数据'
  return '连接中…'
})
const wsClass = computed(() => (store.wsState === 'connected' ? 'ok' : 'warn'))

async function markAllRead() {
  // 必须落库：只改前端内存的话一刷新全变回未读（之前踩过）
  try {
    await markRead({ all: true })
    store.messages.forEach(m => { m.unread = false })
    message.success('已全部标为已读')
  } catch (e) {
    message.error(e.message || '操作失败')
  }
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

function exportMessages() {
  if (store.demo) { message.info('演示模式无导出数据，接后端后可用'); return }
  window.open(exportUrl(), '_blank')
}

function openContacts() {
  store.tab = 'contacts'
  loadContacts()
}

/* ---------- 拖拽调节栏宽 ---------- */
const LIMITS = {
  nav: [140, 300],
  side: [180, 340],
  list: [260, 560],
}

function startDrag(which, e) {
  e.preventDefault()
  const startX = e.clientX
  const startW = panelWidths[which]
  const [min, max] = LIMITS[which]
  const onMove = (ev) => {
    const w = Math.min(max, Math.max(min, startW + (ev.clientX - startX)))
    panelWidths[which] = Math.round(w)
  }
  const onUp = () => {
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
    document.body.classList.remove('col-resizing')
    saveWidths()
  }
  document.body.classList.add('col-resizing')
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

function handleWs(payload) {
  if (!payload || !payload.type) return
  if (payload.type === 'new_message' && payload.data) {
    const msg = payload.data
    // WS 是全员广播：站内消息「对方视角那份」/ 其他账号的消息不属于当前登录人，直接忽略
    if (!belongsToCurrentUser(msg)) return
    if (!store.messages.some(m => m.id === msg.id)) {
      const selfMsg = msg.platform === 'wechat' && msg.sender === '我'
      store.messages.unshift({ ...msg, _ws: true, unread: selfMsg ? false : msg.unread !== false })
      // 实时推送只给了消息本身，没有 thread；不补拉的话列表能看到新消息，
      // 当前会话气泡区却渲染不出来（比如飞书发来的「5」只出现在会话预览里）。
      ensureThread(msg.id)
      // 当前打开的会话收到新消息：回复锚点跟着切到最新这条，避免回复挂到旧消息上
      if (store.tab === 'messages' && store.currentContactKey
          && contactKeyOf(msg) === store.currentContactKey) {
        store.currentId = msg.id
      }
      store.freshId = msg.id            // 让新消息那行闪一下
      if (!selfMsg) {
        message.info(`收到新消息：${convName(msg)}`)
        setTimeout(() => { if (store.freshId === msg.id) store.freshId = null }, 1800)
      }
    }
  } else if (payload.type === 'thread_update' && payload.data) {
    // 自己微信里发出的消息 / 后端追加入 thread：刷新该会话气泡
    if (payload.data.id) refreshThread(payload.data.id)
  } else if (payload.type === 'msg_recalled' && payload.data) {
    // 平台侧（钉钉/飞书）撤回事件：同步把本地消息/气泡置为已撤回
    const mid = payload.data.id
    if (!mid) return
    applyRecall(mid)
    refreshThread(mid).catch(() => {})
  } else if (payload.type === 'msg_updated' && payload.data) {
    // 后台 AI 分类结果回来（消息先上屏，分类稍后到）：补一下类型角标
    const m = store.messages.find(x => x.id === payload.data.id)
    if (m && payload.data.type) m.type = payload.data.type
  } else if (payload.type === 'status_update' && payload.data) {
    const m = store.messages.find(x => x.id === payload.data.id)
    if (m) m.status = payload.data.status
  }
}

/* 窄屏兜底：窗口变窄自动收起侧栏，不跟用户抢空间 */
function onResize() {
  const w = window.innerWidth
  if (w < 1180) store.sideCollapsed = true
  if (w < 980) store.navCollapsed = true
}

onMounted(async () => {
  onResize()
  window.addEventListener('resize', onResize)
  window.addEventListener('keydown', onKeydown)

  if (store.demo) return   // 演示模式不拉接口、不连 WS
  await refreshAll()
  loadAutoreply()
  loadContacts()
  socket = connectWS(handleWs, (state) => { store.wsState = state }, () => {
    // 断线重连（后端重启 / 网络恢复）后补拉一次：断线期间的新消息不会漏
    refreshAll().catch(() => { /* 忽略 */ })
    loadAutoreply()
  })
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  window.removeEventListener('keydown', onKeydown)
  try { socket && socket.close() } catch { /* ignore */ }
})
</script>
