<template>
  <div class="ct-wrap">
    <div class="ct-head">
      <div class="ct-count">
        <span class="ct-n"><b>{{ userList.length }}</b> 站内好友</span>
        <i class="ct-sep">·</i>
        <span class="ct-n"><b>{{ platList.length }}</b> 平台联系人</span>
      </div>
      <a-button type="link" size="small" style="padding: 0" @click="openImport">从通讯录导入</a-button>
      <i class="ct-sep">·</i>
      <a-button type="link" size="small" style="padding: 0" @click="openAdd">+ 添加</a-button>
    </div>

    <!-- 站内 / 平台先分开，避免两类账号混在一列里看不出区别 -->
    <div class="ct-filter">
      <button
        v-for="f in filters" :key="f.key"
        class="ct-fbtn" :class="{ on: filter === f.key }"
        @click="filter = f.key"
      >{{ f.name }}<b>{{ f.n }}</b></button>
    </div>

    <template v-for="g in groups" :key="g.key">
      <div v-if="g.list.length" class="ct-sec">
        <div class="ct-sec-head">
          <span class="ct-sec-t">{{ g.title }}</span>
          <b class="ct-sec-n">{{ g.list.length }}</b>
          <i class="ct-sec-h">{{ g.hint }}</i>
        </div>

        <div
          v-for="c in g.list" :key="c.id"
          class="conv-item"
          :class="{ active: store.currentContactKey === contactKeyOfContact(c) }"
          @click="openContact(c)"
        >
          <span class="avatar-edit" title="点击更换头像" @click.stop="pickAvatar(c)">
            <ConvAvatar :msg="{ platform: c.platform, sender: c.name }" :name="c.name" />
            <i class="avatar-edit-mask">换</i>
          </span>
          <div class="conv-main">
            <div class="conv-top">
              <span class="conv-name">{{ c.name }}</span>
              <span class="ct-tag" :class="g.key === 'user' ? 'internal' : 'plat'">
                {{ g.key === 'user' ? '站内' : platformName(c.platform) }}
              </span>
            </div>
            <div class="conv-preview">
              <template v-if="g.key === 'user'">账号 {{ c.chat || c.name }} · 站内信直达</template>
              <template v-else>
                {{ platformName(c.platform) }}账号{{ c.chat ? ' · 「' + c.chat + '」' : '' }}
              </template>
            </div>
          </div>
          <a-button type="text" size="small" title="从联系人里删除" @click.stop="remove(c)">×</a-button>
        </div>
      </div>
    </template>

    <a-empty v-if="!shown.length" :description="store.contacts.length ? '该分类下还没有联系人' : '还没有好友，点右上角「+ 添加」'" style="margin-top: 32px" />

    <!-- 添加好友 -->
    <a-modal v-model:open="showAdd" title="添加联系人" :confirm-loading="adding" @ok="submitAdd">
      <a-form layout="vertical">
        <a-form-item label="类型">
          <a-select v-model:value="form.platform" :options="platOptions" />
        </a-form-item>

        <template v-if="form.platform === 'user'">
          <a-form-item label="选择同事（站内好友，走站内信）">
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
          <a-form-item :label="form.platform === 'wechat' ? '对方微信昵称 / 本机会话名' : '姓名'">
            <a-input v-model:value="form.name" placeholder="联系人显示名" />
          </a-form-item>
          <a-form-item label="会话名（群名 / 单聊名，可留空）">
            <a-input v-model:value="form.chat" placeholder="例如：研发协作群" />
          </a-form-item>
        </template>
      </a-form>
    </a-modal>

    <!-- 从平台通讯录导入同事：钉钉 userId / 飞书 open_id / 企业微信 userid / 微信会话 -->
    <a-modal
      v-model:open="showImport"
      title="从通讯录导入联系人"
      width="560px"
      :confirm-loading="impBusy"
      ok-text="导入所选"
      cancel-text="取消"
      @ok="submitImport"
    >
      <div class="imp-bar">
        <a-select
          v-model:value="impPlatform"
          :options="impPlatOptions"
          style="width: 150px"
          @change="loadImport(1)"
        />
        <a-input
          v-model:value="impSearch"
          placeholder="按姓名或 ID 搜索"
          allow-clear
          style="flex: 1"
        />
        <a-button size="small" :loading="impLoading" @click="loadImport(1)">刷新</a-button>
      </div>
      <div v-if="impItems.length" class="imp-ops">
        <a @click="pickAll(true)">全选当前</a>
        <i class="ct-sep">·</i>
        <a @click="pickAll(false)">清空</a>
        <span class="imp-n">已选 {{ impPicked.length }} / 共 {{ impItems.length }} 人</span>
      </div>
      <div v-if="impLoading" class="imp-hint">正在读取通讯录…</div>
      <div v-else-if="impReason" class="imp-hint imp-err">{{ impReason }}</div>
      <div v-else-if="!impFiltered.length" class="imp-hint">没有匹配的成员</div>
      <div v-else class="imp-list">
        <label v-for="it in impFiltered" :key="it.id" class="imp-row">
          <input type="checkbox" :value="it.id" v-model="impPicked" />
          <span class="imp-name">{{ it.name }}</span>
          <span v-if="it.dept" class="imp-dept">{{ it.dept }}</span>
          <span class="imp-id">{{ it.id }}</span>
        </label>
      </div>
      <div class="imp-tip">导入后这些同事会出现在「平台联系人」里，点开即可直接给他发消息；对方在平台里回复后网页能收到。</div>
    </a-modal>

    <input ref="avatarInput" type="file" accept="image/*" style="display: none" @change="onAvatarPicked" />
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message, Modal } from 'ant-design-vue'
import {
  store, loadDirectory, loadContacts, addFriend, removeFriend, platformName, openContactChat, contactKeyOfContact,
} from '../store'
import { fetchDirectory, importContacts } from '../api'
import ConvAvatar from './ConvAvatar.vue'
import { setAvatar, fileToAvatarDataUrl } from '../avatars'

