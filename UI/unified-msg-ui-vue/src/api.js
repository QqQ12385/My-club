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
    ...(token ? { Authorization: 'Bearer ' + token } : {}),
  }
}

async function request(path, { method = 'GET', body, isForm = false } = {}) {
  const opts = { method, headers: headers(isForm ? {} : { 'Content-Type': 'application/json' }) }
  if (body !== undefined) opts.body = isForm ? body : JSON.stringify(body)
  const resp = await fetch(API_BASE + path, opts)
  if (!resp.ok) {
    let msg = resp.statusText
    try { const j = await resp.json(); msg = j.detail || msg } catch { /* ignore */ }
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
export const fetchThread = (mid) => request(`/messages/${encodeURIComponent(mid)}/thread`)
export const replyMessage = (mid, payload) =>
  request(`/messages/${encodeURIComponent(mid)}/reply`, { method: 'POST', body: payload })

/* ---------- 应用连接 ---------- */
export const fetchApps = () => request('/apps')
export const addApp = (payload) => request('/apps', { method: 'POST', body: payload })
export const connectApp = (key) => request(`/apps/${encodeURIComponent(key)}/connect`, { method: 'POST' })
export const disconnectApp = (key) => request(`/apps/${encodeURIComponent(key)}/disconnect`, { method: 'POST' })
export const testApp = (key) => request(`/apps/${encodeURIComponent(key)}/test`, { method: 'POST' })
export const switchChannel = (key, primary) =>
  request(`/apps/${encodeURIComponent(key)}/channel`, { method: 'PATCH', body: { primary } })

/* ---------- AI ---------- */
export const aiSuggest = (mid) => request(`/ai/suggest/${encodeURIComponent(mid)}`)

/* ---------- 文件上传（multipart，不能手动设 Content-Type） ---------- */
export async function uploadFile(mid, file) {
  const fd = new FormData()
  fd.append('file', file)
  const resp = await fetch(`${API_BASE}/messages/${encodeURIComponent(mid)}/send-file`, {
    method: 'POST',
    headers: headers(),          // 只带 Authorization，Content-Type 交给浏览器
    body: fd,
  })
  if (!resp.ok) {
    let msg = resp.statusText
    try { const j = await resp.json(); msg = j.detail || msg } catch { /* ignore */ }
    throw new Error(msg)
  }
  return resp.json().catch(() => ({ ok: true }))
}

/* ---------- 会话记录操作 ---------- */
export const deleteThread = (tid) => request(`/thread/${encodeURIComponent(tid)}`, { method: 'DELETE' })
export const recallMessage = (mid) => request(`/messages/${encodeURIComponent(mid)}/recall`, { method: 'POST' })
export const deleteContactConv = (platform, sender) =>
  request('/messages/delete-contact', { method: 'POST', body: { platform, sender } })
export const clearMessages = () => request('/messages/clear', { method: 'POST' })

/* ---------- 采集 / 导出 ---------- */
export const collectorSync = (platform, sender, chat, content) =>
  request('/collector/sync', { method: 'POST', body: { platform, sender, chat, content } })
export const exportUrl = () => `${API_BASE}/messages/export`

/* ---------- AI 自动回复开关 ---------- */
export const getAutoreply = () => request('/ai/autoreply')
export const setAutoreply = (enabled) => request('/ai/autoreply', { method: 'POST', body: { enabled } })

/* ---------- 通讯录（站内好友） ---------- */
export const fetchContacts = () => request('/contacts/list')
export const addContact = (payload) => request('/contacts/add', { method: 'POST', body: payload })
export const deleteContact = (cid) => request(`/contacts/${encodeURIComponent(cid)}`, { method: 'DELETE' })
export const sendToContact = (payload) => request('/contacts/send', { method: 'POST', body: payload })
export const userDirectory = () => request('/users/directory')

/* ---------- 成员管理 ---------- */
export const fetchUsers = () => request('/users')
export const patchUserRole = (acc, role) =>
  request(`/users/${encodeURIComponent(acc)}/role`, { method: 'PATCH', body: { role } })

/* ---------- 钉钉扫码登录 ---------- */
export const dingtalkAuthUrl = () => request('/auth/dingtalk/url')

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
export function connectWS(onMessage, onState) {
  let ws
  try {
    ws = new WebSocket(wsUrl())
  } catch {
    onState('demo')
    return null
  }

  const timer = setTimeout(() => {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      try { ws && ws.close() } catch { /* ignore */ }
      onState('demo')
    }
  }, 3000)

  ws.onopen = () => { clearTimeout(timer); onState('connected') }
  ws.onmessage = (ev) => {
    try { onMessage(JSON.parse(ev.data)) } catch { /* ignore */ }
  }
  ws.onclose = () => { clearTimeout(timer); onState('demo') }
  ws.onerror = () => { /* onclose 会兜底 */ }

  return ws
}
