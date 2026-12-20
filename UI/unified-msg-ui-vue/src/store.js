/* ===== store.js — 全局状态与业务动作（不碰 DOM） ===== */
import { reactive } from 'vue'
import * as api from './api'
import { stickerToFile } from './stickers'

export const PLATFORMS = {
  all: { name: '全部' },
  wechat: { name: '微信', short: '微' },
  dingtalk: { name: '钉钉', short: '钉' },
  feishu: { name: '飞书', short: '飞' },
  wecom: { name: '企业微信', short: '企' },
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

/* 列表里给用户看的状态（聊天语义），把后端 5 个流水线状态压成 4 个：
   未读 / 待回复 / 已回复 / 发送失败
   后端原始状态仍在「状态流转」弹窗里完整可见，不丢信息 */
export function displayStatus(m) {
  if (!m) return { key: 'pending', text: '待回复' }
  if (m.status === 'failed') return { key: 'failed', text: '发送失败' }
  if (m.unread) return { key: 'unread', text: '未读' }
  if (m.status === 'replied' || m.status === 'synced') return { key: 'replied', text: '已回复' }
  return { key: 'pending', text: '待回复' }
}

// 每个平台的主备通道计划（与原版一致）
export const CHANNEL_PLAN = {
  dingtalk: { primary: 'api', backup: 'rpa' },
  feishu: { primary: 'api', backup: 'rpa' },
  wechat: { primary: 'rpa', backup: 'api' },
  // 企业微信走官方 API（aibot 长连接），没有 RPA 备选——受众不同，不能跨通道兜底
  wecom: { primary: 'api', backup: '' },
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
// 置顶 / 免打扰（后端没有对应接口，存本地）
const PIN_KEY = 'umc_pin_vue'
// 草稿（按会话存）
const DRAFT_KEY = 'umc_drafts_vue'

function loadPinState() {
  try { return JSON.parse(localStorage.getItem(PIN_KEY) || '{}') } catch { return {} }
}
function savePinState() {
  try { localStorage.setItem(PIN_KEY, JSON.stringify(store.pinState)) } catch { /* ignore */ }
}
function loadDrafts() {
  try { return JSON.parse(localStorage.getItem(DRAFT_KEY) || '{}') } catch { return {} }
}
function saveDrafts() {
  try { localStorage.setItem(DRAFT_KEY, JSON.stringify(store.drafts)) } catch { /* ignore */ }
}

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

  pinState: loadPinState(),   // msgId -> { pinned, muted }，本地持久化
  drafts: loadDrafts(),       // contactKey -> 草稿文本
  unreadDivider: null,        // { key, mids:[...] } 打开会话时的未读分隔线
  draftContact: null,         // 从联系人点进来的「新会话」占位（还没有消息）
  quote: null,                // 引用回复：{ mid, from, text } —— 对着会话里任意一条作答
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
  if (s === 'read' && m.unread) return false
  if (s === 'pending' && !(m.status === 'received' || m.status === 'processing')) return false
  if (s === 'done' && !(m.status === 'replied' || m.status === 'synced')) return false
  if (store.keyword) {
    const k = store.keyword.toLowerCase()
    if (!(m.sender || '').toLowerCase().includes(k) && !(m.content || '').toLowerCase().includes(k)) return false
  }
  return true
}

/* 会话列表：同一个对话只出一行（用户要求「同一个人只有一个对话」）。
   之前这里直接返回全部消息，一个人 15 条消息就渲染 15 行，
   每行还各自显示「N 条」，看起来像 15 个同名会话。
   - m：该会话最新一条（后端按新→旧返回，首条即最新），做预览/时间/头像/状态
   - count：该会话在当前筛选下的消息数
   - unread：剩余未读条数
   - pinned/muted：会话内任意一条为真即继承（历史的置顶是按消息 id 存的） */
export function visibleMessages() {
  const list = store.messages.filter(matchMessage)
  const map = new Map()
  for (const m of list) {
    const key = contactKeyOf(m)
    const row = map.get(key)
    if (!row) {
      map.set(key, {
        key,
        m,
        count: 1,
        unread: m.unread ? 1 : 0,
        pinned: !!m.pinned,
        muted: !!m.muted,
      })
    } else {
      row.count += 1
      if (m.unread) row.unread += 1
      if (m.pinned) row.pinned = true
      if (m.muted) row.muted = true
    }
  }
  const rows = [...map.values()]
  return {
    pinned: rows.filter(r => r.pinned),
    rest: rows.filter(r => !r.pinned),
  }
}

export function todoList() {
  const fromMsg = store.messages
    // 三条来源取「或」：老数据靠 type / 【待办】前缀，手动加入的靠 is_todo。
    // 保留前两条是为了让历史消息一条都不丢（交接文档明确要求）。
    .filter(m => m.is_todo || m.type === 'todo' || (m.content || '').startsWith('【待办】'))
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
    store.aiReady = r && r.ai_ready !== false
    store.aiReason = (r && r.ai_reason) || ''
  } catch { /* 忽略 */ }
}

