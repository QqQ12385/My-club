/* ===== api.js — 与后端通信的唯一入口 =====
   协议与原版完全一致：
   - REST 走 /api/*（开发时由 Vite 代理到 http://127.0.0.1:8080）
   - WebSocket 走 /ws
   - 鉴权头 Authorization: Bearer <token>
   ========================================================= */

const API_BASE = import.meta.env.VITE_API_BASE || '/api'

const TOKEN_KEY = 'umc_token_vue'

let token = ''
try { token = localStorage.getItem(TOKEN_KEY) || '' } catch { token = '' }

export function getToken() { return token }

export function setToken(t) {
  token = t || ''
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY) } catch { /* ignore */ }
}

function headers(extra) {
  return {
    ...(extra || {}),
    // 线上 WorkBuddy 网关会改写 Authorization 头，本系统登录态同时走 X-Umc-Token
    ...(token ? { Authorization: 'Bearer ' + token, 'X-Umc-Token': token } : {}),
  }
}

async function request(path, { method = 'GET', body, isForm = false, timeoutMs = 30000 } = {}) {
  const opts = { method, headers: headers(isForm ? {} : { 'Content-Type': 'application/json' }) }
  if (body !== undefined) opts.body = isForm ? body : JSON.stringify(body)
  // 所有请求都带超时：后端/平台接口卡住时前端不会永远停在「发送中」
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), timeoutMs)
  opts.signal = ctrl.signal
  let resp
  try {
    resp = await fetch(API_BASE + path, opts)
  } catch (e) {
    if (e && e.name === 'AbortError') {
      throw new Error(`请求超时（${Math.round(timeoutMs / 1000)}s 未响应），请重试`)
    }
    throw e
  } finally {
    clearTimeout(timer)
  }
  if (!resp.ok) {
    let msg = resp.statusText
    try { const j = await resp.json(); msg = j.detail || msg } catch { /* ignore */ }
    // 登录态失效（例如后端重启前签发、库里没有的旧 token）：
    // 清掉本地 token 并回登录页重新登录，不能拿失效身份继续看数据
    if (resp.status === 401 && token && !path.startsWith('/auth/')) {
      setToken('')
      try { location.reload() } catch { /* ignore */ }
    }
    const err = new Error(msg)
    err.status = resp.status
    throw err
  }
  const type = resp.headers.get('content-type') || ''
  return type.includes('application/json') ? resp.json() : resp.text()
}

/* ---------- 认证 ---------- */
export const login = (account, password) =>
  request('/auth/login', { method: 'POST', body: { account, password } })

export const register = (account, password, name) =>
  request('/auth/register', { method: 'POST', body: { account, password, name } })

export const logout = () => request('/auth/logout', { method: 'POST' }).catch(() => null)

export const fetchMe = () => request('/me')
export const patchMe = (patch) => request('/me', { method: 'PATCH', body: patch })

/* ---------- 消息 ---------- */
export const fetchMessages = () => request('/messages')
// 按联系人补拉历史（主列表只装最近 200 条，老会话可能不在里面）
export const fetchContactMessages = ({ platform, sender, convId }) => {
  const q = new URLSearchParams({ platform: platform || '' })
  if (convId) q.set('conv_id', convId)
  else if (sender) q.set('sender', sender)
  return request(`/messages?${q.toString()}`)
}
export const fetchThread = (mid) => request(`/messages/${encodeURIComponent(mid)}/thread`)
export const replyMessage = (mid, payload) =>
  request(`/messages/${encodeURIComponent(mid)}/reply`, { method: 'POST', body: payload })

/* ---------- 应用连接 ---------- */
export const fetchApps = () => request('/apps')
export const addApp = (payload) => request('/apps', { method: 'POST', body: payload })
export const connectApp = (key) => request(`/apps/${encodeURIComponent(key)}/connect`, { method: 'POST' })
export const disconnectApp = (key) => request(`/apps/${encodeURIComponent(key)}/disconnect`, { method: 'POST' })
export const testApp = (key) => request(`/apps/${encodeURIComponent(key)}/test`, { method: 'POST' })
export const getAppConfig = (key) => request(`/apps/${encodeURIComponent(key)}/config`)
export const saveAppConfig = (key, values) =>
  request(`/apps/${encodeURIComponent(key)}/config`, { method: 'POST', body: { values } })

