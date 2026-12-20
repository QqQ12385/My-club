<template>
  <div class="view-layer">
    <div class="view-bar">
      <a-button type="text" @click="$emit('close')">← 返回消息中心</a-button>
      <b>应用连接</b>
      <a-button size="small" type="primary" style="margin-left: 16px" @click="openAdd">+ 添加应用</a-button>
      <span style="margin-left: auto; font-size: 12.5px; color: var(--text-3)">
        已连接 {{ connected }}/{{ store.apps.length }}
      </span>
    </div>

    <div class="view-body">
      <div class="view-grid">
        <div v-for="a in store.apps" :key="a.key" class="view-card">
          <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 4px">
            <span class="flag-dot" :style="{ background: dot(a.key) }"></span>
            <b style="font-size: 14.5px">{{ nameOf(a.key) }}</b>
            <span class="pill" :class="a.connected ? 'ok' : ''" style="margin-left: auto">
              <i class="dot"></i>{{ a.connected ? '已连接' : '未连接' }}
            </span>
          </div>
          <div style="font-size: 12px; color: var(--text-3); margin-bottom: 12px">{{ a.note }}</div>

          <div class="kv"><span>接入账号</span><b>{{ a.account || '—' }}</b></div>
          <div class="kv"><span>所属组织</span><b>{{ a.org || '—' }}</b></div>
          <div class="kv"><span>上次同步</span><b>{{ a.last_sync || '—' }}</b></div>
          <div class="kv"><span>成功率</span><b>{{ a.success_rate || '—' }}</b></div>
          <div class="kv"><span>主 / 备通道</span><b>{{ planText(a.key) }}</b></div>

          <div style="display: flex; gap: 8px; margin-top: 14px; flex-wrap: wrap">
            <a-button size="small" :loading="busy === a.key + ':test'" @click="doTest(a.key)">测试连接</a-button>
            <a-button size="small" :loading="busy === a.key + ':ch'" @click="doSwitch(a.key)">切换主备</a-button>
            <a-button
              v-if="a.connected"
              size="small"
              danger
              :loading="busy === a.key + ':disc'"
              @click="doDisconnect(a.key)"
            >断开</a-button>
            <a-button v-else size="small" type="primary" :loading="busy === a.key + ':conn'" @click="doConnect(a.key)">
              连接
            </a-button>
          </div>
        </div>
      </div>

      <div class="view-card" style="margin-top: 16px">
        <div class="view-card-title">双通道机制</div>
        <p style="font-size: 13px; line-height: 1.9; color: var(--text-2)">
          每个平台配置一条主通道和一条备用通道：<b>API</b>（官方开放接口，实时、有回执）与
          <b>RPA</b>（界面自动化，覆盖无接口平台）。主通道失败时自动切备用通道重发，
          失败原因写回气泡，可在会话内重试。
        </p>
      </div>
    </div>

    <!-- 添加应用 -->
    <a-modal v-model:open="showAdd" title="添加应用" :confirm-loading="adding" @ok="submitAdd">
      <a-form layout="vertical">
        <a-form-item label="平台">
          <a-select v-model:value="form.key" :options="addable" />
        </a-form-item>
        <a-form-item label="接入账号（可留空用默认）">
          <a-input v-model:value="form.account" placeholder="例如：gary@xingchen-tech.com" />
        </a-form-item>
        <a-form-item label="所属组织（可留空）">
          <a-input v-model:value="form.org" />
        </a-form-item>
        <a-form-item label="说明（可留空）">
          <a-input v-model:value="form.note" />
        </a-form-item>
        <div style="font-size: 12px; color: var(--text-3); line-height: 1.8">
          仅支持已实现收发逻辑的平台（钉钉 / 飞书 / 微信）。新平台需要先实现连接器代码，
          再在这里启用。
        </div>
      </a-form>
    </a-modal>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import {
  store, loadApps, connectPlatform, disconnectPlatform, testPlatform, switchPlatformChannel, CHANNEL_PLAN,
} from '../store'
import { fetchApps, addApp } from '../api'

defineEmits(['close'])

const busy = ref('')
const showAdd = ref(false)
const adding = ref(false)
const form = ref({ key: 'dingtalk', account: '', org: '', note: '' })
const addable = [
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'wechat', label: '微信' },
]
const connected = computed(() => store.apps.filter(a => a.connected).length)

function openAdd() {
  form.value = { key: 'dingtalk', account: '', org: '', note: '' }
  showAdd.value = true
}

async function submitAdd() {
  adding.value = true
  try {
    await addApp(form.value)
    await loadApps()
    message.success('已添加并连接')
    showAdd.value = false
  } catch (e) {
    message.error(e.message || '添加失败')
  } finally {
    adding.value = false
  }
}

const NAMES = { dingtalk: '钉钉', feishu: '飞书', wechat: '微信', wecom: '企业微信' }
function nameOf(k) { return NAMES[k] || k }
function dot(k) { return `var(--dot-${k}, #8d9199)` }
function planText(k) {
  const p = CHANNEL_PLAN[k] || { primary: 'api', backup: 'rpa' }
  // backup 为空 = 该平台没有同受众备用通道（如企业微信只有官方 API），不显示 "API / "
  return p.backup ? `${p.primary.toUpperCase()} / ${p.backup.toUpperCase()}` : p.primary.toUpperCase()
}

async function withBusy(tag, fn) {
  busy.value = tag
  try { await fn() } finally { busy.value = '' }
}

async function doTest(k) {
  await withBusy(k + ':test', async () => {
    try {
      const r = await testPlatform(k)
      message.success(r && r.ok !== false ? `连接正常${r.latency ? '，往返 ' + r.latency : ''}` : '连接测试未通过')
    } catch (e) { message.error(e.message || '测试失败') }
  })
}

async function doSwitch(k) {
  await withBusy(k + ':ch', async () => {
    const p = CHANNEL_PLAN[k] || { primary: 'api', backup: 'rpa' }
    const next = p.primary === 'api' ? 'rpa' : 'api'
    try {
      await switchPlatformChannel(k, next)
      CHANNEL_PLAN[k] = { primary: next, backup: next === 'api' ? 'rpa' : 'api' }
      message.success(`主通道已切换为 ${next.toUpperCase()}`)
    } catch (e) { message.error(e.message || '切换失败') }
  })
}

async function doConnect(k) {
  await withBusy(k + ':conn', async () => {
    try { await connectPlatform(k); message.success('已连接') }
    catch (e) { message.error(e.message || '连接失败') }
  })
}

async function doDisconnect(k) {
  await withBusy(k + ':disc', async () => {
    try { await disconnectPlatform(k); message.success('已断开，历史消息仍可查看') }
    catch (e) { message.error(e.message || '断开失败') }
  })
}

// 进入页面时刷新一次
loadApps().catch(() => fetchApps().catch(() => []))
</script>

<style scoped>
.kv { display: flex; justify-content: space-between; font-size: 12.5px; padding: 4px 0; border-bottom: 1px dashed #f2f0ee; }
.kv span { color: var(--text-3); }
.kv b { font-weight: normal; }
</style>