export async function toggleAutoreply(enabled) {
  store.autoreply = enabled
  if (store.demo) return { ok: true }
  try {
    const r = await api.setAutoreply(enabled)
    store.aiReady = !(r && r.ai_ready === false)
    store.aiReason = (r && r.ai_reason) || ''
    return { ok: true, ai_ready: !(r && r.ai_ready === false), ai_reason: (r && r.ai_reason) || '' }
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
  let r
  try {
    r = await api.sendToContact(payload)
  } catch (e) {
    // 不要把异常抛给 ChatPanel：否则发送按钮的 loading 永远不会复位
    return { ok: false, reason: (e && e.message) || '发送失败：后端不可达' }
  }
  if (r && r.ok) await refreshAll()
  return r
}

/* 一键回复多人：同一条内容发给多个会话（后端逐个发送并返回每个目标的结果） */
export async function sendMultiReply(payload) {
  if (store.demo) {
    const results = (payload.targets || []).map(t => ({
      name: t.name || t.sender || t.chat || t.platform,
      platform: t.platform, ok: true,
      channel: t.platform === 'user' ? 'internal' : 'api',
    }))
    return { ok: true, total: results.length, success: results.length, failed: 0, results }
  }
  const r = await api.sendToContactsMulti(payload)
  if (r && r.success > 0) await refreshAll()
  return r
}

/* ---------- 动作：拉数据 ---------- */
let _refreshSeq = 0

export async function refreshAll() {
  const seq = ++_refreshSeq
  store.loading = true
  try {
    // 失败返回 null 而不是空数组：网络抖动/后端重启时绝不能把会话列表清空
    const [msgRes, apps, me] = await Promise.all([
      api.fetchMessages().catch(() => null),
      api.fetchApps().catch(() => null),
      api.fetchMe().catch(() => null),
    ])
    // 并发刷新（页面挂载 + WS 重连 + 多处调用）只让最后一次生效，避免旧快照覆盖新数据
    if (seq !== _refreshSeq) return
    if (me) store.user = me
    if (msgRes && Array.isArray(msgRes.messages)) {
      const server = msgRes.messages.filter(belongsToCurrentUser)
      const ids = new Set(server.map(m => m.id))
      // 刷新请求发出后才通过 WS 推来的新消息不在这次快照里，合并保留
      const pushed = store.messages.filter(m => m._ws && !ids.has(m.id))
      store.messages = [...pushed, ...server]
      applyPinState()
    }
    if (apps) store.apps = apps
    if (store.currentId && !store.messages.some(m => m.id === store.currentId)) {
      store.currentId = null
    }
  } finally {
    if (seq === _refreshSeq) store.loading = false
  }
}

/* ---------- 置顶 / 免打扰：本地持久化（后端无对应接口） ---------- */
export function applyPinState() {
  store.messages.forEach(m => {
    const s = store.pinState[m.id]
    if (s) {
      if (typeof s.pinned === 'boolean') m.pinned = s.pinned
      if (typeof s.muted === 'boolean') m.muted = s.muted
    }
  })
}

function setPinFlag(id, field, val) {
  const cur = store.pinState[id] || {}
  store.pinState[id] = { ...cur, [field]: val }
  savePinState()
}

/* ---------- 会话模型：同一「平台 + 发送人」合并成一个会话 ---------- */
export function contactKeyOf(m) {  // 站内会话按 convId（user:对方账号）聚合，避免拆成两个幽灵联系人
  // 兼容 snake_case（WS/旧接口可能只给 conv_id），否则同一群会被拆成两行会话
  const cid = m.convId || m.conv_id || ''
  if (m.platform === 'user' && cid) return cid
  // 个人微信 RPA 没有会话 ID：会话名（群名或对方名）是唯一稳定标识。
  // 必须放在 p2p 判断之前：自己发出的单聊消息 sender='我'，若按 sender 聚合
  // 会把同一个人拆成「连静雯」和「我」两个会话。
  if (m.platform === 'wechat' && m.chat && m.chat !== '单聊' && m.chat !== '飞书单聊') {
    return `${m.platform}|${m.chat}`
  }
  // 钉钉/飞书单聊：平台单聊会话 ID（飞书 oc_ / 钉钉 cid）与群聊同形，而且「联系人」
  // 入口没有会话 ID。单聊按「平台 + 对方显示名」聚合，这样从消息列表、从联系人、
  // 主动发出的首条消息都落到同一个对话，不会一个人拆成两个会话。
  if ((m.chatType || m.chat_type) === 'p2p') return `${m.platform}|${m.sender}`
  // 钉钉/飞书/企微群聊：一个会话 ID 就是一个群对话。
  // 钉钉 dws 全群消息通道的 convId 带「dws:g:」前缀，与机器人通道的同一个群
  // （cid 相同）要去掉前缀再聚合，避免同一个群在列表里出现两条会话。
  if (cid) {
    const normCid = cid.startsWith('dws:g:') ? cid.slice('dws:g:'.length) : cid
    return `${m.platform}|${normCid}`
  }
  return `${m.platform}|${m.sender}`
}

export function messagesOfContact(key) {
  return store.messages.filter(m => contactKeyOf(m) === key)
}

/* 合并后的气泡：把该会话所有消息的 thread 收在一起，按「真实发生顺序」排。
   以前是按消息分组渲染（每条消息后面紧跟它的回复），一旦网页回复挂在了旧消息上
   （用户回复时锚点还停在旧消息），回复气泡就会插到更新的对方消息前面。
   后端 thread 表自增 id 就是消息/回复入库的先后顺序，这里按 id 升序统一排，
   本地乐观气泡（id 为 local-xxx）没有数字 id，保持在最后。 */
export function contactThread(key) {
  const msgs = messagesOfContact(key)
  const merged = []
  msgs.forEach(m => {
    (store.threads[m.id] || []).forEach((t, idx) => {
      // 群聊里每条气泡带上它所属消息的发言人，气泡按人显示昵称与头像
      merged.push({ ...t, _mid: m.id, _idx: idx, _sender: m.sender || '', _platform: m.platform })
    })
  })
  merged.sort((a, b) => {
    const ai = Number(a.id), bi = Number(b.id)
    const an = Number.isFinite(ai), bn = Number.isFinite(bi)
    if (an && bn) return ai - bi
    if (an) return -1
    if (bn) return 1
    return 0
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

  // 未读分隔线：记住打开时哪些消息是未读的，再清标记
  const unreadMids = msgs.filter(m => m.unread).map(m => m.id)
  store.unreadDivider = unreadMids.length ? { key, mids: unreadMids } : null

  msgs.forEach(m => { if (m.unread) m.unread = false })
  // 已读要落库，否则刷新页面又变回未读（前端标记只适合演示）
  if (!store.demo && unreadMids.length) {
    api.markRead({ ids: unreadMids, unread: false }).catch(() => { /* 失败不阻塞打开会话 */ })
  }
  await Promise.all(msgs.map(m => ensureThread(m.id)))
}

/* ---------- 已读 / 未读：双向切换，且必须落库 ----------
   后端 POST /api/messages/read {ids, unread}
     unread=false → 标为已读；unread=true → 拉回未读
   先改本地让界面立刻响应，失败回滚，避免「看起来改了其实没存」。
   2026-12-14 加：会话行、消息气泡、侧栏筛选三处都共用这一条链路。 */
export async function markMessages(ids, unread) {
  const list = (ids || []).filter(Boolean)
  if (!list.length) return { ok: true, n: 0 }
  const rollback = []
  list.forEach((id) => {
    const m = store.messages.find(x => x.id === id)
    if (!m || !!m.unread === !!unread) return
    rollback.push({ id, prev: m.unread })
    m.unread = !!unread
  })
  if (store.demo) return { ok: true, n: rollback.length }
  try {
    const r = await api.markRead({ ids: list, unread: !!unread })
    return { ok: true, n: (r && r.updated) || rollback.length }
  } catch (e) {
    rollback.forEach(({ id, prev }) => {
      const m = store.messages.find(x => x.id === id)
      if (m) m.unread = prev
    })
    return { ok: false, reason: '后端不可达，已回滚（' + ((e && e.message) || '未知错误') + '）' }
  }
}

/* 整个会话标已读 / 未读：一个对话一个入口 */
export function markContactRead(key, unread) {
  return markMessages(messagesOfContact(key).map(m => m.id), unread)
}

/* 强制重新拉取某个会话的 thread（WS thread_update 时用：自己微信里发的消息
   由后端追加进 thread，网页需要刷新才能实时看到右侧气泡） */
export async function refreshThread(mid) {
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
      recalled: !!t.recalled,
      platformMsgId: t.platformMsgId || '',
      quoteText: t.quoteText || undefined,
      quoteFrom: t.quoteFrom || undefined,
    }))
  } catch {
    if (!store.threads[mid]) store.threads[mid] = []
  }
}

