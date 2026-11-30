/* ===== store.js — 全局状态与业务动作（不碰 DOM） ===== */
import { reactive } from 'vue'
import * as api from './api'

export const PLATFORMS = {
  all: { name: '全部' },
  wechat: { name: '微信', short: '微' },
  dingtalk: { name: '钉钉', short: '钉' },
  feishu: { name: '飞书', short: '飞' },
  user: { name: '站内好友', short: '友' },
}

export const STATUS_TEXT = {
  received: '已接收',
  processing: '处理中',
  sending: '发送中',
  replied: '已回复',
  synced: '已同步',
  failed: '发送失败',
}

// 每个平台的主备通道计划（与原版一致）
export const CHANNEL_PLAN = {
  dingtalk: { primary: 'api', backup: 'rpa' },
  feishu: { primary: 'api', backup: 'rpa' },
  wechat: { primary: 'rpa', backup: 'api' },
  user: { primary: 'api', backup: 'rpa' },
}

export const CHANNELS = {
  api: { name: 'API 接口', short: 'API' },
  rpa: { name: 'RPA 采集', short: 'RPA' },
}

// 快捷回复模板（与原版一致）
export const QUICK_REPLIES = [
  '收到，马上处理',
  '好的，我看下回复你',
  '已安排，稍后同步结果',
  '这个需要我再确认一下',
  '没问题，按原计划推进',
]

const TODO_DONE_KEY = 'umc_todo_done_vue'
const CUSTOM_TODO_KEY = 'umc_custom_todos_vue'
// 面板宽度（可拖拽调宽，存本地）
const WIDTH_KEY = 'umc_panel_widths_vue'

function loadWidths() {
  try {
    const w = JSON.parse(localStorage.getItem(WIDTH_KEY) || '{}')
    return { nav: w.nav || 186, side: w.side || 236, list: w.list || 330 }
  } catch {
    return { nav: 186, side: 236, list: 330 }
  }
}
export const panelWidths = reactive(loadWidths())
export function saveWidths() {
  try { localStorage.setItem(WIDTH_KEY, JSON.stringify({ ...panelWidths })) } catch { /* ignore */ }
}

function loadCustomTodos() {
  try { return JSON.parse(localStorage.getItem(CUSTOM_TODO_KEY) || '[]') } catch { return [] }
}
function saveCustomTodos() {
  try { localStorage.setItem(CUSTOM_TODO_KEY, JSON.stringify(store.customTodos)) } catch { /* ignore */ }
}

export const store = reactive({
  token: '',
  loggedIn: false,
  user: null,

  messages: [],
  apps: [],
  threads: {},          // msgId -> 气泡数组
  currentId: null,          // 当前会话锚点消息（最新一条）
  currentContactKey: null,  // 当前会话：平台|发送人
  traces: {},               // msgId -> [{step, detail, time}]
  contacts: [],             // 站内好友通讯录
  tab: 'messages',      // messages | todos（消息页内的列表切换）
  page: 'messages',     // 左侧目录当前页：messages | todos | contacts | apps | profile | overview | help
  view: null,           // 兼容旧字段，已由 page 取代
  navCollapsed: false,  // 左侧目录收起
  sideCollapsed: false, // 消息页筛选栏收起
  freshId: null,        // 刚推来的消息 id（列表行闪一下）

  filter: 'all',
  statusFilter: 'all',
  keyword: '',

  wsState: 'connecting', // connecting | connected | demo
  demo: false,           // 演示数据模式（不调后端、不覆盖本地数据）
  faultPending: false,   // 故障演练：下一次发送注入失败
  autoreply: false,      // AI 自动回复开关
  loading: false,
  sending: false,
  error: '',

  todoDone: loadTodoDone(),
  customTodos: loadCustomTodos(),   // 自己手动添加的待办
})

function loadTodoDone() {
  try { return JSON.parse(localStorage.getItem(TODO_DONE_KEY) || '[]') } catch { return [] }
}
function saveTodoDone() {
  try { localStorage.setItem(TODO_DONE_KEY, JSON.stringify(store.todoDone)) } catch { /* ignore */ }
}

/* ---------- 派生数据 ---------- */
export function isAlertUnread(m) {
  return !!m.unread && !m.muted
}

