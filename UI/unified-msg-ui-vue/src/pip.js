/* 浏览器「文档画中画」（Document Picture-in-Picture）置顶小窗
   ---------------------------------------------------------
   需求：点小窗的「置顶」按钮后，聊天窗能一直悬在屏幕最上层，
   切到其它网页、切到飞书 / 钉钉等桌面软件时都不被遮挡。

   纯网页做不到把自身内容压到其它软件窗口之上（浏览器安全边界）；
   唯一浏览器原生能做到「系统级置顶」的，是 Document Picture-in-Picture：
   - Chrome 116+ / Edge 116+ 支持 window.documentPictureInPicture.requestWindow()
   - 弹出来的窗口由操作系统始终置顶，压在其它普通窗口之上
   - 里面放一个同源 iframe 加载本项目的 ?popup=1&key=... 页面，
     复用同一套 ChatPanel，实时收发、图片表情、撤回等能力与主界面完全一致

   关键点：Document PiP 窗口不能直接打开带登录态的独立页面（跨进程/新上下文），
   所以这里用「主页面已有登录态 + iframe 同源」的方式：iframe 会共享父页面的
   cookie / localStorage，直接用父页面已登录的 token，无需重新登录。
   —— 这就是比 desktop_float.py（单独后端进程 + 账号密码）更顺、更无感的原因。

   关闭：iframed 页面里的关闭按钮 postMessage 'umc-pip-close'，父页面关掉 PiP 窗口。
*/

import { getToken, setToken } from './api'
import { store } from './store'

export function pipSupported() {
  return typeof documentPictureInPicture !== 'undefined'
    && typeof documentPictureInPicture.requestWindow === 'function'
}

let pipWin = null

function buildUrl(key) {
  const params = new URLSearchParams()
  params.set('popup', '1')
  params.set('token', getToken() || '')
  if (key) params.set('key', key)
  return location.origin + location.pathname + '?' + params.toString()
}

async function fillIframe(win, key) {
  // 画中画窗口里只有空白，需要塞一个 iframe 指向 ?popup=1
  win.document.body.style.margin = '0'
  win.document.body.style.overflow = 'hidden'
  win.document.documentElement.style.height = '100%'
  win.document.body.style.height = '100%'
  win.document.body.innerHTML = ''

  const ifr = win.document.createElement('iframe')
  ifr.src = buildUrl(key)
  Object.assign(ifr.style, {
    position: 'fixed', inset: '0', width: '100%', height: '100%',
    border: 'none', background: '#fff',
  })
  ifr.allow = 'autoplay'
  win.document.body.appendChild(ifr)

  // 等 iframe 加载出来，把标题改成会话名，窗口尺寸调成聊天小窗大小
  try {
    await new Promise((res) => { ifr.addEventListener('load', res, { once: true }) })
  } catch { /* ignore */ }
  try {
    const name = store && store.currentContactKey
      ? (store.messages.find(m => m.id === store.currentId) || {}).chat || '统一消息'
      : '统一消息'
    win.document.title = '统一消息 · 置顶小窗'
  } catch { /* ignore */ }
}

export async function openPipChat(key) {
  if (pipWin) {
    try { pipWin.close() } catch { /* ignore */ }
  }
  const win = await documentPictureInPicture.requestWindow({
    width: 460, height: 720,
  })
  pipWin = win

  // 主页面把当前登录态同步给画中画 iframe（同源，其实 iframe 自己也能读，但显式更稳）
  try {
    const tk = getToken()
    if (tk) setToken(tk)
  } catch { /* ignore */ }

  await fillIframe(win, key)

  // 父页面监听关闭指令（iframe 里点关闭 / 会话删空时发来）
  const onMsg = (ev) => {
    if (ev.source === win && ev.data && ev.data.type === 'umc-pip-close') {
      try { win.close() } catch { /* ignore */ }
      if (pipWin === win) pipWin = null
    }
  }
  window.addEventListener('message', onMsg)

  // 窗口被用户手动关闭（右上角系统关闭按钮）时，清掉引用
  win.addEventListener('pagehide', () => {
    window.removeEventListener('message', onMsg)
    if (pipWin === win) pipWin = null
  })

  return win
}

export function closePip() {
  if (pipWin) {
    try { pipWin.close() } catch { /* ignore */ }
    pipWin = null
  }
}
