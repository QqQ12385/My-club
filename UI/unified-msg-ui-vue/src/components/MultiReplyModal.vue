<template>
  <a-modal
    :open="open"
    title="一键回复 · 同一条消息发给多个人"
    width="640px"
    :mask-closable="!sending"
    :confirm-loading="sending"
    :ok-text="results ? '完成' : `发送给 ${selected.length} 个会话`"
    :cancel-text="results ? '关闭' : '取消'"
    :ok-button-props="{ disabled: !results && (!text.trim() || !selected.length) }"
    @ok="onOk"
    @cancel="close"
  >
    <!-- 引用来源：从某条消息气泡点「回复多人」时带上 -->
    <div v-if="quote && quote.text" class="mr-quote">
      <span class="mr-qmark">引用</span>
      <span class="mr-qtext"><b>{{ quote.from === 'me' ? '我' : quote.from }}</b>：{{ quote.text }}</span>
    </div>

    <template v-if="!results">
      <div class="mr-label">回复内容</div>
      <a-textarea
        v-model:value="text"
        :rows="3"
        placeholder="输入要发送的内容，会原样发给下面勾选的每一个会话…"
        :disabled="sending"
      />
      <div class="mr-quick">
        <span class="mr-quick-label">快捷</span>
        <span v-for="q in QUICK_REPLIES" :key="q" class="mr-chip" @click="append(q)">{{ q }}</span>
      </div>

      <div class="mr-target-head">
        <span class="mr-th-title">选择收件人 <b>{{ selected.length }}</b> / {{ allTargets.length }}</span>
        <a-input
          v-model:value="keyword"
          size="small"
          allow-clear
          placeholder="搜索姓名 / 账号 / 群名"
          style="width: 170px"
        />
        <a-button size="small" type="link" @click="selectAll">全选</a-button>
        <a-button size="small" type="link" @click="selected = []">清空</a-button>
      </div>

      <div class="mr-targets">
        <template v-for="g in groups" :key="g.platform">
          <div v-if="g.list.length" class="mr-group">
            <div class="mr-group-title">
              <span class="mr-dot" :style="{ background: dotColor(g.platform) }"></span>
              {{ platformName(g.platform) }} · {{ g.list.length }}
            </div>
            <label
              v-for="t in g.list"
              :key="t.uid"
              class="mr-item"
              :class="{ on: isSel(t.uid) }"
              @click.prevent="toggle(t.uid)"
            >
              <a-checkbox :checked="isSel(t.uid)" />
              <span class="mr-name">{{ t.name }}</span>
              <span class="mr-sub">{{ t.sub }}</span>
            </label>
          </div>
        </template>
        <div v-if="!groups.length" class="mr-empty">没有匹配的会话或联系人</div>
      </div>
    </template>

    <template v-else>
      <a-alert
        :type="failedCount === 0 ? 'success' : (okCount > 0 ? 'warning' : 'error')"
        show-icon
        :message="`发送完成：成功 ${okCount} 个${failedCount ? `，失败 ${failedCount} 个` : ''}`"
        style="margin-bottom: 10px"
      />
      <div class="mr-results">
        <div v-for="(r, i) in results" :key="i" class="mr-res" :class="{ bad: !r.ok }">
          <span class="mr-res-ico">{{ r.ok ? '✓' : '✕' }}</span>
          <span class="mr-res-name">{{ r.name }}</span>
          <span class="mr-res-tag">{{ platformName(r.platform) }}</span>
          <span class="mr-res-msg">{{ r.ok ? '已发送' : (r.reason || '发送失败') }}</span>
        </div>
      </div>
    </template>
  </a-modal>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { message } from 'ant-design-vue'
import {
  store, QUICK_REPLIES, convName, platformName, contactKeyOf, sendMultiReply,
} from '../store'
import * as api from '../api'