export async function ensureThread(mid) {
  if (store.threads[mid]) return
  await refreshThread(mid)
}

export function closeChat() {
  store.currentId = null
  store.currentContactKey = null
  store.unreadDivider = null
  store.draftContact = null
}

/* 联系人 → 会话 key（与 contactKeyOf 对齐） */
export function contactKeyOfContact(c) {
  if (!c) return ''
  return c.platform === 'user'
    ? `user:${c.chat || c.name}`
    : `${c.platform}|${c.name}`
}

/* 从联系人列表直接进聊天：已有会话就打开，没有就开一个「新会话」占位 */
export async function openContactChat(c) {
  if (!c) return
  const isUser = c.platform === 'user'
  const key = contactKeyOfContact(c)
  const isP2p = (m) => (m.chatType || m.chat_type) === 'p2p'
  const match = (m) => (isUser
    ? (m.platform === 'user' && (m.convId === key || m.sender === c.name))
    // 平台联系人是一个人：只匹配他的单聊，不能因为他在某个群发过言就把群聊当联系人会话打开
    : (m.platform === c.platform && m.sender === c.name && isP2p(m)))

  // 联系人可能从「03 联系人」整页点进来：那里没有三栏聊天区，
  // 不切回消息页的话右侧永远不会出现对话（点了像没反应）。
  const fromContactsPage = store.page === 'contacts'
  store.page = 'messages'
  const keepTab = (fromContactsPage || store.tab === 'contacts') ? 'contacts' : 'messages'

  let msgs = store.messages.filter(match)

  // 主列表只装最近 200 条，老会话（例如早期的站内消息）可能不在内存里。
  // 内存里找不到时，按这个联系人向后端补拉一次历史，避免明明有记录却显示空白新会话。
  if (!msgs.length && !store.demo) {
    try {
      const res = await api.fetchContactMessages(isUser
        ? { platform: c.platform, convId: key }
        : { platform: c.platform, sender: c.name })
      const extra = (res && res.messages) || []
      if (extra.length) {
        const known = new Set(store.messages.map(m => m.id))
        const fresh = extra.filter(m => !known.has(m.id) && belongsToCurrentUser(m))
        if (fresh.length) {
          store.messages = [...store.messages, ...fresh]
          applyPinState()
        }
        msgs = store.messages.filter(match)
      }
    } catch { /* 补拉失败不影响进入新会话占位 */ }
  }

  if (msgs.length) {
    store.draftContact = null
    openChat(msgs[0].id)
    store.tab = keepTab      // 从联系人进来的，左侧仍停在联系人列表
    return
  }

  store.tab = keepTab
  store.currentContactKey = key
  store.currentId = 'new:' + key
  store.unreadDivider = null
  store.draftContact = {
    platform: c.platform, name: c.name, chat: c.chat || c.name, key,
    // 通讯录里带出的个人 ID：钉钉 userId / 飞书 open_id，新会话首条消息靠它发出去
    ext_id: c.ext_id || c.extId || '',
  }
}

