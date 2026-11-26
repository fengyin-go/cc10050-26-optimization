<template>
  <section class="backfill-panel" data-testid="backfill-panel">
    <header class="backfill-head">
      <div>
        <h3>未处理变价补算</h3>
        <p class="backfill-desc">
          按「商品规格 + 发现时间」冻结一轮快照再翻页，迟到记录不挤动页码；
          只把真正选中的待核实变价送去补算。
        </p>
      </div>
      <span v-if="selection" class="chip" data-testid="selection-badge">
        {{ selection.selection_no }} · 第 {{ selection.round }} 轮 · 快照 {{ selection.snapshot_size }} 条
      </span>
    </header>

    <form class="backfill-form" @submit.prevent="freeze">
      <label class="backfill-item">
        <span>商品规格（款式）</span>
        <input
          v-model="filters.商品规格"
          data-testid="backfill-spec"
          placeholder="如 128G 黑色"
          required
        />
      </label>
      <label class="backfill-item">
        <span>发现时间起</span>
        <input v-model="filters.发现时间起" data-testid="backfill-from" placeholder="2026-11-26 00:00" />
      </label>
      <label class="backfill-item">
        <span>发现时间止</span>
        <input v-model="filters.发现时间止" data-testid="backfill-to" placeholder="2026-11-26 12:00" />
      </label>
      <label class="backfill-item narrow">
        <span>每页</span>
        <input v-model.number="pageSize" data-testid="backfill-size" type="number" min="1" max="50" />
      </label>
      <label class="backfill-item narrow">
        <span>续用未提交轮次</span>
        <input v-model="resume" data-testid="backfill-resume" type="checkbox" />
      </label>
      <button class="btn primary" data-testid="backfill-freeze" type="submit">冻结补算范围</button>
      <button
        v-if="lastFilters"
        class="btn ghost"
        data-testid="backfill-restore"
        type="button"
        @click="restoreLast"
      >
        恢复上次条件
      </button>
    </form>

    <p v-if="message" class="backfill-message" data-testid="backfill-message">{{ message }}</p>
    <p v-if="error" class="error-text" data-testid="backfill-error">{{ error }}</p>

    <template v-if="page">
      <div class="backfill-toolbar">
        <span data-testid="backfill-range">
          {{ page.filters.商品规格 }} · {{ page.filters.发现时间起 || '不限' }} ～ {{ page.filters.发现时间止 || '不限' }}
        </span>
        <span class="chip">第 {{ page.page }} / {{ page.pages }} 页 · 共 {{ page.total }} 条</span>
        <span class="chip" data-testid="backfill-chosen">已选 {{ page.chosen.length }} 条</span>
        <span class="chip" data-testid="backfill-selectable">
          本轮可补算 {{ page.selectable_now.length }} 条：{{ page.selectable_now.join('、') || '—' }}
        </span>
        <button
          class="btn"
          data-testid="backfill-prev"
          type="button"
          :disabled="page.page <= 1"
          @click="goPage(page.page - 1)"
        >
          上一页
        </button>
        <button
          class="btn"
          data-testid="backfill-next"
          type="button"
          :disabled="page.page >= page.pages"
          @click="goPage(page.page + 1)"
        >
          下一页
        </button>
        <button
          class="btn primary"
          data-testid="backfill-submit"
          type="button"
          :disabled="!page.chosen.length || page.submitted"
          @click="submit"
        >
          提交补算
        </button>
      </div>

      <table class="data-table backfill-table">
        <thead>
          <tr>
            <th>选</th>
            <th>商品标识</th>
            <th>商品规格</th>
            <th>发生时间</th>
            <th>发现时间</th>
            <th>修订</th>
            <th>修订后价格</th>
            <th>可补算</th>
            <th>归属</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="item in page.items"
            :key="String(item.id)"
            :data-testid="`backfill-row-${item.id}`"
            :data-eligible="String(item.可补算)"
            :data-origin="item.归属"
          >
            <td>
              <input
                type="checkbox"
                :checked="page.chosen.includes(item.id)"
                :disabled="!item.可补算 || page.submitted"
                :data-testid="`backfill-check-${item.id}`"
                @change="toggle(item)"
              />
            </td>
            <td>{{ item.商品标识 }}</td>
            <td>{{ item.商品规格 }}</td>
            <td>{{ item.发生时间 || '—' }}</td>
            <td>{{ item.发现时间 || '—' }}</td>
            <td>r{{ item.修订 }}</td>
            <td>{{ item.旧价格 }} → {{ item.新价格 }}（{{ item.变化幅度 }}）</td>
            <td>
              <span :class="item.可补算 ? 'flag-ok' : 'flag-muted'">{{ item.可补算 ? '可补算' : item.归属 }}</span>
            </td>
            <td class="backfill-note">{{ item.说明 }}</td>
          </tr>
          <tr v-if="!page.items.length">
            <td colspan="9" class="empty-state">该范围没有待核实变价</td>
          </tr>
        </tbody>
      </table>

      <p v-if="page.chosen.length" class="chosen-line" data-testid="backfill-chosen-list">
        跨页已选（仍可送去补算）：{{ page.chosen.join('、') }}
      </p>

      <div v-if="page.late.length" class="late-block" data-testid="backfill-late">
        <h4>翻页期间到达 / 归入下一轮（{{ page.late_count }} 条）</h4>
        <ul>
          <li v-for="item in page.late" :key="String(item.id)">
            {{ item.商品标识 }} · {{ item.商品规格 }} · 发现 {{ item.发现时间 }} · r{{ item.修订 }}
            —— {{ item.说明 }}
          </li>
        </ul>
      </div>
    </template>

    <div v-if="batch" class="batch-block" data-testid="backfill-batch">
      <h4>补算批次 {{ batch.batch_no }}（{{ batch.status }}）</h4>
      <p class="backfill-desc">
        实补 {{ batch.consumed_count }} 条 · 此前已处理 {{ batch.prior_count }} 条 · 回执 {{ batch.receipt_count }} 条
      </p>
      <table class="data-table">
        <thead>
          <tr><th>类型</th><th>记录</th><th>商品</th><th>规格</th><th>发生时间</th><th>修订</th><th>说明</th></tr>
        </thead>
        <tbody>
          <tr v-for="entry in batch.entries" :key="`e-${entry.entry_id}`" data-testid="batch-entry">
            <td>实际补算</td>
            <td>{{ entry.entry_id }}</td>
            <td>{{ entry.goods_id }}</td>
            <td>{{ entry.spec }}</td>
            <td>{{ entry.occurred_at }}</td>
            <td>r{{ entry.revision }}</td>
            <td>{{ entry.ratio }}</td>
          </tr>
          <tr v-for="entry in batch.prior_entries" :key="`p-${entry.entry_id}`" data-testid="batch-prior">
            <td>此前已处理</td>
            <td>{{ entry.entry_id }}</td>
            <td>{{ entry.goods_id }}</td>
            <td>{{ entry.spec }}</td>
            <td>{{ entry.occurred_at }}</td>
            <td>r{{ entry.revision }}</td>
            <td>{{ entry.previous_batch }}</td>
          </tr>
        </tbody>
      </table>

      <div class="alerts-block">
        <h5>变价告警规则读取</h5>
        <div class="backfill-form">
          <label class="backfill-item narrow">
            <span>生效规则</span>
            <select v-model.number="ruleId" data-testid="backfill-rule">
              <option v-for="rule in activeRules" :key="rule.id" :value="rule.id">
                #{{ rule.id }} {{ rule['规则名称'] }}（{{ rule['价差阈值'] }}）
              </option>
            </select>
          </label>
          <button class="btn" data-testid="backfill-consume" type="button" @click="consume">
            读取并写回回执
          </button>
        </div>
        <table v-if="receipts.length" class="data-table">
          <thead>
            <tr><th>回执</th><th>规则</th><th>记录</th><th>商品</th><th>修订</th><th>结论</th><th>依据</th><th>渠道</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in receipts" :key="item.receipt_no" data-testid="receipt-row">
              <td>{{ item.receipt_no }}</td>
              <td>{{ item.rule_name }}</td>
              <td>{{ item.entry_id }}</td>
              <td>{{ item.goods_id }}</td>
              <td>r{{ item.revision }}</td>
              <td>{{ item.outcome }}</td>
              <td>{{ item.reason }}</td>
              <td>{{ item.channel || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { listEntries } from '@/api/backend-service'
import {
  chooseEntries,
  consumeBatch,
  createSelection,
  listSelections,
  loadBatch,
  loadSelectionPage,
  submitSelection,
  type BackfillBatch,
  type BackfillPage,
  type BackfillItem,
  type Receipt,
  type SelectionSummary,
} from '@/domain/change_history'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const emit = defineEmits<{ changed: [] }>()

const filters = reactive<Record<string, string>>({
  商品规格: '',
  发现时间起: '',
  发现时间止: '',
})
const lastFilters = ref<Record<string, string> | null>(null)
const pageSize = ref(3)
const resume = ref(true)
const selection = ref<SelectionSummary | null>(null)
const page = ref<BackfillPage | null>(null)
const batch = ref<BackfillBatch | null>(null)
const receipts = ref<Receipt[]>([])
const activeRules = ref<EntryRow[]>([])
const ruleId = ref<number | null>(null)
const message = ref('')
const error = ref('')

function describe(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback
}

async function freeze() {
  error.value = ''
  message.value = ''
  batch.value = null
  receipts.value = []
  const payload = await createSelection({ ...filters }, pageSize.value, resume.value).catch((err) => {
    error.value = describe(err, '冻结补算范围失败')
    return null
  })
  if (!payload) return
  if (!payload.ok || !payload.page) {
    error.value = payload.message
    return
  }
  selection.value = payload.selection ?? null
  page.value = payload.page
  lastFilters.value = { ...payload.selection!.filters }
  message.value = payload.message
}

async function goPage(target: number) {
  if (!page.value) return
  error.value = ''
  try {
    page.value = await loadSelectionPage(page.value.selection_no, target, page.value.size)
  } catch (err) {
    error.value = describe(err, '翻页失败')
  }
}

async function toggle(item: BackfillItem) {
  if (!page.value) return
  const selectionNo = page.value.selection_no
  const selected = !page.value.chosen.includes(item.id)
  error.value = ''
  try {
    const result = await chooseEntries(selectionNo, [item.id], selected)
    if (result.rejected.length) {
      error.value = `${item.商品标识}：${result.rejected[0].reason}`
    } else {
      message.value = `${item.商品标识} 已${selected ? '选中' : '取消'}`
    }
    page.value = await loadSelectionPage(selectionNo, page.value.page, page.value.size)
  } catch (err) {
    error.value = describe(err, '勾选失败')
  }
}

async function submit() {
  if (!page.value) return
  error.value = ''
  message.value = ''
  try {
    const result = await submitSelection(page.value.selection_no)
    if (!result.ok) {
      error.value = result.message
      if (result.rejected.length) {
        error.value = `${result.message}：${result.rejected.map((item) => `${item.id} ${item.reason}`).join('；')}`
      }
      page.value = await loadSelectionPage(page.value.selection_no, page.value.page, page.value.size)
      return
    }
    message.value = result.message
    page.value = await loadSelectionPage(page.value.selection_no, page.value.page, page.value.size)
    if (result.batch) batch.value = await loadBatch(result.batch.batch_no)
    emit('changed')
  } catch (err) {
    error.value = describe(err, '提交补算失败')
  }
}

async function consume() {
  if (!batch.value || ruleId.value === null) return
  error.value = ''
  try {
    const result = await consumeBatch(ruleId.value, batch.value.batch_no)
    message.value = result.message
    receipts.value = result.receipts
    batch.value = await loadBatch(batch.value.batch_no)
    emit('changed')
  } catch (err) {
    error.value = describe(err, '告警规则消费失败')
  }
}

function restoreLast() {
  if (!lastFilters.value) return
  Object.assign(filters, lastFilters.value)
  resume.value = true
  void freeze()
}

onMounted(async () => {
  // 返回本页时先找回上次用的条件，运营不用重新填一遍。
  try {
    const selections = await listSelections(5)
    if (selections.resume) {
      lastFilters.value = selections.resume.filters
      Object.assign(filters, selections.resume.filters)
    }
  } catch {
    lastFilters.value = null
  }
  try {
    const rules = await listEntries('price_alert', { status: '已生效' })
    activeRules.value = rules.items
    if (rules.items.length) ruleId.value = Number(rules.items[0].id)
  } catch {
    activeRules.value = []
  }
})
</script>

<style scoped>
.backfill-panel {
  margin: 16px 0;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: #fff;
}
.backfill-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
.backfill-head h3 { margin: 0; font-size: 15px; }
.backfill-desc { color: var(--muted); font-size: 12px; margin: 4px 0 8px; }
.backfill-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; margin: 8px 0; }
.backfill-item span { display: block; font-size: 12px; color: var(--muted); }
.backfill-item input, .backfill-item select { padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 13px; }
.backfill-item.narrow input, .backfill-item.narrow select { width: 120px; }
.backfill-toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 10px 0; font-size: 12px; color: var(--muted); }
.chip { background: #eef2ff; color: #3730a3; border-radius: 999px; padding: 3px 10px; font-size: 12px; }
.backfill-table td, .backfill-table th { font-size: 12px; }
.backfill-note { color: var(--muted); }
.flag-ok { color: #067647; font-weight: 600; }
.flag-muted { color: var(--muted); }
.backfill-message { color: #067647; font-size: 12px; }
.chosen-line { font-size: 12px; color: #3730a3; margin: 6px 0; }
.late-block { margin-top: 10px; padding: 10px 12px; background: #fffbeb; border: 1px dashed #f59e0b; border-radius: 8px; }
.late-block h4 { margin: 0 0 6px; font-size: 13px; }
.late-block ul { margin: 0; padding-left: 18px; font-size: 12px; color: #92400e; }
.batch-block { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 12px; }
.batch-block h4 { margin: 0 0 4px; font-size: 14px; }
.alerts-block { margin-top: 12px; }
.alerts-block h5 { margin: 0 0 6px; font-size: 13px; }
</style>