const props = defineProps({
  open: { type: Boolean, default: false },
  quote: { type: Object, default: null },
  currentKey: { type: String, default: '' },
  initialText: { type: String, default: '' },
})
const emit = defineEmits(['update:open'])

const text = ref('')
const keyword = ref('')
const selected = ref([])
const sending = ref(false)
const results = ref(null)
const directory = ref([])

const myAccount = computed(() => (store.user && (store.user.email || store.user.account)) || '')

function dirName(account) {
  const hit = (directory.value || []).find(u => u.account === account)
  return hit ? hit.name : ''
}

const GENERIC_WX_CHAT = new Set(['单聊', '微信单聊'])
const GENERIC_CHAT = new Set(['单聊', '飞书单聊', '企业微信单聊', '企业微信群', '微信单聊', '个人微信', 'dingtalk', 'feishu', 'wechat', 'wecom'])

/* 前端会话键 → 发送目标（与 /api/contacts/send 的入参一一对应） */
function targetFromMsg(key, m) {
  const platform = m.platform || ''
  const type = m.chatType || m.chat_type || ''
  const isGroup = type === 'group'
  const baseName = convName(m)
  let name = baseName
  let chat = ''
  let conv_id = ''
  let to_id = ''
  let sender = ''
  let sub = ''

  if (platform === 'user') {
    const account = String(key).includes(':') ? String(key).split(':').slice(1).join(':') : (m.sender || '')
    if (!account) return null
    chat = account
    name = dirName(account) || (baseName !== '站内消息' ? baseName : account) || account
    sender = name
    sub = `站内账号 ${account}`
  } else if (platform === 'wechat') {
    chat = (m.chat && !GENERIC_WX_CHAT.has(m.chat)) ? m.chat : (m.sender || baseName)
    name = baseName && !GENERIC_CHAT.has(baseName) ? baseName : chat
    sender = isGroup ? '' : (m.sender || chat)
    sub = isGroup ? '群聊' : '单聊'
  } else if (isGroup) {
    conv_id = m.convId || ''
    chat = m.chat || baseName
    name = baseName || chat || '群聊'
    sender = ''
    sub = '群聊'
  } else {
    // 钉钉 / 飞书 / 企业微信 单聊：优先个人 ID（toId），企微从 aibot:u: 里兜底
    to_id = m.toId || ''
    if (!to_id) {
      const c = store.contacts.find(x => x.platform === platform
        && (x.name === (m.sender || baseName) || x.name === baseName))
      to_id = (c && (c.ext_id || c.extId)) || ''
    }
    if (!to_id && String(m.convId || '').startsWith('aibot:u:')) to_id = String(m.convId).slice('aibot:u:'.length)
    chat = (m.chat && !GENERIC_CHAT.has(m.chat)) ? m.chat : (m.sender || baseName)
    sender = m.sender || baseName
    name = baseName || sender
    sub = '单聊'
  }

  return {
    uid: 'c:' + key, key, platform, name: name || chat || platform,
    sender: sender || name || chat, chat, conv_id, to_id, sub, isGroup,
  }
}

function sigOf(t) {
  if (t.platform === 'user') return `user|${t.chat}`
  if (t.platform === 'wechat') return `wechat|${t.chat}`
  if (t.conv_id) return `${t.platform}|conv|${t.conv_id}`
  return `${t.platform}|to|${t.to_id || t.chat || t.name}`
}

/* 已有会话：每个会话取最新一条消息解析发送目标 */
const convTargets = computed(() => {
  const latest = new Map()
  for (const m of store.messages) {
    const k = contactKeyOf(m)
    if (!k || latest.has(k)) continue
    latest.set(k, m)
  }
  const out = []
  for (const [key, m] of latest.entries()) {
    if (m.platform === 'user' && myAccount.value) {
      const acc = String(key).includes(':') ? String(key).split(':').slice(1).join(':') : ''
      if (acc === myAccount.value) continue
    }
    const t = targetFromMsg(key, m)
    if (t) out.push(t)
  }
  return out
})