/* 从群聊里的某位发言人发起私聊：解析其平台个人ID（钉钉 userId / 飞书 open_id /
   企微 userid），已有单聊会话直接打开，没有就进入新会话占位（首条走 /contacts/send）。 */
export async function openPrivateChatWith(msg) {
  if (!msg) return { ok: false, reason: '未找到该消息' }
  const platform = msg.platform
  if (!['dingtalk', 'feishu', 'wecom'].includes(platform)) {
    return { ok: false, reason: '该平台暂不支持从群聊成员直接发起私聊' }
  }
  const name = (msg.sender || '').trim()
  if (!name || name === '我') return { ok: false, reason: '缺少发言人名称' }
  const key = `${platform}|${name}`
  // 已有该成员的私聊会话（联系人列表或历史消息里带 p2p），直接打开，不重复建占位
  const existing = store.messages.filter(m => m.platform === platform && m.sender === name
    && (m.chatType || m.chat_type) === 'p2p')
  if (existing.length) {
    store.page = 'messages'
    store.tab = 'messages'
    return { ok: true, opened: true, id: existing[0].id }
  }
  // 群消息入库时已带发送人平台 ID（钉钉 staffId / 飞书 open_id / 企微 userid），
  // 直接拿来当私聊收件人，不必再等通讯录权限或导入联系人
  let ext = (msg.senderUid || msg.sender_uid || '').trim()
  if (!ext && !store.demo) {
    try {
      const r = await api.resolveContact({ platform, name, msg_id: msg.id || '' })
      if (r && r.ok) ext = r.ext_id || ''
    } catch (e) {
      return { ok: false, reason: (e && e.message) || '解析成员ID失败：后端不可达' }
    }
  }
  if (!store.demo && !ext) {
    return { ok: false, reason: `未找到「${name}」的${platform === 'dingtalk' ? '钉钉' : platform === 'feishu' ? '飞书' : '企业微信'}账号ID，请先在「联系人」里导入通讯录` }
  }
  store.page = 'messages'
  store.tab = 'messages'
  store.currentContactKey = key
  store.currentId = 'new:' + key
  store.unreadDivider = null
  store.draftContact = { platform, name, chat: name, key, ext_id: ext }
  return { ok: true, opened: false, key }
}

export function togglePin(id) {
  const m = store.messages.find(x => x.id === id)
  if (!m) return
  m.pinned = !m.pinned
  setPinFlag(id, 'pinned', m.pinned)
}

export function toggleMute(id) {
  const m = store.messages.find(x => x.id === id)
  if (!m) return
  m.muted = !m.muted
  setPinFlag(id, 'muted', m.muted)
}

/* ---------- 草稿：切换会话不丢 ---------- */
export function getDraft(key) {
  return (key && store.drafts[key]) || ''
}

export function saveDraft(key, text) {
  if (!key) return
  if (text) store.drafts[key] = text
  else delete store.drafts[key]
  saveDrafts()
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
  if (!bubble) return { ok: false, reason: '没有选中消息' }
  const arr = store.threads[bubble._mid]
  const localOnly = !bubble.id || typeof bubble.id === 'string'
  // 先调后端删除；失败绝不在本地偷偷删掉（否则刷新又回来，看起来像没删成）
  if (!localOnly && !store.demo) {
    try {
      const r = await api.deleteThread(bubble.id)
      if (r && r.ok === false) return { ok: false, reason: r.reason || '删除失败' }
    } catch (e) {
      return { ok: false, reason: (e && e.message) || '删除失败：后端不可达' }
    }
  }
  if (arr) {
    const i = arr.findIndex(x => x && (x.id === bubble.id || (x.id == null && x.text === bubble.text && x.time === bubble.time)))
    if (i >= 0) arr.splice(i, 1)
  }
  return { ok: true }
}