export function matchMessage(m) {
  if (store.filter !== 'all' && m.platform !== store.filter) return false
  const s = store.statusFilter
  if (s === 'unread' && !m.unread) return false
  if (s === 'pending' && !(m.status === 'received' || m.status === 'processing')) return false
  if (s === 'done' && !(m.status === 'replied' || m.status === 'synced')) return false
  if (store.keyword) {
    const k = store.keyword.toLowerCase()
    if (!(m.sender || '').toLowerCase().includes(k) && !(m.content || '').toLowerCase().includes(k)) return false
  }
  return true
}

export function visibleMessages() {
  const list = store.messages.filter(matchMessage)
  const pinned = list.filter(m => m.pinned)
  const rest = list.filter(m => !m.pinned)
  return { pinned, rest }
}

export function todoList() {
  // 所有进来的消息都生成待办（撤回除外）；AI 已自动回复的也保留，等人确认后才算完成
  const fromMsg = store.messages
    .filter(m => m.type !== 'recall')
    .map(m => ({ ...m, done: store.todoDone.includes(m.id) }))
  const manual = store.customTodos.map(t => ({
    ...t,
    done: store.todoDone.includes(t.id),
    platform: 'custom',
    sender: '我添加的',
    type: 'custom',
  }))
  return [...manual, ...fromMsg].sort((a, b) => Number(a.done) - Number(b.done))
}

export function unreadCount() {
  return store.messages.filter(isAlertUnread).length
}

export function repliedCount() {
  return store.messages.filter(m => m.status === 'replied' || m.status === 'synced').length
}

export function platformDot(p) {
  return `var(--dot-${p})`
}

/* ---------- 动作：登录 ---------- */
export function applyAuth(token, user) {
  api.setToken(token)
  store.token = token
  store.user = user
  store.loggedIn = true
  store.demo = false
}

export async function doLogin(account, password) {
  store.error = ''
  const data = await api.login(account, password)
  api.setToken(data.token)
  store.token = data.token
  store.user = data.user
  store.loggedIn = true
  store.demo = false
  await refreshAll()
}

export async function doLogout() {
  try { await api.logout() } catch { /* ignore */ }
  api.setToken('')
  store.token = ''
  store.loggedIn = false
  store.demo = false
  store.user = null
  store.messages = []
  store.threads = {}
  store.currentId = null
  store.view = null
  store.tab = 'messages'
}

/* ---------- AI 自动回复开关 ---------- */
export async function loadAutoreply() {
  if (store.demo) return
  try {
    const r = await api.getAutoreply()
    store.autoreply = !!(r && (r.enabled || r.value === '1' || r.on))
  } catch { /* 忽略 */ }
}

export async function toggleAutoreply(enabled) {
  store.autoreply = enabled
  if (store.demo) return { ok: true }
  try {
    await api.setAutoreply(enabled)
    return { ok: true }
  } catch {
    return { ok: false }
  }
}

/* ---------- 通讯录（站内好友 / 平台联系人） ---------- */
export async function loadContacts() {
  if (store.demo) return
  try { store.contacts = (await api.fetchContacts()) || [] } catch { store.contacts = [] }
}

export async function loadDirectory() {
  if (store.demo) {
    return [
      { account: 'gary', name: '高远', role: 'admin' },
      { account: 'lin', name: '林晓', role: 'user' },
      { account: 'zhou', name: '周敏', role: 'user' },
    ]
  }
  try { return (await api.userDirectory()) || [] } catch { return [] }
}

export async function addFriend(payload) {
  if (store.demo) {
    store.contacts.push({
      id: Date.now(),
      platform: payload.platform,
      name: payload.name || payload.chat,
      chat: payload.chat || '',
    })
    return { ok: true }
  }
  const r = await api.addContact(payload)
  await loadContacts()
  return r
}

export async function removeFriend(id) {
  if (store.demo) {
    store.contacts = store.contacts.filter(c => c.id !== id)
    return { ok: true }
  }
  const r = await api.deleteContact(id)
  await loadContacts()
  return r
}

export async function sendToFriend(payload) {
  if (store.demo) {
    // 演示模式：本地落一条消息，模拟发送成功
    const text = payload.text
    const isUser = payload.platform === 'user'
    const id = 'demo-' + Date.now()
    store.messages.unshift({
      id,
      platform: payload.platform,
      sender: isUser ? payload.sender : (payload.sender || payload.chat),
      chat: payload.chat,
      convId: isUser ? `user:${payload.chat}` : '',
      time: nowTime(),
      day: 'today',
      type: 'text',
      content: text,
      status: 'replied',
      unread: false,
      pinned: false,
      muted: false,
    })
    store.threads[id] = [{
      id: 'b' + Date.now(), from: 'me', text, time: nowTime(), sendStatus: 'synced',
      channel: isUser ? 'internal' : 'api',
    }]
    return { ok: true }
  }
  const r = await api.sendToContact(payload)
  if (r && r.ok) await refreshAll()
  return r
}

