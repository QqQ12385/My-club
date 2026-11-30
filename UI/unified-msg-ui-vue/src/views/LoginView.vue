<template>
  <div class="login-wrap">
    <div class="login-left">
      <h1>统一消息中心</h1>
      <p>
        钉钉、飞书、微信三处消息收进一个页面，看完就能回，
        回复按平台格式自动转换，状态回流原平台。
      </p>
      <div class="login-feats">
        <span class="login-feat">多平台接入</span>
        <span class="login-feat">API / RPA 双通道</span>
        <span class="login-feat">状态闭环</span>
      </div>
    </div>

    <div class="login-right">
      <div class="login-card">
        <h2>{{ mode === 'login' ? '登录' : '注册' }}</h2>
        <div class="hint">{{ mode === 'login' ? '使用企业账号登录统一消息中心' : '注册后即可使用统一入口' }}</div>

        <a-form layout="vertical" @submit.prevent="submit">
          <a-form-item label="账号">
            <a-input v-model:value="account" size="large" placeholder="账号（字母数字）" allow-clear />
          </a-form-item>

          <a-form-item v-if="mode === 'register'" label="姓名">
            <a-input v-model:value="name" size="large" placeholder="真实姓名" />
          </a-form-item>

          <a-form-item label="密码">
            <a-input-password v-model:value="password" size="large" placeholder="请输入密码" />
          </a-form-item>

          <a-alert v-if="error" type="error" :message="error" show-icon style="margin-bottom: 14px" />

          <div class="login-actions">
            <a-button type="primary" size="large" block :loading="loading" @click="submit">
              {{ mode === 'login' ? '登录' : '注册并登录' }}
            </a-button>
          </div>
        </a-form>

        <div style="display: flex; justify-content: space-between; margin-top: 12px">
          <a-button type="link" size="small" @click="toggleMode">
            {{ mode === 'login' ? '没有账号？去注册' : '已有账号？去登录' }}
          </a-button>
          <a-button type="link" size="small" :loading="qrLoading" @click="dingtalkLogin">
            钉钉扫码登录
          </a-button>
        </div>

        <div class="login-foot">
          演示账号 <b>gary</b> / <b>demo123</b>
          <div style="margin-top: 8px">
            <a-button type="link" size="small" @click="enterDemo">先看界面（演示数据）</a-button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { message } from 'ant-design-vue'
import { doLogin, store, enterDemo, applyAuth } from '../store'
import { register as apiRegister, dingtalkAuthUrl } from '../api'

const mode = ref('login')
const account = ref('gary')
const password = ref('demo123')
const name = ref('')
const loading = ref(false)
const qrLoading = ref(false)
const error = ref('')

function toggleMode() {
  mode.value = mode.value === 'login' ? 'register' : 'login'
  error.value = ''
  if (mode.value === 'register') { account.value = ''; password.value = ''; name.value = '' }
}

async function submit() {
  if (!account.value || !password.value) { error.value = '账号和密码不能为空'; return }
  if (mode.value === 'register' && !name.value.trim()) { error.value = '请填写姓名'; return }
  loading.value = true
  error.value = ''
  try {
    if (mode.value === 'login') {
      await doLogin(account.value.trim(), password.value)
    } else {
      const data = await apiRegister(account.value.trim(), password.value, name.value.trim())
      applyAuth(data.token, data.user)
    }
  } catch (e) {
    error.value = e.status === 401 ? '账号或密码错误' : (e.message || '操作失败，请确认后端已启动')
    store.error = error.value
  } finally {
    loading.value = false
  }
}

/* 钉钉扫码：打开授权页，回调通过 postMessage 回到本页 */
async function dingtalkLogin() {
  qrLoading.value = true
  try {
    const data = await dingtalkAuthUrl()
    if (!data || !data.url) { message.warning('后端未配置钉钉应用，无法扫码登录'); return }

    const onMsg = async (ev) => {
      if (!ev.data || ev.data.type !== 'dingtalk-login') return
      window.removeEventListener('message', onMsg)
      if (ev.data.ok && ev.data.token) {
        applyAuth(ev.data.token, ev.data.user)
      } else {
        message.error(ev.data.reason || '钉钉登录失败')
      }
    }
    window.addEventListener('message', onMsg)

    const win = window.open(data.url, 'dingtalk-login', 'width=460,height=620')
    if (!win) message.warning('浏览器拦截了弹窗，请允许弹窗后重试')
  } catch (e) {
    message.error(e.message || '获取钉钉授权地址失败')
  } finally {
    qrLoading.value = false
  }
}
</script>