export async function recallThreadItem(bubble) {
  if (!bubble || !bubble._mid) return { ok: false, reason: '消息尚未保存，稍后再试' }
  if (store.demo) {
    const arr = store.threads[bubble._mid]
    if (arr) arr.forEach(x => { if (x.id === bubble.id) x.recalled = true })
    return { ok: true }
  }
  if (!bubble.id || typeof bubble.id === 'string') {
    return { ok: false, reason: '这条消息没有平台回执ID（等待同步完成后再试）' }
  }
  let data
  try {
    // 撤回走气泡级接口：后端会先调钉钉/飞书撤回 API，成功后再标记本机
    data = await api.recallThread(bubble.id)
  } catch (e) {
    return { ok: false, reason: '撤回失败：' + ((e && e.message) || '后端不可达') }
  }
  if (!data || data.ok === false) {
    return { ok: false, reason: (data && (data.reason || data.detail)) || '撤回失败' }
  }
  const arr = store.threads[bubble._mid]
  if (arr) arr.forEach(x => { if (x.id === bubble.id) x.recalled = true })
  refreshThread(bubble._mid).catch(() => {})
  return { ok: true, platformSynced: data.platformSynced !== false, warning: data.warning || '' }
}

export function applyRecall(mid) {
  const msg = store.messages.find(m => m.id === mid)
  if (!msg) return
  msg.type = 'recall'
  msg.content = '（对方撤回了一条消息）'
  // 气泡级撤回状态由 refreshThread 从后端逐条拉取，不能把整个会话所有气泡都标成撤回
}

/* 删除整个聊天对话：按会话键（平台 + 会话 ID / 会话名 / 发送人）精确删，不误伤同名会话。
   只删本系统库里的记录与附件，平台原始聊天记录不受影响。 */
export async function deleteConversationByKey(key, anchorMsg) {
  if (!key) return { ok: false, reason: '未指定会话' }
  const anchor = anchorMsg || messagesOfContact(key)[0]
  if (!anchor) return { ok: false, reason: '未找到该会话' }
  let deleted = 0
  try {
    const r = await api.deleteConversation({
      platform: anchor.platform || '',
      conv_id: anchor.convId || '',
      chat: anchor.chat || '',
      sender: anchor.sender || '',
      chat_type: anchor.chatType || '',
    })
    if (r && r.ok === false) return { ok: false, reason: (r && (r.detail || r.reason)) || '删除失败' }
    deleted = Number(r?.deleted || 0)
  } catch (e) {
    if (!store.demo) return { ok: false, reason: e.message || '删除失败：后端不可达' }
  }
  const mids = messagesOfContact(key).map(m => m.id)
  store.messages = store.messages.filter(m => contactKeyOf(m) !== key)
  mids.forEach(id => { delete store.threads[id]; delete store.traces[id] })
  if (store.currentContactKey === key) closeChat()
  if (store.draftContact && store.draftContact.key === key) store.draftContact = null
  return { ok: true, deleted, sender: anchor.sender, chat: anchor.chat }
}