/* ---------- 动作：拉数据 ---------- */
export async function refreshAll() {
  store.loading = true
  try {
    const [msgRes, apps, me] = await Promise.all([
      api.fetchMessages().catch(() => ({ messages: [] })),
      api.fetchApps().catch(() => []),
      api.fetchMe().catch(() => null),
    ])
    store.messages = msgRes.messages || []
    store.apps = apps || []
    if (me) store.user = me
    if (store.currentId && !store.messages.some(m => m.id === store.currentId)) {
      store.currentId = null
    }
  } finally {
    store.loading = false
  }
}

/* ---------- 会话模型：同一「平台 + 发送人」合并成一个会话 ---------- */
export function contactKeyOf(m) {
  // 站内会话按 convId（user:对方账号）聚合，避免拆成两个幽灵联系人
  if (m.platform === 'user' && m.convId) return m.convId
  return `${m.platform}|${m.sender}`
}

export function messagesOfContact(key) {
  return store.messages.filter(m => contactKeyOf(m) === key)
}

/* 合并后的气泡：该联系人每条消息的 thread 按旧→新拼接，带 _mid/_idx 便于定位 */
export function contactThread(key) {
  const msgs = messagesOfContact(key).slice().reverse()
  const merged = []
  msgs.forEach(m => {
    (store.threads[m.id] || []).forEach((t, idx) => {
      merged.push({ ...t, _mid: m.id, _idx: idx })
    })
  })
  return merged
}

export function currentContact() {
  return store.currentContactKey || null
}

export async function openChat(id) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg) return
  const key = contactKeyOf(msg)
  const msgs = messagesOfContact(key)
  store.tab = 'messages'
  store.currentContactKey = key
  store.currentId = msgs[0] ? msgs[0].id : id   // 锚点取最新一条
  msgs.forEach(m => { if (m.unread) m.unread = false })
  await Promise.all(msgs.map(m => ensureThread(m.id)))
}

export async function ensureThread(mid) {
  if (store.threads[mid]) return
  try {
    const rows = await api.fetchThread(mid)
    store.threads[mid] = (rows || []).map(t => ({
      id: t.id,
      from: t.from === 'me' ? 'me' : 'them',
      text: t.text,
      time: t.time,
      sendStatus: t.sendStatus || (t.from === 'me' ? 'synced' : undefined),
      channel: t.channel || undefined,
      fileId: t.fileId || undefined,
    }))
  } catch {
    store.threads[mid] = []
  }
}

export function closeChat() {
  store.currentId = null
  store.currentContactKey = null
}

export function togglePin(id) {
  const m = store.messages.find(x => x.id === id)
  if (m) m.pinned = !m.pinned
}

export function toggleMute(id) {
  const m = store.messages.find(x => x.id === id)
  if (m) m.muted = !m.muted
}

/* ---------- 状态流转记录（前端 trace，与原版一致） ---------- */
export function addTrace(mid, step, detail) {
  if (!store.traces[mid]) store.traces[mid] = []
  store.traces[mid].push({ step, detail, time: nowTime() })
}

export function traceOf(mid) {
  if (!store.traces[mid]) {
    const m = store.messages.find(x => x.id === mid)
    store.traces[mid] = [{ step: '已接收', detail: `来自 ${platformName(m?.platform)}（${m?.sender || '—'}）`, time: m?.time || nowTime() }]
  }
  return store.traces[mid]
}

/* ---------- 删除 / 撤回 / 清空（与原版一致） ---------- */
export async function deleteThreadItem(bubble) {
  if (!bubble) return
  const arr = store.threads[bubble._mid]
  if (arr) arr.splice(bubble._idx, 1)
  if (bubble.id) {
    try { await api.deleteThread(bubble.id) } catch { /* 后端不可达仅前端移除 */ }
  }
}

export async function recallThreadItem(bubble) {
  if (!bubble || !bubble._mid) return { ok: false }
  try {
    const data = await api.recallMessage(bubble._mid)
    if (data && data.ok === false) return { ok: false, reason: '撤回失败' }
  } catch (e) {
    if (!store.demo) return { ok: false, reason: '撤回失败：后端不可达' }
  }
  const msg = store.messages.find(m => m.id === bubble._mid)
  if (msg) { msg.type = 'recall'; msg.content = '（已撤回一条消息）' }
  const arr = store.threads[bubble._mid]
  if (arr) arr.forEach(x => { x.recalled = true })
  return { ok: true }
}

