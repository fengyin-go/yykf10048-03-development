<template>
  <div class="modal-backdrop" data-testid="destination-view">
    <div class="modal destination-modal">
      <h3>去向对照视图 — 死信 {{ deadletter['死信编号'] }}</h3>
      <p class="page-desc">
        原队列：{{ deadletter['原始队列'] }} ｜ 本轮失败原因：{{ deadletter['失败原因'] }} ｜
        已重投 {{ deadletter['重投次数'] || 0 }} 次
      </p>

      <p v-if="!checklists.length" class="destination-empty">
        暂无重投核对单，可先发起重投生成去向对照。
      </p>

      <section
        v-for="sheet in checklists"
        :key="String(sheet.id)"
        class="destination-sheet"
        :data-testid="`sheet-${sheet['核对单号']}`"
      >
        <header class="sheet-head">
          <strong>{{ sheet['核对单号'] }}</strong>
          <span>状态：{{ sheet.status }}</span>
          <span>承接队列：{{ sheet['承接队列'] || '—' }}</span>
          <span>租约状态：{{ sheet['租约状态'] || '—' }}</span>
        </header>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>队列</th>
                <th>角色</th>
                <th>接收条件</th>
                <th>当前积压</th>
                <th>可接收性</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in candidatesOf(sheet)" :key="item.name">
                <td>{{ item.name }}</td>
                <td>{{ item.role }}</td>
                <td>{{ item.condition }}</td>
                <td>{{ item.backlog }}</td>
                <td>{{ item.acceptable }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <pre class="log-block">{{ sheet['办理记录'] || '暂无办理记录' }}</pre>
        <div v-if="isOpen(sheet)" class="page-actions">
          <button class="btn" type="button" @click="sheetAction(sheet, '登记执行领取')">登记执行领取</button>
          <button class="btn" type="button" @click="sheetAction(sheet, '执行端核实未领')">执行端核实未领</button>
          <button class="btn" type="button" @click="sheetAction(sheet, '登记执行回绝')">登记执行回绝</button>
        </div>
      </section>

      <p class="page-desc">
        受理入口：前往「队列管理」，在候选队列所在行执行「队列确认」并填写核对单号。
      </p>
      <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>
      <div class="page-actions">
        <button
          v-if="!hasOpen"
          class="btn primary"
          type="button"
          data-testid="start-redelivery"
          @click="startRedelivery"
        >
          发起重投
        </button>
        <button class="btn" type="button" data-testid="close-destination" @click="emit('close')">关闭</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { listEntries, runAction } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ deadletter: EntryRow }>()
const emit = defineEmits<{ close: []; changed: [] }>()

const checklists = ref<EntryRow[]>([])
const queues = ref<EntryRow[]>([])
const errorMessage = ref('')

const hasOpen = computed(() =>
  checklists.value.some((sheet) => sheet.status === '待受理' || sheet.status === '已受理'),
)

function isOpen(sheet: EntryRow) {
  return sheet.status === '待受理' || sheet.status === '已受理'
}

async function reload() {
  errorMessage.value = ''
  try {
    const [sheets, queuePage] = await Promise.all([
      listEntries('redelivery', { 死信编号: String(props.deadletter['死信编号'] ?? '') }),
      listEntries('queue'),
    ])
    checklists.value = [...sheets.items].sort((a, b) => Number(b.id) - Number(a.id))
    queues.value = queuePage.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '去向对照读取失败'
  }
}

function candidatesOf(sheet: EntryRow) {
  const names = String(sheet['候选队列'] ?? '')
    .split('、')
    .map((name) => name.trim())
    .filter(Boolean)
  const details = (sheet as unknown as Record<string, unknown>)['条件明细'] as
    | Record<string, string>
    | undefined
  return names.map((name) => {
    const queue = queues.value.find((row) => row['队列名称'] === name)
    const used = Number(queue?.['当前积压'])
    const capacity = Number(queue?.['最大长度'])
    let acceptable = '未登记'
    if (queue) {
      acceptable =
        Number.isFinite(used) && Number.isFinite(capacity)
          ? used < capacity
            ? '可接收'
            : '已满拒收'
          : '条件待核实'
    }
    const roles: string[] = []
    if (name === sheet['原队列']) roles.push('原队列')
    if (name === sheet['承接队列']) roles.push('承接中')
    return {
      name,
      role: roles.join('、') || '候选',
      condition: details?.[name] ?? '—',
      backlog: queue ? `${queue['当前积压']}/${queue['最大长度']}` : '—',
      acceptable,
    }
  })
}

async function startRedelivery() {
  errorMessage.value = ''
  try {
    const result = await runAction('deadletter', Number(props.deadletter.id), '发起重投')
    if (!result.ok) throw new Error(result.message)
    await reload()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '发起重投失败'
  }
}

async function sheetAction(sheet: EntryRow, action: string) {
  errorMessage.value = ''
  let remark: string | undefined
  if (action === '执行端核实未领' || action === '登记执行回绝') {
    const input = window.prompt(
      action === '登记执行回绝' ? '原回绝凭据（可选，留空自动生成）' : '核实说明（可选）',
    )
    if (input === null) return
    remark = input.trim() || undefined
  }
  try {
    const result = await runAction('redelivery', Number(sheet.id), action, remark)
    if (!result.ok) throw new Error(result.message)
    await reload()
    emit('changed')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

onMounted(reload)
</script>