// 当前打开会话的删除（聊天面板右上角菜单用）
export async function deleteContactConversation() {
  const key = store.currentContactKey
  if (!key) return { ok: false, reason: '当前没有打开的会话' }
  const anchor = store.messages.find(m => m.id === store.currentId) || messagesOfContact(key)[0]
  return deleteConversationByKey(key, anchor)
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
export async function sendReply(id, text, quote) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg || !text.trim()) return { ok: false, reason: '内容为空' }
  // 个人微信已开启 RPA 发送（WECHAT_RPA_SEND_ENABLED=1）：走后端真实发送，
  // 后端仍有总闸兜底，若开关被关会返回明确原因。

  const plan = CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk
  const channel = plan.primary
  const thread = store.threads[id] || (store.threads[id] = [])
  const q = quote || store.quote
  // 必用 reactive 包装：直接改 push 进去的原始对象不会触发 Vue 更新，
  // 界面会永远停在「发送中…」——即使后端早已发送成功。
  const bubble = reactive({
    id: 'local-' + Date.now(),
    from: 'me',
    text,
    time: nowTime(),
    sendStatus: 'sending',
    channel,
    // 引用快照跟着气泡走：即使被引用那条之后被删，这段引用仍然可读
    quoteText: q ? (q.text || '') : undefined,
    quoteFrom: q ? (q.from === 'me' ? '我' : q.from) : undefined,
  })
  thread.push(bubble)
  store.quote = null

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
    const data = await api.replyMessage(id, {
      text, channel, fault,
      quote_text: bubble.quoteText || '',
      quote_from: bubble.quoteFrom || '',
    })
    if (data && data.ok) {
      bubble.sendStatus = 'sent'
      bubble.channel = data.channel || channel
      msg.status = data.status || 'replied'
      addTrace(id, '已回复', `${channel === 'api' ? 'API' : 'RPA'} 通道发送成功：${text}`)
      // 用后端真实记录刷新（带回数字 id / 平台回执ID，撤回才能同步平台）
      refreshThread(id).catch(() => {})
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

/* ---------- 引用回复 / 加入待办 ---------- */
export function setQuote(bubble) {
  if (!bubble) return
  store.quote = {
    mid: bubble._mid || '',
    from: bubble.from === 'me' ? 'me' : (bubble.quoteFrom || (store.messages
      .find(m => m.id === bubble._mid) || {}).sender || '对方'),
    text: (bubble.text || '').slice(0, 120),
  }
}
export function clearQuote() { store.quote = null }

/** 消息气泡「加入待办 / 取消待办」：调 PATCH，落库；响应式更新待办列表 */
export async function toggleMessageTodo(mid, next) {
  const msg = store.messages.find(m => m.id === mid)
  if (!msg) return { ok: false, reason: '消息不存在' }
  const want = typeof next === 'boolean' ? next : !msg.is_todo
  if (store.demo) {
    msg.is_todo = want
    return { ok: true, is_todo: want }
  }
  try {
    const data = await api.patchTodo(mid, want)
    if (data && data.ok) {
      msg.is_todo = !!data.is_todo
      return { ok: true, is_todo: msg.is_todo }
    }
    return { ok: false, reason: (data && data.reason) || '操作失败' }
  } catch (e) {
    return { ok: false, reason: e.message || '网络错误' }
  }
}

/* 失败重试：same = 原通道重发；useBackup = 切到备用通道 */
export async function retryReply(id, bubble, useBackup) {
  const msg = store.messages.find(m => m.id === id)
  if (!msg) return { ok: false }
  // 传进来的可能是 computed 合并出的副本，真正更新要用线程数组里的响应式对象
  const arr = store.threads[id] || (store.threads[id] = [])
  let live = arr.find(x => x && bubble && bubble.id && x.id === bubble.id)
  if (!live && bubble) {
    arr.push(reactive({ ...bubble }))
    live = arr[arr.length - 1]
  }
  if (!live) return { ok: false }
  const plan = CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk
  const channel = useBackup
    ? (live.channel === plan.primary ? plan.backup : plan.primary)
    : (live.channel || plan.primary)
  live.sendStatus = 'sending'
  live.channel = channel
  addTrace(id, '重试发送', useBackup ? `主通道失败，切换至 ${channel.toUpperCase()} 重发` : `在 ${channel.toUpperCase()} 上重试`)

  if (store.demo) {
    await new Promise(r => setTimeout(r, 700))
    live.sendStatus = 'synced'
    msg.status = 'synced'
    addTrace(id, '重试成功 · 已同步', `经 ${channel.toUpperCase()} 通道送达`)
    return { ok: true }
  }

  try {
    const data = await api.replyMessage(id, { text: live.text, channel, fault: false })
    if (data && data.ok) {
      live.sendStatus = 'sent'
      live.channel = data.channel || channel
      msg.status = data.status || 'replied'
      refreshThread(id).catch(() => {})
      return { ok: true }
    }
    live.sendStatus = 'failed'
    live.failReason = (data && data.reason) || '重试失败'
    return { ok: false }
  } catch (e) {
    live.sendStatus = 'failed'
    live.failReason = e.message || '网络错误'
    return { ok: false }
  }
}

/* ---------- 动作：待办 ---------- */
export function toggleTodo(id) {
  const i = store.todoDone.indexOf(id)
  if (i >= 0) store.todoDone.splice(i, 1)
  else store.todoDone.push(id)
  saveTodoDone()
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

/* ---------- AI 洞察：打开会话时给这条消息做一次分类 ---------- */
export const aiInsight = reactive({
  mid: '', type: '', summary: '', engine: '', loading: false, error: '',
})

const AI_TYPE_TEXT = { todo: '待办', approval: '审批', notice: '通知', text: '普通消息' }

// 与后端规则引擎同逻辑，演示模式 / 接口不可用时兜底
function ruleClassify(content) {
  const c = content || ''
  if (c.includes('【待办】') || c.includes('尽快')) return { type: 'todo', summary: c.slice(0, 20), engine: 'rule' }
  if (c.includes('审批') || c.includes('请示')) return { type: 'approval', summary: c.slice(0, 20), engine: 'rule' }
  if (c.includes('通知') || c.includes('会议')) return { type: 'notice', summary: c.slice(0, 20), engine: 'rule' }
  return { type: 'text', summary: c.slice(0, 20), engine: 'rule' }
}

export function aiTypeText(t) { return AI_TYPE_TEXT[t] || t }

export async function loadAiInsight(mid) {
  const m = store.messages.find(x => x.id === mid)
  if (!m) return
  aiInsight.mid = mid
  aiInsight.loading = true
  aiInsight.error = ''
  aiInsight.type = ''
  aiInsight.summary = ''
  aiInsight.engine = ''

  if (store.demo) {
    await new Promise(r => setTimeout(r, 420))
    const r = ruleClassify(m.content)
    Object.assign(aiInsight, r, { loading: false })
    return
  }

  try {
    const r = await api.aiClassify(m.content)
    Object.assign(aiInsight, {
      type: r.type || 'text',
      summary: r.summary || (m.content || '').slice(0, 20),
      engine: r.engine || 'rule',
      loading: false,
    })
  } catch {
    const r = ruleClassify(m.content)
    Object.assign(aiInsight, r, { loading: false, error: '接口不可用，已用规则引擎兜底' })
  }
}

function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(r.result)
    r.onerror = () => reject(r.error)
    r.readAsDataURL(file)
  })
}