export function applyRecall(mid) {
  const msg = store.messages.find(m => m.id === mid)
  if (!msg) return
  msg.type = 'recall'
  msg.content = '（对方撤回了一条消息）'
  const arr = store.threads[mid]
  if (arr) arr.forEach(t => { t.recalled = true })
}

export async function deleteContactConversation() {
  const key = store.currentContactKey
  if (!key) return { ok: false }
  const anchor = store.messages.find(m => m.id === store.currentId)
  if (!anchor) return { ok: false }
  try {
    await api.deleteContactConv(anchor.platform, anchor.sender)
  } catch { /* 后端不可达也继续清前端 */ }
  const mids = messagesOfContact(key).map(m => m.id)
  store.messages = store.messages.filter(m => contactKeyOf(m) !== key)
  mids.forEach(id => { delete store.threads[id]; delete store.traces[id] })
  closeChat()
  return { ok: true, sender: anchor.sender }
}

export async function clearAllMessages() {
  try {
    const data = await api.clearMessages()
    if (data && data.ok === false) return { ok: false }
  } catch { /* 继续清前端 */ }
  store.messages = []
  store.threads = {}
  store.traces = {}
  closeChat()
  return { ok: true }
}

/* ---------- 手动同步（平台 → 统一入口） ---------- */
export async function manualSync(platform, sender, chat, content) {
  try {
    const r = await api.collectorSync(platform, sender, chat, content)
    if (r && r.ok) {
      if (!r.duplicated) await refreshAll()
      return { ok: true, duplicated: !!r.duplicated }
    }
    return { ok: false, reason: '同步失败' }
  } catch (e) {
    return { ok: false, reason: e.message || '同步失败，后端不可达' }
  }
}

/* ---------- 动作：发送回复 ---------- */
export async function sendReply(id, text) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg || !text.trim()) return { ok: false, reason: '内容为空' }

  const plan = CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk
  const channel = plan.primary
  const thread = store.threads[id] || (store.threads[id] = [])
  const bubble = {
    id: 'local-' + Date.now(),
    from: 'me',
    text,
    time: nowTime(),
    sendStatus: 'sending',
    channel,
  }
  thread.push(bubble)

  // 演示模式：本地模拟发送闭环（发送中 → 已发送 → 已同步）
  if (store.demo) {
    await new Promise(r => setTimeout(r, 600))
    bubble.sendStatus = 'sent'
    msg.status = 'replied'
    await new Promise(r => setTimeout(r, 900))
    bubble.sendStatus = 'synced'
    msg.status = 'synced'
    return { ok: true, channel }
  }

  try {
    // 故障演练：把标记随请求发给后端，后端在主通道注入一次失败
    const fault = !!store.faultPending
    store.faultPending = false
    const data = await api.replyMessage(id, { text, channel, fault })
    if (data && data.ok) {
      bubble.sendStatus = 'sent'
      bubble.channel = data.channel || channel
      msg.status = data.status || 'replied'
      addTrace(id, '已回复', `${channel === 'api' ? 'API' : 'RPA'} 通道发送成功：${text}`)
      return { ok: true, channel: bubble.channel }
    }
    bubble.sendStatus = 'failed'
    bubble.failReason = (data && data.reason) || '发送失败'
    msg.status = 'failed'
    addTrace(id, '发送失败', bubble.failReason)
    return { ok: false, reason: bubble.failReason, bubble }
  } catch (e) {
    bubble.sendStatus = 'failed'
    bubble.failReason = e.message || '网络错误'
    msg.status = 'failed'
    addTrace(id, '发送失败', bubble.failReason)
    return { ok: false, reason: bubble.failReason, bubble }
  }
}

