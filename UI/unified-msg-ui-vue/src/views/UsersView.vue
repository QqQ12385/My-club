<template>
  <div class="view-layer">
    <div class="view-bar">
      <a-button type="text" @click="$emit('close')">← 返回</a-button>
      <b>成员管理</b>
      <span style="margin-left: auto; font-size: 12.5px; color: var(--text-3)">共 {{ users.length }} 人</span>
    </div>

    <div class="view-body">
      <div class="view-card">
        <div class="view-card-title">注册成员</div>
        <a-table :data-source="users" :columns="columns" :pagination="false" row-key="account" size="middle">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'role'">
              <a-select
                :value="record.role"
                size="small"
                style="width: 110px"
                :options="roleOptions"
                @change="(v) => changeRole(record, v)"
              />
            </template>
            <template v-else-if="column.key === 'name'">
              {{ record.name }}
              <span v-if="record.account === store.user?.email" style="font-size: 11px; color: var(--text-3)">（我）</span>
            </template>
          </template>
        </a-table>
      </div>

      <div class="view-card" style="margin-top: 16px">
        <div class="view-card-title">权限说明</div>
        <p style="font-size: 13px; line-height: 1.9; color: var(--text-2)">
          管理员可见全部成员的消息与操作记录，并可调整成员角色；
          普通用户仅能看到自己名下的消息。
        </p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { store } from '../store'
import { fetchUsers, patchUserRole } from '../api'

defineEmits(['close'])

const users = ref([])
const roleOptions = [
  { value: 'user', label: '普通用户' },
  { value: 'admin', label: '管理员' },
]
const columns = [
  { title: '账号', dataIndex: 'account', key: 'account' },
  { title: '姓名', dataIndex: 'name', key: 'name' },
  { title: '角色', dataIndex: 'role', key: 'role', width: 140 },
]

async function load() {
  try { users.value = (await fetchUsers()) || [] }
  catch (e) { message.error(e.message || '加载成员失败（需要管理员权限）') }
}

async function changeRole(record, role) {
  try {
    await patchUserRole(record.account, role)
    record.role = role
    message.success(`已将 ${record.name} 设为${role === 'admin' ? '管理员' : '普通用户'}`)
  } catch (e) {
    message.error(e.message || '修改失败')
  }
}

onMounted(load)
</script>