export async function sendFileTo(id, file, opts = {}) {
  const msg = store.messages.find(m => m.id === id)
  // 会话还没落库（例如从联系人点进来的「新会话」占位，id=new:xxx）：
  // 后端 send-file 没有锚点消息可挂，直接给出可执行提示，不再静默失败。
  if (!msg) {
    return { ok: false, reason: '请先发送一条文字消息建立会话，再发送表情包 / 文件' }
  }
  // 个人微信与其它平台一致：文件/表情走同一 send-file 接口，由后端按平台路由。
  // 个人微信落 RPA 通道（wechat_rpa.send_file → SendFiles 注入真实微信窗口），
  // 后端 WECHAT_RPA_SEND_ENABLED 总闸仍兜底：关闭时返回明确原因，不会乱发。
  const thread = store.threads[id] || (store.threads[id] = [])
  const bubble = {
    id: 'file-' + Date.now(),
    from: 'me',
    text: opts.text || ('📎 [文件] ' + file.name),
    time: nowTime(),
    sendStatus: 'sending',
    channel: (CHANNEL_PLAN[msg.platform] || CHANNEL_PLAN.dingtalk).primary,
  }
  // 图片立刻用本地预览，不用等后端回读（表情包/图片发送后马上能看到）
  if ((file.type || '').startsWith('image/') && file.size <= 2 * 1024 * 1024) {
    try { bubble.localUrl = await readAsDataUrl(file) } catch { /* ignore */ }
  }
  thread.push(bubble)

  if (store.demo) {
    await new Promise(r => setTimeout(r, 700))
    bubble.sendStatus = 'synced'
    msg.status = 'synced'
    return { ok: true }
  }

  try {
    const res = await api.uploadFile(id, file)
    if (res && res.ok === false) throw new Error(res.reason || '文件发送失败')
    bubble.sendStatus = 'sent'
    msg.status = 'replied'
    if (res && res.fid) bubble.fileId = res.fid
    refreshThread(id).catch(() => {})
    return { ok: true }
  } catch (e) {
    bubble.sendStatus = 'failed'
    bubble.failReason = e.message || '文件发送失败'
    return { ok: false, reason: bubble.failReason }
  }
}

/* 发送表情包：内置的现画成 PNG，自定义的直接用上传图 */
export async function sendStickerTo(id, sticker) {
  try {
    const file = await stickerToFile(sticker)
    return await sendFileTo(id, file, { text: `📎 [表情] ${sticker.text || '表情包'}.png` })
  } catch (e) {
    return { ok: false, reason: e.message || '表情发送失败' }
  }
}