/* ---------- AI ---------- */
export const aiSuggest = (mid) => request(`/ai/suggest/${encodeURIComponent(mid)}`)
export const aiClassify = (content) => request('/ai/classify', { method: 'POST', body: { content } })
export const aiSummary = () => request('/ai/summary')

/* ---------- 文件上传（multipart，不能手动设 Content-Type） ---------- */
export async function uploadFile(mid, file) {
  const fd = new FormData()
  fd.append('file', file)
  const ctrl = new AbortController()
  const timer = setTimeout(() => ctrl.abort(), 90000)
  let resp
  try {
    resp = await fetch(`${API_BASE}/messages/${encodeURIComponent(mid)}/send-file`, {
      method: 'POST',
      headers: headers(),          // 只带 Authorization，Content-Type 交给浏览器
      body: fd,
      signal: ctrl.signal,
    })
  } catch (e) {
    if (e && e.name === 'AbortError') throw new Error('上传/发送超时（90s），请重试')
    throw e
  } finally {
    clearTimeout(timer)
  }
  if (!resp.ok) {
    let msg = resp.statusText
    try { const j = await resp.json(); msg = j.detail || msg } catch { /* ignore */ }
    throw new Error(msg)
  }
  return resp.json().catch(() => ({ ok: true }))
}

/* ---------- 会话记录操作 ---------- */
export const deleteThread = (tid) => request(`/thread/${encodeURIComponent(tid)}`, { method: 'DELETE' })
export const recallThread = (tid) =>
  request(`/thread/${encodeURIComponent(tid)}/recall`, { method: 'POST', timeoutMs: 40000 })
export const recallMessage = (mid) => request(`/messages/${encodeURIComponent(mid)}/recall`, { method: 'POST' })
export const deleteContactConv = (platform, sender) =>
  request('/messages/delete-contact', { method: 'POST', body: { platform, sender } })
// 按整个「聊天对话」删除（会话列表一行 = 一个对话，前后端同一套会话键口径）
export const deleteConversation = (payload) =>
  request('/messages/delete-conversation', { method: 'POST', body: payload })
export const clearMessages = () => request('/messages/clear', { method: 'POST' })

/* ---------- 批量操作（多选已读 / 待办 / 删除） ---------- */
export const markRead = (payload) => request('/messages/read', { method: 'POST', body: payload })
export const setTodo = (payload) => request('/messages/todo', { method: 'POST', body: payload })
export const batchDelete = (ids) => request('/messages/batch-delete', { method: 'POST', body: { ids } })
// 单条消息「加入待办 / 取消待办」——交接 P0-2 的接口
export const patchTodo = (mid, todo) =>
  request(`/messages/${encodeURIComponent(mid)}/todo`, { method: 'PATCH', body: { todo } })

/* ---------- 高可用 / 运行监控 ---------- */
export const haStatus = () => request('/ha/status')
export const haReset = () => request('/ha/reset', { method: 'POST' })
export const outboxList = (status = '', limit = 50) =>
  request(`/outbox?status=${encodeURIComponent(status)}&limit=${limit}`)
export const outboxRetry = (id) => request(`/outbox/${id}/retry`, { method: 'POST' })
export const outboxDrop = (id) => request(`/outbox/${id}/drop`, { method: 'POST' })
export const recentAttempts = (limit = 40) => request(`/attempts/recent?limit=${limit}`)
export const messageAttempts = (mid) =>
  request(`/messages/${encodeURIComponent(mid)}/attempts`)

/* ---------- 采集 / 导出 ---------- */
export const collectorSync = (platform, sender, chat, content) =>
  request('/collector/sync', { method: 'POST', body: { platform, sender, chat, content } })
export const exportUrl = () => `${API_BASE}/messages/export`

/* ---------- AI 自动回复开关 ---------- */
export const getAutoreply = () => request('/ai/autoreply')
export const setAutoreply = (enabled) => request('/ai/autoreply', { method: 'POST', body: { enabled } })