/* 失败重试：same = 原通道重发；useBackup = 切到备用通道 */
export async function retryReply(id, bubble, useBackup) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg) return { ok: false }
  const plan = CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk
  const channel = useBackup
    ? (bubble.channel === plan.primary ? plan.backup : plan.primary)
    : (bubble.channel || plan.primary)
  bubble.sendStatus = 'sending'
  bubble.channel = channel
  addTrace(id, '重试发送', useBackup ? `主通道失败，切换至 ${channel.toUpperCase()} 重发` : `在 ${channel.toUpperCase()} 上重试`)

  if (store.demo) {
    await new Promise(r => setTimeout(r, 700))
    bubble.sendStatus = 'synced'
    msg.status = 'synced'
    addTrace(id, '重试成功 · 已同步', `经 ${channel.toUpperCase()} 通道送达`)
    return { ok: true }
  }

  try {
    const data = await api.replyMessage(id, { text: bubble.text, channel, fault: false })
    if (data && data.ok) {
      bubble.sendStatus = 'sent'
      bubble.channel = data.channel || channel
      msg.status = data.status || 'replied'
      return { ok: true }
    }
    bubble.sendStatus = 'failed'
    bubble.failReason = (data && data.reason) || '重试失败'
    return { ok: false }
  } catch (e) {
    bubble.sendStatus = 'failed'
    bubble.failReason = e.message || '网络错误'
    return { ok: false }
  }
}

/* ---------- 动作：待办 ---------- */
export function toggleTodo(id) {
  const i = store.todoDone.indexOf(id)
  const nowDone = i < 0
  if (i >= 0) store.todoDone.splice(i, 1)
  else store.todoDone.push(id)
  saveTodoDone()

  // 勾选完成时把消息处理状态回流到「已同步」，形成 待办→回流 的闭环
  if (nowDone) {
    const msg = store.messages.find(m => m.id === id)
    if (msg && msg.status !== 'synced') {
      const prev = msg.status || 'received'
      msg.status = 'synced'
      addTrace(id, '已同步到平台', `待办已完成，处理状态回流原平台（${prev} → synced）`)
    }
  }
}

// 手动新增一条自己的待办
export function addTodo(text) {
  const content = (text || '').trim()
  if (!content) return null
  const item = {
    id: 'todo-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6),
    content,
    time: nowTime(),
    createdAt: new Date().toISOString(),
  }
  store.customTodos.unshift(item)
  saveCustomTodos()
  return item
}

export function removeTodo(id) {
  const i = store.customTodos.findIndex(t => t.id === id)
  if (i >= 0) {
    store.customTodos.splice(i, 1)
    saveCustomTodos()
  }
  const j = store.todoDone.indexOf(id)
  if (j >= 0) {
    store.todoDone.splice(j, 1)
    saveTodoDone()
  }
}

/* ---------- 动作：应用连接 ---------- */
export async function loadApps() {
  if (store.demo) return          // 演示模式保留本地 DEMO_APPS，不要被空结果覆盖
  store.apps = (await api.fetchApps().catch(() => [])) || []
}

export async function connectPlatform(key) {
  const r = await api.connectApp(key)
  await loadApps()
  return r
}

export async function disconnectPlatform(key) {
  const r = await api.disconnectApp(key)
  await loadApps()
  return r
}

export async function testPlatform(key) {
  return api.testApp(key)
}

export async function switchPlatformChannel(key, primary) {
  const r = await api.switchChannel(key, primary)
  await loadApps()
  return r
}

/* ---------- 动作：AI 建议 / 文件发送 ---------- */
export async function fetchSuggestions(id) {
  if (store.demo) {
    return ['收到，我看一下马上回你', '这个需要和团队确认，稍后同步', '可以，按你说的推进']
  }
  try {
    const r = await api.aiSuggest(id)
    return (r && r.suggestions) || []
  } catch {
    return []
  }
}

export async function sendFileTo(id, file) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg) return { ok: false }
  const thread = store.threads[id] || (store.threads[id] = [])
  const bubble = {
    id: 'file-' + Date.now(),
    from: 'me',
    text: '📎 [文件] ' + file.name,
    time: nowTime(),
    sendStatus: 'sending',
    channel: (CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk).primary,
  }
  thread.push(bubble)

  if (store.demo) {
    await new Promise(r => setTimeout(r, 700))
    bubble.sendStatus = 'synced'
    msg.status = 'synced'
    return { ok: true }
  }

  try {
    await api.uploadFile(id, file)
    bubble.sendStatus = 'sent'
    msg.status = 'replied'
    return { ok: true }
  } catch (e) {
    bubble.sendStatus = 'failed'
    bubble.failReason = e.message || '文件发送失败'
    return { ok: false, reason: bubble.failReason }
  }
}

