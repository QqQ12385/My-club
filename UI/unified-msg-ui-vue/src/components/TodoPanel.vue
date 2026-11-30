<template>
  <div class="todo-wrap">
    <!-- 自己添加待办 -->
    <div class="todo-add">
      <a-input
        v-model:value="draft"
        size="small"
        placeholder="写一条自己的待办，回车或点 + 添加"
        allow-clear
        @pressEnter="onAdd"
      />
      <a-button size="small" type="primary" class="todo-add-btn" title="添加待办" @click="onAdd">+</a-button>
    </div>

    <div
      v-for="t in todos"
      :key="t.id"
      class="todo-item"
      :class="{ done: t.done }"
    >
      <a-checkbox :checked="t.done" @change="toggleTodo(t.id)" style="margin-top: 3px" />
      <div style="flex: 1; min-width: 0" @click="openItem(t)">
        <div class="todo-title">{{ cleanContent(t.content) }}</div>
        <div class="todo-meta">
          <span>{{ t.type === 'custom' ? '自己添加' : platformName(t.platform) }}</span>
          <span>{{ t.sender }}</span>
          <span>{{ t.time }}</span>
        </div>
      </div>
      <a-button
        v-if="t.type === 'custom'"
        size="small" type="text" class="todo-del"
        title="删除这条待办"
        @click.stop="onRemove(t.id)"
      >删除</a-button>
    </div>

    <a-empty v-if="!todos.length" description="暂无待办事项" style="margin-top: 40px">
      <template #description>
        <div style="font-size: 12.5px; color: var(--text-3); line-height: 1.8">
          暂无待办事项<br />
          上面输入框可以直接写一条
        </div>
      </template>
    </a-empty>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import {
  store, todoList, toggleTodo as toggle, openChat, platformName, addTodo, removeTodo,
} from '../store'

const todos = computed(() => todoList())
const draft = ref('')

function cleanContent(c) {
  return (c || '').replace(/^【待办】\s*/, '')
}

function toggleTodo(id) {
  toggle(id)
  const item = todos.value.find(t => t.id === id)
  if (item && item.done) message.success('待办已完成，处理状态已回流原平台')
}

function onAdd() {
  const r = addTodo(draft.value)
  if (!r) { message.warning('先写点内容再添加'); return }
  draft.value = ''
  message.success('已添加待办')
}

function onRemove(id) {
  removeTodo(id)
  message.success('已删除待办')
}

function openItem(t) {
  if (t.type === 'custom') return   // 自己添加的不是会话，点了不跳转
  openChat(t.id)
}
</script>
