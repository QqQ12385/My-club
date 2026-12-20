<template>
  <div class="overview">
    <div style="display: flex; align-items: baseline; gap: 10px; margin-bottom: 14px">
      <b style="font-size: 15px">工作台概览</b>
      <span style="font-size: 11.5px; color: var(--text-3)">选择左侧会话即可直接回复，消息自动转换平台格式</span>
    </div>

    <div class="ov-grid">
      <!-- 今日概览 -->
      <div class="ov-card">
        <div class="ov-title">今日概览</div>
        <div class="ov-nums">
          <div class="ov-num"><b>{{ todayCount }}</b><span>今日新消息</span></div>
          <div class="ov-num"><b>{{ unread }}</b><span>未读</span></div>
          <div class="ov-num"><b>{{ replied }}</b><span>已回复</span></div>
          <div class="ov-num"><b>{{ todoOpen }}</b><span>待办</span></div>
        </div>
      </div>

      <!-- 待处理事项 -->
      <div class="ov-card">
        <div class="ov-title">
          待处理事项
          <a-button type="link" size="small" style="margin-left: auto; padding: 0" @click="gotoTodos">全部待办 ›</a-button>
        </div>
        <template v-if="topTodos.length">
          <div v-for="t in topTodos" :key="t.id" class="ov-todo" @click="gotoTodos">
            <span>{{ clean(t.content) }}</span>
            <span style="color: var(--text-3)">{{ t.time }}</span>
          </div>
        </template>
        <div v-else style="font-size: 12.5px; color: var(--text-3)">✅ 暂无待办</div>
      </div>

      <!-- 业务闭环（竖排带序号，与原版一致） -->
      <div class="ov-card">
        <div class="ov-title">业务闭环</div>
        <div class="ov-steps">
          <div class="ov-step">
            <span class="idx">1</span><span>平台接收</span><span class="line"></span><span style="color: var(--text-3)">→</span>
          </div>
          <div class="ov-step">
            <span class="idx">2</span><span>统一展示</span><span class="line"></span><span style="color: var(--text-3)">→</span>
          </div>
          <div class="ov-step">
            <span class="idx">3</span><span>回复转换</span><span class="line"></span><span style="color: var(--text-3)">→</span>
          </div>
          <div class="ov-step">
            <span class="idx">4</span><span>状态回流</span>
          </div>
        </div>
        <div class="ov-note">{{ flowNote }}</div>
      </div>

      <!-- 采集任务 -->
      <div class="ov-card">
        <div class="ov-title">RPA 采集任务</div>
        <div v-for="r in rpaRows" :key="r.platform" class="ov-rpa-row">
          <span class="plat">
            <i class="flag-dot" :style="{ background: 'var(--dot-' + r.platform + ')' }"></i>
            {{ platformName(r.platform) }}
          </span>
          <span class="meta">上次采集 {{ r.lastRun }} · 每 2 分钟轮询</span>
          <span style="color: var(--text-3)">成功率 {{ r.rate }}</span>
          <a-button size="small" type="link" @click="sync(r.platform)">手动同步</a-button>
        </div>
      </div>

      <!-- 赛题三层覆盖 -->
      <div class="ov-card">
        <div class="ov-title">赛题三层覆盖</div>
        <div v-for="l in levels" :key="l.no" class="lv-row">
          <span class="lv-no">{{ l.no }}</span>
          <div class="lv-body">
            <b>{{ l.name }}</b>
            <span>{{ l.desc }}</span>
          </div>
          <span class="lv-state" :class="l.state">{{ l.stateText }}</span>
        </div>
      </div>

      <!-- AI 今日摘要 -->
      <div class="ov-card">
        <div class="ov-title">
          AI 今日摘要
          <span class="ov-engine">{{ aiSummary.engine === 'deepseek' ? 'DeepSeek' : '规则引擎' }}</span>
          <a-button
            type="link" size="small" style="margin-left: auto; padding: 0"
            :loading="aiSummary.loading" @click="loadAiSummary"
          >刷新</a-button>
        </div>
        <div class="ai-summary-text">
          {{ aiSummary.loading ? '正在生成摘要…' : (aiSummary.text || '点「刷新」生成今日摘要') }}
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { message } from 'ant-design-vue'
import {
  store, todoList, unreadCount, repliedCount, platformName, manualSync,
  aiSummary, loadAiSummary, levelOf,
} from '../store'

const todayCount = computed(() => store.messages.filter(m => (m.day || 'today') === 'today').length)
const unread = computed(() => unreadCount())
const replied = computed(() => repliedCount())
const todoOpen = computed(() => todoList().filter(t => !t.done).length)
const topTodos = computed(() => todoList().filter(t => !t.done).slice(0, 3))

// 赛题三层：机器人 / 群聊 / 通讯录人员（判定看会话人数，不看名字）
const levels = computed(() => {
  const cnt = { l1: 0, l2: 0, l3: 0 }
  store.messages.forEach(m => { cnt[levelOf(m).key] += 1 })
  return [
    {
      no: '1', name: '平台 / 机器人对话',
      desc: `群机器人 Webhook、系统通知推送${cnt.l1 ? ` · ${cnt.l1} 条` : ''}`,
      state: 'ok', stateText: '已覆盖',
    },
    {
      no: '2', name: '群聊对话',
      desc: `同一会话多人发言即判为群聊${cnt.l2 ? ` · 现有 ${cnt.l2} 条` : ''}`,
      state: 'ok', stateText: '已覆盖',
    },
    {
      no: '3', name: '通讯录人员对话',
      desc: `一对一单聊：站内好友已打通，平台侧待后端${cnt.l3 ? ` · 现有 ${cnt.l3} 条` : ''}`,
      state: 'part', stateText: '部分覆盖',
    },
  ]
})

onMounted(() => {
  if (!aiSummary.text) loadAiSummary()
})

const flowNote = computed(() => {
  const pending = store.messages.filter(m =>
    m.status === 'received' || m.status === 'processing' || m.status === 'failed').length
  return `当前 ${store.messages.length} 条消息已进入统一入口，其中待处理 ${pending} 条`
})

// 与原版 MOCK_RPA 一致的展示数据（对接后端后由真实采集任务回报替换）
const rpaRows = [
  { platform: 'feishu', lastRun: '15:58', rate: '100%' },
  { platform: 'wechat', lastRun: '15:56', rate: '98.7%' },
  { platform: 'dingtalk', lastRun: '15:59', rate: '100%' },
]

function clean(c) { return (c || '').replace(/^【待办】\s*/, '') }
function gotoTodos() { store.tab = 'todos' }

async function sync(platform) {
  const pname = platformName(platform)
  const sender = window.prompt(`同步「${pname}」消息\n请输入消息发送人：`, `${pname}群-小陈`)
  if (sender === null) return
  const content = window.prompt(`同步「${pname}」消息\n请输入消息内容（复制群里的原文）：`)
  if (content === null || !content.trim()) { message.info('已取消同步'); return }
  const chat = window.prompt(`同步「${pname}」消息\n请输入群/会话名：`, '研发协作群')
  if (chat === null) return

  const res = await manualSync(platform, sender.trim(), chat.trim(), content.trim())
  if (res.ok) {
    message.success(res.duplicated ? '消息已存在，跳过（去重生效）' : `已同步${pname}消息：${sender}`)
  } else {
    message.error(res.reason || '同步失败')
  }
}
</script>
