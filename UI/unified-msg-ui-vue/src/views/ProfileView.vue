<template>
  <div class="view-layer">
    <div class="view-bar">
      <a-button type="text" @click="$emit('close')">← 返回消息中心</a-button>
      <b>个人资料</b>
      <a-button size="small" style="margin-left: auto" @click="onLogout">退出登录</a-button>
    </div>

    <div class="view-body">
      <!-- 身份卡 -->
      <div class="view-card" style="display: flex; align-items: center; gap: 18px; margin-bottom: 16px">
        <div class="avatar-edit" style="width: 60px; height: 60px" title="点击更换我的头像" @click="pickMyAvatar">
          <div class="my-avatar">
            <img v-if="selfPic" :src="selfPic" alt="我的头像" />
            <template v-else>{{ (u.name || '?').slice(0, 1) }}</template>
          </div>
          <i class="avatar-edit-mask">换</i>
        </div>
        <input ref="avatarInput" type="file" accept="image/*" style="display: none" @change="onMyAvatarPicked" />
        <div style="flex: 1">
          <div style="display: flex; align-items: center; gap: 8px">
            <b style="font-size: 18px">{{ u.name || '—' }}</b>
            <a-tag>{{ u.role || '用户' }}</a-tag>
          </div>
          <div style="font-size: 12.5px; color: var(--text-3); margin-top: 5px">
            {{ u.dept || '—' }} · {{ u.org || '—' }}
          </div>
          <div style="font-size: 12px; color: var(--text-3); margin-top: 3px">
            工号 {{ u.staffNo || '—' }} · {{ u.city || '—' }} · {{ u.tz || '—' }}
          </div>
        </div>
        <div style="display: flex; gap: 26px; text-align: center">
          <div>
            <div style="font-size: 22px; font-weight: bold">{{ connected }}</div>
            <div style="font-size: 12px; color: var(--text-3)">已接入平台</div>
          </div>
          <div>
            <div style="font-size: 22px; font-weight: bold">{{ unread }}</div>
            <div style="font-size: 12px; color: var(--text-3)">未读消息</div>
          </div>
          <div>
            <div style="font-size: 22px; font-weight: bold">{{ replied }}</div>
            <div style="font-size: 12px; color: var(--text-3)">已回复</div>
          </div>
        </div>
      </div>

      <div class="view-grid">
        <div class="view-card">
          <div class="view-card-title">
            基本信息
            <a-button type="link" size="small" style="float: right; padding: 0" @click="startEdit" v-if="!editing">修改</a-button>
          </div>

          <template v-if="editing">
            <div class="kv"><span>姓名</span><a-input v-model:value="form.name" size="small" style="width: 62%" /></div>
            <div class="kv"><span>企业邮箱</span><a-input v-model:value="form.email" size="small" style="width: 62%" /></div>
            <div class="kv"><span>手机</span><a-input v-model:value="form.phone" size="small" style="width: 62%" /></div>
            <div class="kv"><span>所在地</span><a-input v-model:value="form.city" size="small" style="width: 62%" /></div>
            <div class="kv"><span>工号</span><b style="color: var(--text-3)">{{ u.staffNo || '—' }}（企业目录同步）</b></div>
            <div class="kv"><span>部门</span><b style="color: var(--text-3)">{{ u.dept || '—' }}（企业目录同步）</b></div>
            <div style="display: flex; gap: 8px; margin-top: 12px; justify-content: flex-end">
              <a-button size="small" @click="editing = false">取消</a-button>
              <a-button size="small" type="primary" :loading="saving" @click="saveEdit">保存修改</a-button>
            </div>
          </template>

          <template v-else>
            <div class="kv"><span>姓名</span><b>{{ u.name || '—' }}</b></div>
            <div class="kv"><span>账号</span><b>{{ u.email || '—' }}</b></div>
            <div class="kv"><span>工号</span><b>{{ u.staffNo || '—' }}</b></div>
            <div class="kv"><span>部门</span><b>{{ u.dept || '—' }}</b></div>
            <div class="kv"><span>企业</span><b>{{ u.org || '—' }}</b></div>
            <div class="kv"><span>手机</span><b>{{ u.phone || '—' }}</b></div>
            <div class="kv"><span>所在地 / 时区</span><b>{{ u.city || '—' }} · {{ u.tz || '—' }}</b></div>
            <div class="kv"><span>入职时间</span><b>{{ u.joinedAt || '—' }}</b></div>
          </template>
        </div>

        <div class="view-card">
          <div class="view-card-title">账号与安全</div>
          <div class="kv"><span>登录方式</span><b>{{ u.loginType || '账号密码登录' }}</b></div>
          <div class="kv"><span>二次验证</span><b>{{ u.twoFactor ? '已开启' : '未开启' }}</b></div>
          <div class="kv"><span>最近登录</span><b>{{ u.lastLogin?.time || '—' }}</b></div>
          <div class="kv"><span>登录设备</span><b>{{ u.lastLogin?.device || '—' }}</b></div>
          <div class="kv"><span>登录 IP</span><b>{{ u.lastLogin?.ip || '—' }}</b></div>
          <a-button
            v-if="isAdmin"
            size="small"
            style="margin-top: 12px"
            @click="$emit('openUsers')"
          >成员管理</a-button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message, Modal } from 'ant-design-vue'
import { store, doLogout, unreadCount, repliedCount } from '../store'
import { patchMe } from '../api'
import { selfAvatar, setAvatar, fileToAvatarDataUrl, SELF_KEY } from '../avatars'

defineEmits(['close'])

const u = computed(() => store.user || {})
const isAdmin = computed(() => (u.value.role || '').includes('管理员'))
const connected = computed(() => store.apps.filter(a => a.connected).length)
const unread = computed(() => unreadCount())
const replied = computed(() => repliedCount())
const selfPic = computed(() => selfAvatar())

const avatarInput = ref(null)
function pickMyAvatar() { if (avatarInput.value) avatarInput.value.click() }
async function onMyAvatarPicked(e) {
  const f = e.target.files && e.target.files[0]
  e.target.value = ''
  if (!f) return
  try {
    const url = await fileToAvatarDataUrl(f, 160)
    setAvatar('', SELF_KEY, url)
    message.success('头像已更换')
  } catch (err) {
    message.error((err && err.message) || '头像更换失败')
  }
}

const editing = ref(false)
const saving = ref(false)
const form = ref({ name: '', email: '', phone: '', city: '' })

function startEdit() {
  form.value = {
    name: u.value.name || '',
    email: u.value.email || '',
    phone: u.value.phone || '',
    city: u.value.city || '',
  }
  editing.value = true
}

async function saveEdit() {
  if (!form.value.name.trim()) { message.warning('姓名不能为空'); return }
  if (form.value.email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(form.value.email)) {
    message.warning('企业邮箱格式不正确'); return
  }
  saving.value = true
  try {
    const data = await patchMe({
      name: form.value.name.trim(),
      email: form.value.email.trim(),
      phone: form.value.phone.trim(),
      city: form.value.city.trim(),
    })
    if (data) store.user = data
    else store.user = { ...store.user, ...form.value }
    editing.value = false
    message.success('已保存')
  } catch (e) {
    message.error(e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

function onLogout() {
  Modal.confirm({
    title: '确认退出登录？',
    onOk: async () => {
      await doLogout()
      message.success('已退出登录')
    },
  })
}
</script>

<style scoped>
.kv { display: flex; justify-content: space-between; font-size: 12.5px; padding: 5px 0; border-bottom: 1px dashed #f2f0ee; }
.kv span { color: var(--text-3); }
.kv b { font-weight: normal; }
</style>