const avatarInput = ref(null)
const avatarTarget = ref(null)
function pickAvatar(c) {
  avatarTarget.value = c
  if (avatarInput.value) avatarInput.value.click()
}
async function onAvatarPicked(e) {
  const f = e.target.files && e.target.files[0]
  e.target.value = ''
  const c = avatarTarget.value
  if (!f || !c) return
  try {
    const url = await fileToAvatarDataUrl(f)
    setAvatar(c.platform, c.name, url)
    message.success('头像已更换')
  } catch (err) {
    message.error((err && err.message) || '头像更换失败')
  }
}

const showAdd = ref(false)
const adding = ref(false)
const directory = ref([])
const filter = ref('all')
const form = ref({ platform: 'user', name: '', chat: '' })

const platOptions = [
  { value: 'user', label: '站内好友（系统内账号）' },
  { value: 'dingtalk', label: '钉钉联系人' },
  { value: 'feishu', label: '飞书联系人' },
  { value: 'wechat', label: '个人微信联系人' },
  { value: 'wecom', label: '企业微信联系人' },
]

const userList = computed(() => store.contacts.filter(c => c.platform === 'user'))
const platList = computed(() => store.contacts.filter(c => c.platform !== 'user'))

const filters = computed(() => [
  { key: 'all', name: '全部', n: store.contacts.length },
  { key: 'user', name: '站内好友', n: userList.value.length },
  { key: 'platform', name: '平台联系人', n: platList.value.length },
])

const shown = computed(() => (filter.value === 'all'
  ? store.contacts
  : (filter.value === 'user' ? userList.value : platList.value)))

// 分组：站内 = 本系统账号（走站内信）；平台 = 钉钉/飞书/微信/企微的外部账号（走各自通道）
const groups = computed(() => [
  { key: 'user', title: '站内好友', hint: '本系统注册账号，发送走站内信', list: filter.value === 'platform' ? [] : userList.value },
  { key: 'platform', title: '平台联系人', hint: '钉钉 / 飞书 / 微信 / 企业微信账号，走对应平台通道', list: filter.value === 'user' ? [] : platList.value },
])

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
    content: '只从联系人清单移除，不会删除历史消息和平台账号。',
    okText: '删除',
    okType: 'danger',
    cancelText: '取消',
    onOk: async () => { await removeFriend(c.id); message.success('已删除') },
  })
}

function openContact(c) {
  // 直接进右侧聊天：有历史就打开，没有就开一个「新会话」（会自动切回消息页三栏）
  openContactChat(c)
}

/* ---------- 从平台通讯录导入同事（钉钉 / 飞书 / 企业微信 / 个人微信） ---------- */
const showImport = ref(false)
const impPlatform = ref('dingtalk')
const impLoading = ref(false)
const impBusy = ref(false)
const impItems = ref([])
const impReason = ref('')
const impPicked = ref([])
const impSearch = ref('')
const impPlatOptions = [
  { value: 'dingtalk', label: '钉钉通讯录' },
  { value: 'feishu', label: '飞书通讯录' },
  { value: 'wecom', label: '企业微信通讯录' },
  { value: 'wechat', label: '个人微信会话' },
]
const impFiltered = computed(() => {
  const k = impSearch.value.trim().toLowerCase()
  return impItems.value.filter(it => !k
    || (it.name || '').toLowerCase().includes(k)
    || (it.id || '').toLowerCase().includes(k))
})