/* 联系人里还没聊过天的：也允许直接勾选群发 */
const contactTargets = computed(() => {
  const sigs = new Set(convTargets.value.map(sigOf))
  const out = []
  for (const c of store.contacts) {
    if (!c || !c.platform) continue
    let t = null
    if (c.platform === 'user') {
      const account = (c.chat || c.name || '').trim()
      if (!account || account === myAccount.value) continue
      t = {
        uid: 'k:' + c.id, platform: 'user', name: dirName(account) || c.name || account,
        sender: c.name || account, chat: account, conv_id: '', to_id: '', sub: `站内账号 ${account}`,
      }
    } else if (c.platform === 'wechat') {
      t = {
        uid: 'k:' + c.id, platform: 'wechat', name: c.name, sender: c.name,
        chat: c.chat || c.name, conv_id: '', to_id: '', sub: '联系人',
      }
    } else {
      t = {
        uid: 'k:' + c.id, platform: c.platform, name: c.name, sender: c.name,
        chat: c.chat || c.name, conv_id: '', to_id: c.ext_id || c.extId || '', sub: '联系人',
      }
    }
    if (!t || sigs.has(sigOf(t))) continue
    out.push(t)
  }
  return out
})

const allTargets = computed(() => [...convTargets.value, ...contactTargets.value])

const PLAT_ORDER = ['user', 'dingtalk', 'feishu', 'wecom', 'wechat']
const groups = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const match = (t) => !kw
    || (t.name || '').toLowerCase().includes(kw)
    || (t.chat || '').toLowerCase().includes(kw)
    || (t.sub || '').toLowerCase().includes(kw)
  const list = allTargets.value.filter(match)
  const plats = [...new Set(list.map(t => t.platform))]
  plats.sort((a, b) => {
    const ia = PLAT_ORDER.indexOf(a); const ib = PLAT_ORDER.indexOf(b)
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  })
  return plats.map(p => ({ platform: p, list: list.filter(t => t.platform === p) }))
})

const okCount = computed(() => (results.value || []).filter(r => r.ok).length)
const failedCount = computed(() => (results.value || []).length - okCount.value)

function isSel(uid) { return selected.value.includes(uid) }
function toggle(uid) {
  const i = selected.value.indexOf(uid)
  if (i >= 0) selected.value.splice(i, 1)
  else selected.value.push(uid)
}
function selectAll() { selected.value = groups.value.flatMap(g => g.list.map(t => t.uid)) }
function append(q) { text.value = text.value ? text.value + ' ' + q : q }
function dotColor(p) { return `var(--dot-${p}, #8d9199)` }

async function loadDirectory() {
  if (store.demo) { directory.value = []; return }
  try { directory.value = (await api.userDirectory()) || [] } catch { directory.value = [] }
}

watch(() => props.open, (v) => {
  if (!v) return
  results.value = null
  keyword.value = ''
  sending.value = false
  text.value = props.initialText || ''
  selected.value = []
  const cur = convTargets.value.find(t => t.key === props.currentKey)
  if (cur) selected.value = [cur.uid]
  loadDirectory()
})

const payloadTargets = computed(() => {
  const byUid = new Map(allTargets.value.map(t => [t.uid, t]))
  return selected.value
    .map(uid => byUid.get(uid))
    .filter(Boolean)
    .map(t => ({
      platform: t.platform, sender: t.sender || '', chat: t.chat || '',
      conv_id: t.conv_id || '', to_id: t.to_id || '', name: t.name || '', key: t.key || '',
    }))
})