/* ---------- 演示模式（后端未启动时也能看界面） ---------- */
const DEMO_MESSAGES = [
  { id: 'd1', platform: 'dingtalk', sender: '技术群-小陈', chat: '技术群', time: '09:41', day: 'today', type: 'text', content: '测试环境已经部署好了，接口文档我更新在群里了，你看下有没有问题。', status: 'received', unread: true, pinned: true, muted: false },
  { id: 'd2', platform: 'feishu', sender: '产品组-李工', chat: '产品组', time: '09:12', day: 'today', type: 'text', content: '原型第二版我看过了，会话面板那块的信息层级可以再收一下。', status: 'processing', unread: true, pinned: false, muted: false },
  { id: 'd3', platform: 'wechat', sender: '客户-王总', chat: '王总', time: '08:58', day: 'today', type: 'text', content: '上次说的合同条款我们内部讨论过了，有两处要修改，方便今天通话吗？', status: 'received', unread: true, pinned: false, muted: false },
  { id: 'd4', platform: 'feishu', sender: '系统通知', chat: '系统通知', time: '08:50', day: 'today', type: 'todo', content: '【待办】本月报销单截止本周五，请提交差旅票据。', status: 'processing', unread: false, pinned: false, muted: false },
  { id: 'd5', platform: 'dingtalk', sender: '运维-老赵', chat: '运维群', time: '昨天 18:20', day: 'yesterday', type: 'todo', content: '【待办】线上服务今晚 22:00 例行升级，请关注监控告警。', status: 'replied', unread: false, pinned: false, muted: true },
  { id: 'd6', platform: 'wechat', sender: '市场部-周姐', chat: '周姐', time: '昨天 15:02', day: 'yesterday', type: 'text', content: '下周展会的物料清单我发你了，确认下数量。', status: 'synced', unread: false, pinned: false, muted: false },
]

const DEMO_APPS = [
  { key: 'dingtalk', connected: true, account: 'gary@xingchen-tech.com', org: '星辰科技 · 钉钉组织', last_sync: '09:41', success_rate: '100%', note: '企业内部机器人 · Stream 双向收发' },
  { key: 'feishu', connected: true, account: '飞书自建应用', org: '飞书组织 · 长连接接入', last_sync: '09:12', success_rate: '99.2%', note: '企业自建应用 · WebSocket 长连接' },
  { key: 'wechat', connected: true, account: 'wxid_gary_1024', org: '个人微信 · RPA 接入', last_sync: '08:58', success_rate: '98.7%', note: 'RPA 界面自动化采集' },
]

export function enterDemo() {
  store.user = {
    name: '高远', cnName: '高远', role: '系统管理员', dept: '技术部',
    org: '星辰科技', staffNo: 'XC-1024', email: 'gary@xingchen-tech.com',
    phone: '138****1024', city: '深圳', tz: 'UTC+8', joinedAt: '2024-03-01',
    loginType: '账号密码登录', twoFactor: true,
    lastLogin: { time: '今天 09:30', device: 'Windows · Edge', ip: '192.168.1.24' },
  }
  store.messages = JSON.parse(JSON.stringify(DEMO_MESSAGES))
  store.apps = JSON.parse(JSON.stringify(DEMO_APPS))
  store.contacts = [
    { id: 1, platform: 'user', name: '林晓', chat: 'lin' },
    { id: 2, platform: 'user', name: '周敏', chat: 'zhou' },
    { id: 3, platform: 'dingtalk', name: '陈工', chat: '研发协作群' },
    { id: 4, platform: 'feishu', name: '李工', chat: '产品组' },
  ]
  store.threads = {
    d1: [
      { id: 't1', from: 'them', text: '接口文档我先按统一的字段写，平台差异放在连接器里处理。', time: '09:30' },
      { id: 't2', from: 'me', text: '可以，状态回流记得带上平台消息 ID，不然对不上。', time: '09:33', sendStatus: 'sent', channel: 'api' },
      { id: 't3', from: 'them', text: '测试环境已经部署好了，接口文档我更新在群里了，你看下有没有问题。', time: '09:41' },
    ],
    d3: [
      { id: 't4', from: 'them', text: '合同我先发你一份，条款你看下。', time: '昨天 16:20' },
      { id: 't5', from: 'me', text: '收到，我今天下午看完给你反馈。', time: '昨天 16:35', sendStatus: 'synced', channel: 'rpa' },
    ],
  }
  store.loggedIn = true
  store.demo = true
  store.wsState = 'demo'
}

/* ---------- 工具 ---------- */

export function nowTime() {
  const d = new Date()
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0')
}

export function avatarText(sender) {
  const s = (sender || '').replace(/[-－—]/g, '')
  return s.slice(-2) || '?'
}

export function platformName(p) {
  return (PLATFORMS[p] || { name: p }).name
}
