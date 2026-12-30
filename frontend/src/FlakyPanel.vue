<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import Icon from './Icon.vue'
import { api } from './api'
import type { FlakyBatch, FlakyCaseSummary, FlakyQuarantine, Run } from './api'

const props = defineProps<{ run: Run }>()
const times = ref(5)
const reasonInput = ref('连跑结果有翻转')
const batch = ref<FlakyBatch>()
const quarantines = ref<FlakyQuarantine[]>([])
const busy = ref(false)
const error = ref('')
let timer: number | undefined

const scopeLabel = () => props.run.fixture === 'good' ? '标准样例' : props.run.fixture === 'faulty' ? '缺陷样例' : '当前项目（隔离只对该项目的后续版本对比生效）'

function post<T>(url: string, body: unknown): Promise<T> {
  return api<T>(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
}

async function loadQuarantines() {
  const data = await api<{ quarantines: FlakyQuarantine[] }>(`/api/flaky/quarantines?scope=${encodeURIComponent(props.run.fixture)}`)
  quarantines.value = data.quarantines
}

async function pollBatch(id: string) {
  window.clearTimeout(timer)
  timer = window.setTimeout(async () => {
    try {
      const data = await api<FlakyBatch>(`/api/flaky/batches/${encodeURIComponent(id)}`)
      batch.value = data
      if (data.status === 'running') pollBatch(id)
    } catch (err) {
      error.value = err instanceof Error ? err.message : '读取批量重跑进度失败。'
    }
  }, 700)
}

async function startBatch() {
  busy.value = true
  error.value = ''
  try {
    batch.value = await post<FlakyBatch>('/api/flaky/rerun', { run_id: props.run.id, times: times.value })
    if (batch.value.status === 'running') pollBatch(batch.value.batch_id)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '启动批量重跑失败。'
  } finally {
    busy.value = false
  }
}

async function quarantineRow(row: FlakyCaseSummary) {
  busy.value = true
  error.value = ''
  try {
    const reason = reasonInput.value.trim() || '连跑结果有翻转'
    const sampleRunIds = row.sample_run_ids.length ? row.sample_run_ids.slice(0, 20) : [props.run.id]
    await post<FlakyQuarantine>('/api/flaky/quarantines', {
      run_id: props.run.id, case_id: row.case_id, reason, sample_run_ids: sampleRunIds,
    })
    await loadQuarantines()
    if (batch.value) {
      batch.value = await api<FlakyBatch>(`/api/flaky/batches/${encodeURIComponent(batch.value.batch_id)}`)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '加入隔离失败。'
  } finally {
    busy.value = false
  }
}

async function releaseRow(item: FlakyQuarantine) {
  busy.value = true
  error.value = ''
  try {
    await post<FlakyQuarantine>('/api/flaky/quarantines/release', { scope: item.scope, case_id: item.case_id })
    await loadQuarantines()
    if (batch.value) {
      batch.value = await api<FlakyBatch>(`/api/flaky/batches/${encodeURIComponent(batch.value.batch_id)}`)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '解除隔离失败。'
  } finally {
    busy.value = false
  }
}

onMounted(() => { loadQuarantines().catch((err: unknown) => { error.value = err instanceof Error ? err.message : '读取隔离列表失败。' }) })
onUnmounted(() => window.clearTimeout(timer))
</script>

<template>
  <section class="surface comparison" aria-label="稳定性与隔离">
    <div class="surface-head">
      <div class="surface-title"><Icon name="layers" :size="17"/> <h2>稳定性与隔离</h2></div>
      <span class="subtle-label">{{ scopeLabel() }}</span>
    </div>
    <div class="comparison-body">
      <p class="aside-empty">每次重跑生成独立运行，不改写历史结果。只有出现 PASS 和 FAIL 翻转才标为疑似 flaky；环境受阻（BLOCKED）和未验证（UNVERIFIED）单独计数，不算翻转。加入隔离需要手动确认。</p>
      <div class="flaky-controls">
        <label>连跑次数
          <select v-model.number="times" class="compare-select" :disabled="busy || batch?.status === 'running'">
            <option :value="3">3 次</option>
            <option :value="5">5 次（默认）</option>
            <option :value="10">10 次</option>
          </select>
        </label>
        <button type="button" class="button" :disabled="busy || batch?.status === 'running' || run.status === 'QUEUED' || run.status === 'RUNNING'" @click="startBatch">
          连跑复测当前目标
        </button>
        <label class="flaky-reason">隔离原因
          <input v-model="reasonInput" type="text" maxlength="300" class="compare-select" :disabled="busy"/>
        </label>
      </div>
      <p v-if="error" class="error-inline" role="alert">{{ error }}</p>

      <template v-if="batch">
        <p class="subtle-label">批次进度：已登记 {{ batch.run_ids.length }} / {{ batch.times }} 次运行，已结束 {{ batch.summary.runs_finished }} 次（{{ batch.status === 'completed' ? '已完成' : batch.status === 'running' ? '进行中' : '已中断' }}）</p>
        <div class="box">
          <table class="flaky-table">
            <thead><tr><th>用例编号</th><th>PASS</th><th>FAIL</th><th>受阻/未验证</th><th>判定</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="row in batch.summary.cases" :key="row.case_id">
                <td><code>{{ row.case_id }}</code></td>
                <td>{{ row.pass }}</td>
                <td>{{ row.fail }}</td>
                <td>{{ row.blocked_unverified }}</td>
                <td>
                  <span v-if="row.quarantined" class="badge" data-tone="warn">已隔离</span>
                  <span v-else-if="row.suspected_flaky" class="badge" data-tone="fail">疑似 flaky</span>
                  <span v-else class="badge" data-tone="pass">未见翻转</span>
                </td>
                <td>
                  <button v-if="!row.quarantined" type="button" class="button button-quiet" :disabled="busy" @click="quarantineRow(row)">加入隔离</button>
                  <span v-else class="subtle-label">见下方隔离列表</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>

      <section aria-label="隔离列表">
        <h3 class="flaky-subhead">隔离列表（{{ quarantines.length }} 条）</h3>
        <div v-if="quarantines.length" class="case-list">
          <div v-for="item in quarantines" :key="item.case_id" class="case-row flaky-q-row">
            <div class="flaky-q-text">
              <strong>{{ item.case_id }}</strong>
              <span class="subtle-label">{{ item.reason }} · 样本 {{ item.sample_run_ids.length }} 次运行</span>
            </div>
            <button type="button" class="button button-quiet" :disabled="busy" @click="releaseRow(item)">解除隔离</button>
          </div>
        </div>
        <p v-else class="aside-empty">当前范围没有隔离中的用例。</p>
      </section>
    </div>
  </section>
</template>

<style scoped>
.flaky-controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 12px 0 }
.flaky-reason { flex: 1; min-width: 200px }
.flaky-reason input { width: 100%; margin-top: 4px }
.flaky-table { border-collapse: collapse; width: 100% }
.flaky-table th, .flaky-table td { text-align: left; padding: 8px; border-bottom: 1px solid var(--border, #d7dde5) }
.flaky-subhead { font-size: 14px; margin: 18px 0 8px }
.flaky-q-row { justify-content: space-between; cursor: default }
.flaky-q-text { display: flex; flex-direction: column; gap: 4px }
</style>