/* ---------- 通讯录（站内好友） ---------- */
export const fetchContacts = () => request('/contacts/list')
// 按显示名解析平台个人ID（钉钉 userId / 飞书 open_id / 企微 userid），用于从群聊发言人发起私聊
export const resolveContact = ({ platform, name, msg_id }) => {
  const q = new URLSearchParams({ platform: platform || '', name: name || '' })
  if (msg_id) q.set('msg_id', msg_id)
  return request(`/contacts/resolve?${q.toString()}`)
}
export const addContact = (payload) => request('/contacts/add', { method: 'POST', body: payload })
export const deleteContact = (cid) => request(`/contacts/${encodeURIComponent(cid)}`, { method: 'DELETE' })
export const sendToContact = (payload) => request('/contacts/send', { method: 'POST', body: payload })
// 一键回复多人：同一条内容发给多个会话 / 联系人，返回逐个目标的结果
export const sendToContactsMulti = (payload) =>
  request('/contacts/send-multi', { method: 'POST', body: payload })
export const userDirectory = () => request('/users/directory')
// 读取平台通讯录（钉钉 userId / 飞书 open_id / 企业微信 userid / 微信会话名）
export const fetchDirectory = (platform, refresh = 1) => {
  const q = new URLSearchParams({ platform: platform || 'dingtalk', refresh: String(refresh) })
  return request(`/contacts/directory?${q.toString()}`, { timeoutMs: 45000 })
}
// 把勾选的通讯录成员导入联系人（导入后可直接点开对其收发）
export const importContacts = (payload) =>
  request('/contacts/import', { method: 'POST', body: payload })

/* ---------- 成员管理 ---------- */
export const fetchUsers = () => request('/users')
export const patchUserRole = (acc, role) =>
  request(`/users/${encodeURIComponent(acc)}/role`, { method: 'PATCH', body: { role } })

/* ---------- 钉钉扫码登录 ---------- */
export const dingtalkAuthUrl = (returnTo = '/') =>
  request(`/auth/dingtalk/url?return_to=${encodeURIComponent(returnTo || '/')}`)

/* ---------- WebSocket ---------- */
export function wsUrl() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${location.host}/ws`
}

/**
 * 建立 WebSocket 连接。
 * onMessage({type, data}) 处理 new_message / status_update
 * onState('connected' | 'demo') 通知界面切换连接状态
 */
export function connectWS(onMessage, onState, onReconnect) {
  let ws = null
  let stopped = false
  let opened = false      // 曾经连接成功过：重连成功后要补拉断线期间漏掉的消息
  let retry = 0
  let retryTimer = null

  const schedule = () => {
    if (stopped) return
    clearTimeout(retryTimer)
    const delay = Math.min(10000, 1500 * Math.pow(1.6, retry))
    retry += 1
    retryTimer = setTimeout(open, delay)
  }

  const open = () => {
    if (stopped) return
    try {
      ws = new WebSocket(wsUrl())
    } catch {
      onState('demo')
      schedule()
      return
    }
    const timer = setTimeout(() => {
      if (!ws || ws.readyState !== WebSocket.OPEN) {
        try { ws && ws.close() } catch { /* ignore */ }
        onState('demo')
      }
    }, 3000)

    ws.onopen = () => {
      clearTimeout(timer)
      const reconnected = opened
      retry = 0
      opened = true
      onState('connected')
      if (reconnected && typeof onReconnect === 'function') {
        try { onReconnect() } catch { /* ignore */ }
      }
    }
    ws.onmessage = (ev) => {
      try { onMessage(JSON.parse(ev.data)) } catch { /* ignore */ }
    }
    ws.onclose = () => {
      clearTimeout(timer)
      onState('demo')
      schedule()          // 后端重启/网络抖动：自动重连，不再需要手动刷新
    }
    ws.onerror = () => { /* onclose 会兜底 */ }
  }

  open()
  return {
    close() {
      stopped = true
      clearTimeout(retryTimer)
      try { ws && ws.close() } catch { /* ignore */ }
    },
  }
}
