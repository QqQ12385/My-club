<template>
  <div style="padding: 10px 0">
    <div style="display: flex; align-items: center; padding: 0 14px 6px">
      <span style="font-size: 11.5px; color: var(--text-3)">站内好友与平台联系人</span>
      <a-button type="link" size="small" style="margin-left: auto; padding: 0" @click="openAdd">+ 添加</a-button>
    </div>

    <div v-for="c in store.contacts" :key="c.id" class="conv-item" @click="openSend(c)">
      <div class="avatar">
        <span>{{ (c.name || '?').slice(-2) }}</span>
        <i class="plat-dot" :style="{ background: dot(c.platform) }"></i>
      </div>
      <div class="conv-main">
        <div class="conv-top">
          <span class="conv-name">{{ c.name }}</span>
          <span class="badge-status">{{ platformName(c.platform) }}</span>
        </div>
        <div class="conv-preview">
          {{ c.platform === 'user' ? '站内好友 · ' + (c.chat || '') : (c.chat || c.name) }}
        </div>
      </div>
      <a-button type="text" size="small" @click.stop="remove(c)">×</a-button>
    </div>

    <a-empty v-if="!store.contacts.length" description="还没有好友，点右上角「+ 添加」" style="margin-top: 32px" />

    <!-- 添加好友 -->
    <a-modal v-model:open="showAdd" title="添加好友" :confirm-loading="adding" @ok="submitAdd">
      <a-form layout="vertical">
        <a-form-item label="类型">
          <a-select v-model:value="form.platform" :options="platOptions" />
        </a-form-item>

        <template v-if="form.platform === 'user'">
          <a-form-item label="选择同事（站内好友）">
            <a-select
              v-model:value="form.chat"
              :options="dirOptions"
              show-search
              placeholder="按姓名或账号搜索"
              :filter-option="filterDir"
            />
          </a-form-item>
        </template>

        <template v-else>
          <a-form-item label="姓名">
            <a-input v-model:value="form.name" placeholder="联系人显示名" />
          </a-form-item>
          <a-form-item label="会话名（群名 / 单聊名）">
            <a-input v-model:value="form.chat" placeholder="例如：研发协作群" />
          </a-form-item>
        </template>
      </a-form>
    </a-modal>

    <!-- 发消息 -->
    <a-modal v-model:open="showSend" :title="'给 ' + (sendTo?.name || '') + ' 发消息'" :confirm-loading="sending" @ok="submitSend">
      <div style="font-size: 12px; color: var(--text-3); margin-bottom: 8px">
        {{ platformName(sendTo?.platform) }}{{ sendTo?.platform === 'user' ? ' · 站内信' : ' · 经统一发送路由' }}
      </div>
      <a-textarea v-model:value="sendText" :rows="4" placeholder="输入消息内容…" />
    </a-modal>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message, Modal } from 'ant-design-vue'
import {
  store, loadContacts, loadDirectory, addFriend, removeFriend, sendToFriend, platformName, openChat,
} from '../store'

const showAdd = ref(false)
const showSend = ref(false)
const adding = ref(false)
const sending = ref(false)
const sendText = ref('')
const sendTo = ref(null)
const directory = ref([])
const form = ref({ platform: 'user', name: '', chat: '' })

const platOptions = [
  { value: 'user', label: '站内好友' },
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'wechat', label: '微信' },
]

const dirOptions = computed(() =>
  directory.value.map(u => ({ value: u.account, label: `${u.name}（${u.account}）` })))

function filterDir(input, option) {
  return (option.label || '').toLowerCase().includes(input.toLowerCase())
}

function dot(p) { return `var(--dot-${p}, #8d9199)` }

async function openAdd() {
  showAdd.value = true
  form.value = { platform: 'user', name: '', chat: '' }
  directory.value = await loadDirectory()
}

async function submitAdd() {
  const f = form.value
  if (f.platform === 'user' && !f.chat) { message.warning('请选择同事'); return }
  if (f.platform !== 'user' && !f.name.trim()) { message.warning('请填写姓名'); return }
  adding.value = true
  try {
    await addFriend({
      platform: f.platform,
      name: f.platform === 'user' ? (directory.value.find(u => u.account === f.chat)?.name || f.chat) : f.name.trim(),
      chat: f.chat.trim(),
    })
    message.success('已添加')
    showAdd.value = false
  } catch (e) {
    message.error(e.message || '添加失败')
  } finally {
    adding.value = false
  }
}

function remove(c) {
  Modal.confirm({
    title: `删除联系人「${c.name}」？`,
    onOk: async () => { await removeFriend(c.id); message.success('已删除') },
  })
}

function openSend(c) {
  // 站内好友：已有会话则直接进右侧聊天（与旧版一致），否则弹出发送框
  if (c.platform === 'user') {
    const key = `user:${c.chat}`
    const existing = store.messages.find(m => m.platform === 'user' && (m.convId === key || m.sender === c.name))
    if (existing) { openChat(existing.id); return }
  }
  sendTo.value = c
  sendText.value = ''
  showSend.value = true
}

async function submitSend() {
  if (!sendText.value.trim()) { message.warning('请输入内容'); return }
  sending.value = true
  try {
    const r = await sendToFriend({
      platform: sendTo.value.platform,
      sender: sendTo.value.name,
      chat: sendTo.value.chat || sendTo.value.name,
      text: sendText.value.trim(),
    })
    if (r && r.ok) {
      message.success('已发送')
      showSend.value = false
      sendText.value = ''
    } else {
      message.error((r && r.reason) || '发送失败')
    }
  } catch (e) {
    message.error(e.message || '发送失败')
  } finally {
    sending.value = false
  }
}
</script>