async function send() {
  const t = text.value.trim()
  if (!t) { message.warning('请输入要发送的内容'); return }
  if (!payloadTargets.value.length) { message.warning('请至少勾选一个收件人'); return }
  sending.value = true
  try {
    const r = await sendMultiReply({
      text: t,
      quote_text: (props.quote && props.quote.text) || '',
      quote_from: (props.quote && (props.quote.from === 'me' ? '我' : props.quote.from)) || '',
      targets: payloadTargets.value,
    })
    results.value = (r && r.results) || [{ name: '发送结果', platform: 'user', ok: false, reason: '后端未返回结果' }]
    if (r && r.failed === 0) message.success(`已发送给 ${r.success} 个会话`)
    else if (r && r.success > 0) message.warning(`已发送 ${r.success} 个，失败 ${r.failed} 个，详见列表`)
    else message.error('发送失败，请查看下方原因')
  } catch (e) {
    message.error((e && e.message) || '发送失败，后端不可达')
  } finally {
    sending.value = false
  }
}

function onOk() {
  if (results.value) { close(); return }
  send()
}
function close() { emit('update:open', false) }
</script>

<style scoped>
.mr-quote {
  display: flex; gap: 8px; align-items: flex-start;
  padding: 7px 10px; margin-bottom: 10px;
  border-left: 3px solid var(--primary);
  background: var(--primary-soft);
  border-radius: 4px;
  font-size: 12.5px; color: var(--text-2);
}
.mr-qmark { color: var(--primary); font-weight: 600; flex-shrink: 0; }
.mr-qtext { overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }

.mr-label { font-size: 12px; font-weight: 600; color: var(--text-2); margin-bottom: 6px; }

.mr-quick { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 8px 0 10px; }
.mr-quick-label { font-size: 11.5px; color: var(--text-3); }
.mr-chip {
  font-size: 11.5px; line-height: 20px; padding: 0 9px; border-radius: 10px;
  border: 1px solid var(--line-2); color: var(--text-2); cursor: pointer;
  background: var(--card); user-select: none;
}
.mr-chip:hover { border-color: var(--primary); color: var(--primary); }

.mr-target-head { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.mr-th-title { font-size: 12px; color: var(--text-2); margin-right: auto; }
.mr-th-title b { color: var(--primary); }

.mr-targets {
  border: 1px solid var(--line);
  border-radius: 6px;
  max-height: 260px;
  overflow-y: auto;
  padding: 4px 6px 6px;
  background: var(--card);
}
.mr-group { margin-top: 4px; }
.mr-group-title {
  display: flex; align-items: center; gap: 6px;
  font-size: 11px; color: var(--text-3); font-weight: 600;
  padding: 4px 4px 2px;
}
.mr-dot { width: 6px; height: 6px; border-radius: 50%; display: inline-block; }
.mr-item {
  display: flex; align-items: center; gap: 8px;
  padding: 5px 6px; border-radius: 5px; cursor: pointer;
  font-size: 13px; color: var(--text);
  margin: 0;
}
.mr-item:hover { background: var(--bg); }
.mr-item.on { background: var(--primary-soft); }
.mr-name { font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mr-sub { margin-left: auto; font-size: 11px; color: var(--text-3); flex-shrink: 0; }
.mr-empty { text-align: center; color: var(--text-3); font-size: 12.5px; padding: 22px 0; }

.mr-results { max-height: 260px; overflow-y: auto; }
.mr-res {
  display: flex; align-items: center; gap: 8px;
  padding: 7px 8px; border-radius: 5px; font-size: 12.5px;
  border-bottom: 1px solid var(--line);
}
.mr-res:last-child { border-bottom: none; }
.mr-res-ico { color: #2f8f5b; font-weight: 700; }
.mr-res.bad .mr-res-ico { color: var(--danger); }
.mr-res-name { font-weight: 600; color: var(--text); }
.mr-res-tag { font-size: 10.5px; color: var(--text-3); border: 1px solid var(--line); border-radius: 3px; padding: 0 4px; }
.mr-res-msg { margin-left: auto; color: var(--text-2); text-align: right; }
.mr-res.bad .mr-res-msg { color: var(--danger); }
</style>