/* ---------- 演示模式（后端未启动时也能看界面） ---------- */
const DEMO_MESSAGES = [
  { id: 'd1', platform: 'dingtalk', sender: '技术群-小陈', chat: '技术群', chatType: 'group', memberCount: 12, time: '09:41', day: 'today', type: 'text', content: '测试环境已经部署好了，接口文档我更新在群里了，你看下有没有问题。', status: 'received', unread: true, pinned: true, muted: false },
  { id: 'd2', platform: 'feishu', sender: '产品组-李工', chat: '产品组', chatType: 'group', memberCount: 8, time: '09:12', day: 'today', type: 'text', content: '原型第二版我看过了，会话面板那块的信息层级可以再收一下。', status: 'processing', unread: true, pinned: false, muted: false },
  { id: 'd3', platform: 'wechat', sender: '客户-王总', chat: '王总', chatType: 'p2p', time: '08:58', day: 'today', type: 'text', content: '上次说的合同条款我们内部讨论过了，有两处要修改，方便今天通话吗？', status: 'received', unread: true, pinned: false, muted: false },
  { id: 'd4', platform: 'feishu', sender: '系统通知', chat: '系统通知', chatType: 'bot', time: '08:50', day: 'today', type: 'todo', content: '【待办】本月报销单截止本周五，请提交差旅票据。', status: 'processing', unread: false, pinned: false, muted: false },
  { id: 'd5', platform: 'dingtalk', sender: '运维-老赵', chat: '运维群', chatType: 'group', memberCount: 5, time: '昨天 18:20', day: 'yesterday', type: 'todo', content: '【待办】线上服务今晚 22:00 例行升级，请关注监控告警。', status: 'replied', unread: false, pinned: false, muted: true },
  { id: 'd6', platform: 'wechat', sender: '市场部-周姐', chat: '周姐', chatType: 'p2p', time: '昨天 15:02', day: 'yesterday', type: 'text', content: '下周展会的物料清单我发你了，确认下数量。', status: 'synced', unread: false, pinned: false, muted: false },
  // 同群第二位发言人：用来证明「群聊」是按会话人数判定，不是看名字
  { id: 'd7', platform: 'dingtalk', sender: '技术群-阿珂', chat: '技术群', chatType: 'group', memberCount: 12, time: '09:47', day: 'today', type: 'text', content: '接口文档里那个状态码我改成 200 了，你再看一眼。', status: 'received', unread: false, pinned: false, muted: false },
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
  applyPinState()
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

/* 会话显示名：群聊/有群名时用会话名（chat），单聊占位名才退回发言人（sender）。
   旧版会话列表、聊天标题直接显示最新一条的 sender，导致群里谁最后说话
   会话就变成谁的名字（群「1120」显示成「连静雯」，群「脱单进度0-」显示成「我」）。 */
const GENERIC_CHAT = new Set(['单聊', '飞书单聊', '企业微信单聊', '企业微信群', '微信单聊', '个人微信', 'dingtalk', 'feishu', 'wechat', 'wecom', '站内消息', '站内好友'])
export function convName(m) {
  if (!m) return '会话'
  const chat = (m.chat || '').trim()
  const type = m.chatType || m.chat_type || ''
  // 站内好友：会话名永远显示对方的名字（chat / sender 都是对端显示名），
  // 不能显示成「站内消息」，否则两个账号都会多出一个「站内消息」会话。
  if (m.platform === 'user') {
    const peer = (chat && !GENERIC_CHAT.has(chat)) ? chat : (m.sender || '').trim()
    if (peer && peer !== '我') return peer
  }
  // 单聊优先用非占位会话名（例如网页主动发给「来来来」的记录 chat='来来来'，
  // 而 sender 可能被记成本机账号名）；没有有效会话名再退回对方显示名。
  if (type === 'p2p') {
    if (chat && !GENERIC_CHAT.has(chat)) return chat
    if (m.sender && m.sender !== '我') return m.sender.trim()
  }
  if (chat && !GENERIC_CHAT.has(chat)) return chat
  return (m.sender || chat || '会话').trim() || '会话'
}

/* 这条消息是否属于当前登录账号的视角：
   - 站内好友消息双方各存一份（owner=各自账号），WS 是全员广播；
     不过滤会把「对方视角那份」也塞进来，变成多出来的「站内消息」幽灵会话
     （点进去对端还是自己，所以发送必然失败）。
   - 其他平台消息按 owner 过滤，管理员可以看全部。 */
export function belongsToCurrentUser(m) {
  if (!m || store.demo) return true
  const role = store.user?.role || ''
  const isAdmin = role === '系统管理员' || role === 'admin'
  // account 优先；老资料没有 account 时用邮箱前缀兜底（gary@xingchen-tech.com → gary）
  const acc = store.user?.account || String(store.user?.email || '').split('@')[0] || ''
  if (m.platform === 'user') {
    if (acc) {
      if (m.owner && m.owner !== acc) return false
      const peer = String(m.convId || m.conv_id || '').split(':').pop()
      if (peer && peer === acc) return false
    }
    return true
  }
  if (!isAdmin && acc && m.owner && m.owner !== acc) return false
  return true
}

export function platformName(p) {
  return (PLATFORMS[p] || { name: p }).name
}

/* ---------- 赛题三层：机器人 / 群聊 / 通讯录人员 ----------
   判定只认平台给的会话类型（chatType），不看会话名里有没有「群」：
   - chatType='group' → 群聊（层次2），括号里的数字 = 群成员总数 memberCount
   - chatType='p2p'   → 单聊（层次3）
   - chatType='bot'   → 机器人（层次1）
   平台没给类型时才兜底（站内好友 / 系统通知 / 数发言人），且不再用名字猜群。
*/
const BOT_NAME_RE = /(通知|公告|系统|提醒)/

function chatSpeakers(m) {
  const chat = m.chat || ''
  if (!chat) return 1
  const set = new Set(
    store.messages
      .filter(x => x.platform === m.platform && (x.chat || '') === chat)
      .map(x => x.sender || '')
      .filter(Boolean)
  )
  return set.size || 1
}

export function levelOf(m) {
  if (!m) return { key: 'l1', text: '机器人', level: '层次1', members: null, why: '没有会话信息' }

  const type = m.chatType || ''
  const count = typeof m.memberCount === 'number' ? m.memberCount : null

  if (type === 'bot') {
    return { key: 'l1', text: '机器人', level: '层次1', members: null, why: '平台标记为机器人 / 系统会话' }
  }
  if (type === 'group') {
    return {
      key: 'l2', text: '群聊', level: '层次2', members: count,
      why: count ? `平台返回的群成员数：${count} 人` : '平台标记为群聊会话',
    }
  }
  if (type === 'p2p') {
    return { key: 'l3', text: '单聊', level: '层次3', members: null, why: '平台标记为一对一会话' }
  }

  // 平台未提供类型时的兜底（不靠名字猜群）
  if (m.platform === 'user') {
    return { key: 'l3', text: '站内单聊', level: '层次3', members: null, why: '站内好友一对一' }
  }
  if (BOT_NAME_RE.test(m.sender || '') || BOT_NAME_RE.test(m.chat || '')) {
    return { key: 'l1', text: '机器人', level: '层次1', members: null, why: '系统通知类，机器人推送' }
  }
  const speakers = chatSpeakers(m)
  if (speakers >= 2) {
    return {
      key: 'l2', text: '群聊', level: '层次2', members: null,
      why: `会话内已有 ${speakers} 位发言人（未拿到群人数）`,
    }
  }
  return { key: 'l3', text: '单聊', level: '层次3', members: null, why: '只有 1 位发言人，平台未标记为群聊' }
}

/* ---------- AI 今日摘要 ---------- */
export const aiSummary = reactive({ text: '', engine: '', loading: false })

export async function loadAiSummary() {
  aiSummary.loading = true
  try {
    if (store.demo) {
      await new Promise(r => setTimeout(r, 380))
      const total = store.messages.length
      const un = unreadCount()
      const td = todoList().filter(t => !t.done).length
      const first = store.messages.find(m => m.unread)
      aiSummary.text = first
        ? `今日共 ${total} 条消息，${un} 条未读、${td} 条待办。建议优先处理「${first.sender}」的：${(first.content || '').slice(0, 24)}…`
        : `今日共 ${total} 条消息，暂无未读，${td} 条待办待处理。`
      aiSummary.engine = 'rule'
      return
    }
    const r = await api.aiSummary()
    aiSummary.text = (r && r.summary) || '暂无摘要'
    aiSummary.engine = (r && r.engine) || 'rule'
  } catch {
    aiSummary.text = '摘要生成失败，可稍后重试'
    aiSummary.engine = 'rule'
  } finally {
    aiSummary.loading = false
  }
}