async function openImport() {
  showImport.value = true
  impPicked.value = []
  impSearch.value = ''
  await loadImport(1)
}

async function loadImport(refresh = 1) {
  impLoading.value = true
  impReason.value = ''
  impItems.value = []
  impPicked.value = []
  try {
    const r = await fetchDirectory(impPlatform.value, refresh)
    if (r && r.ok) {
      impItems.value = r.items || []
    } else {
      impReason.value = (r && r.reason) || '未读取到成员'
    }
  } catch (e) {
    impReason.value = (e && e.message) || '读取通讯录失败'
  } finally {
    impLoading.value = false
  }
}

function pickAll(on) {
  impPicked.value = on ? impFiltered.value.map(it => it.id) : []
}

async function submitImport() {
  if (!impPicked.value.length) { message.warning('请先勾选要导入的成员'); return }
  impBusy.value = true
  try {
    const r = await importContacts({ platform: impPlatform.value, ids: impPicked.value, all: false })
    await loadContacts()
    message.success(`导入完成：共 ${r.total || impPicked.value.length} 人，新增 ${r.added || 0} 人`)
    showImport.value = false
  } catch (e) {
    message.error((e && e.message) || '导入失败')
  } finally {
    impBusy.value = false
  }
}
</script>

<style scoped>
.ct-wrap { padding: 8px 0 16px; }
.ct-head { display: flex; align-items: center; padding: 0 14px 8px; }
.ct-count { font-size: 11.5px; color: var(--text-3); }
.ct-count b { font-size: 12.5px; color: var(--text-1); }
.ct-sep { margin: 0 6px; font-style: normal; }

.ct-filter { display: flex; gap: 6px; padding: 0 14px 8px; }
.ct-fbtn {
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-2);
  font-size: 11.5px;
  padding: 2px 9px;
  border-radius: 12px;
  cursor: pointer;
  line-height: 18px;
}
.ct-fbtn b { margin-left: 5px; font-weight: 600; color: var(--text-3); }
.ct-fbtn.on { border-color: var(--primary); color: var(--primary); background: rgba(176, 116, 56, 0.08); }
.ct-fbtn.on b { color: var(--primary); }

.ct-sec { margin-bottom: 6px; }
.ct-sec-head { display: flex; align-items: baseline; gap: 6px; padding: 8px 14px 4px; }
.ct-sec-t { font-size: 11.5px; font-weight: 600; color: var(--text-2); }
.ct-sec-n { font-size: 11px; color: var(--text-3); font-weight: 500; }
.ct-sec-h { font-size: 10.5px; color: var(--text-3); font-style: normal; margin-left: auto; }

.ct-tag {
  font-size: 10px;
  line-height: 15px;
  padding: 0 5px;
  border-radius: 3px;
  margin-left: 6px;
  flex-shrink: 0;
}
/* 站内好友用实心标签，平台联系人用描边标签——一眼能分开 */
.ct-tag.internal { color: #fff; background: var(--primary); }
.ct-tag.plat { color: var(--text-3); border: 1px solid var(--line); background: transparent; }
.ct-wrap :deep(.conv-preview) { color: var(--text-3); }

/* 从通讯录导入弹窗 */
.imp-bar { display: flex; gap: 8px; align-items: center; margin-bottom: 8px; }
.imp-ops { display: flex; align-items: center; gap: 4px; font-size: 12px; margin-bottom: 6px; }
.imp-ops a { color: var(--primary); cursor: pointer; }
.imp-n { margin-left: auto; color: var(--text-3); }
.imp-hint { padding: 22px 0; text-align: center; color: var(--text-3); font-size: 12.5px; }
.imp-err { color: #c0564a; white-space: pre-wrap; line-height: 1.7; }
.imp-list {
  max-height: 320px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 4px;
}
.imp-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
}
.imp-row:hover { background: var(--hover, rgba(0, 0, 0, 0.04)); }
.imp-name { color: var(--text-1); font-weight: 500; }
.imp-dept { font-size: 11px; color: var(--text-3); }
.imp-id {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--text-3);
  font-family: ui-monospace, Menlo, Consolas, monospace;
  max-width: 170px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.imp-tip { margin-top: 10px; font-size: 11.5px; color: var(--text-3); line-height: 1.6; }
</style>
