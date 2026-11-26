/** 变价历史流水的补算数据层：筛选凭据、快照翻页、跨页勾选与批次提交。 */
import { request } from '@/api/client'

export type BackfillFilters = {
  商品规格?: string
  发现时间起?: string
  发现时间止?: string
}

export type BackfillItem = {
  id: number
  商品标识: string
  商品规格: string
  发生时间: string
  发现时间: string
  修订: number
  旧价格: number | string
  新价格: number | string
  变化幅度: string
  status: string
  selected: boolean
  可补算: boolean
  归属: string
  说明: string
}

export type SelectionSummary = {
  selection_no: string
  filters: Record<string, string>
  signature: string
  created_at: string
  page_size: number
  snapshot_size: number
  chosen: number[]
  consumed_count: number
  batch_no: string
  round: number
  submitted: boolean
  resume_hint: string
}

export type BackfillPage = {
  ok: boolean
  selection_no: string
  filters: Record<string, string>
  signature: string
  total: number
  page: number
  size: number
  pages: number
  items: BackfillItem[]
  chosen: number[]
  selectable_now: number[]
  late: BackfillItem[]
  late_count: number
  submitted: boolean
  batch_no: string
  resume_filters: Record<string, string>
}

export type BatchEntry = {
  entry_id: number
  revision: number
  goods_id: string
  spec: string
  occurred_at: string
  found_at: string
  old_price: number | string
  new_price: number | string
  ratio: string
  status_at_submit: string
}

export type PriorEntry = {
  entry_id: number
  revision: number
  goods_id: string
  spec: string
  occurred_at: string
  previous_batch: string
  outcome: string
  status: string
}

export type BackfillBatch = {
  batch_no: string
  selection_no: string
  filters: Record<string, string>
  signature: string
  created_at: string
  status: string
  entries: BatchEntry[]
  prior_entries: PriorEntry[]
  receipts: Receipt[]
  consumed_count: number
  prior_count: number
  receipt_count: number
}

export type Receipt = {
  receipt_no: string
  rule_id: number
  rule_name: string
  batch_no: string
  selection_no: string
  entry_id: number
  revision: number
  goods_id: string
  spec: string
  occurred_at: string
  ratio: string
  outcome: string
  fired: boolean
  reason: string
  channel: string
  filters: Record<string, string>
  signature: string
  at: string
}

export type Rejected = { id: number; reason: string }

export type ChooseResult = {
  ok: boolean
  message: string
  chosen: number[]
  accepted: number[]
  rejected: Rejected[]
}

export type CreateSelectionResult = {
  ok: boolean
  message: string
  selection?: SelectionSummary
  page?: BackfillPage
}

export type SubmitResult = {
  ok: boolean
  repeated?: boolean
  message: string
  batch?: BackfillBatch
  consumed: BatchEntry[]
  rejected: Rejected[]
  selection?: SelectionSummary
}

async function read<T>(response: Response, fallback: string): Promise<T> {
  if (!response.ok) throw new Error(`${fallback}：接口返回 ${response.status}`)
  return (await response.json()) as T
}

export async function createSelection(
  filters: BackfillFilters,
  size = 3,
  resume = false,
): Promise<CreateSelectionResult> {
  return read(
    await request('/api/change_history/backfill/selections', {
      method: 'POST',
      body: JSON.stringify({ filters, size, resume }),
    }),
    '冻结补算范围失败',
  )
}

export async function listSelections(limit = 10): Promise<{
  items: SelectionSummary[]
  resume: SelectionSummary | null
}> {
  return read(
    await request(`/api/change_history/backfill/selections?limit=${limit}`),
    '读取筛选凭据失败',
  )
}

export async function loadSelectionPage(
  selectionNo: string,
  page: number,
  size: number,
): Promise<BackfillPage> {
  return read(
    await request(
      `/api/change_history/backfill/selections/${selectionNo}/page?page=${page}&size=${size}`,
    ),
    '读取补算快照失败',
  )
}

export async function chooseEntries(
  selectionNo: string,
  ids: number[],
  selected = true,
): Promise<ChooseResult> {
  return read(
    await request(`/api/change_history/backfill/selections/${selectionNo}/choose`, {
      method: 'POST',
      body: JSON.stringify({ ids, selected }),
    }),
    '勾选补算记录失败',
  )
}

export async function submitSelection(selectionNo: string): Promise<SubmitResult> {
  return read(
    await request(`/api/change_history/backfill/selections/${selectionNo}/submit`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),
    '提交补算失败',
  )
}

export async function deliverChange(entryId: number): Promise<{ ok: boolean; message: string }> {
  return read(
    await request('/api/change_history/backfill/deliver', {
      method: 'POST',
      body: JSON.stringify({ entry_id: entryId }),
    }),
    '送达变价失败',
  )
}

export async function reviseChange(
  entryId: number,
  oldPrice: number,
  newPrice: number,
  occurredAt?: string,
): Promise<{ ok: boolean; message: string }> {
  return read(
    await request(`/api/change_history/backfill/entries/${entryId}/revise`, {
      method: 'POST',
      body: JSON.stringify({ old_price: oldPrice, new_price: newPrice, occurred_at: occurredAt }),
    }),
    '修订变价失败',
  )
}

export async function loadBatch(batchNo: string): Promise<BackfillBatch> {
  return read(
    await request(`/api/change_history/backfill/batches/${batchNo}`),
    '读取补算批次失败',
  )
}

export async function loadTimeline(limit = 30): Promise<{ items: TimelineItem[] }> {
  return read(
    await request(`/api/change_history/backfill/timeline?limit=${limit}`),
    '读取补算流水失败',
  )
}

export type TimelineItem = {
  id: number
  kind: string
  entry_id: number
  batch_no: string
  actor: string
  detail: string
  at: string
}

// ---- 告警规则的补算消费 ----

export async function consumeBatch(
  ruleId: number,
  batchNo: string,
): Promise<{
  ok: boolean
  repeated?: boolean
  message: string
  receipts: Receipt[]
  batch?: { alert: AlertSummary | null; alerts: AlertSummary[] }
}> {
  return read(
    await request(`/api/price_alert/${ruleId}/backfill/batches/${batchNo}/consume`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),
    '告警规则读取补算批次失败',
  )
}

export async function loadAlertReceipts(
  ruleId: number,
  batchNo: string,
): Promise<{ ok: boolean; message: string; alert: AlertSummary | null; receipts: Receipt[] }> {
  return read(
    await request(`/api/price_alert/${ruleId}/backfill/batches/${batchNo}/receipts`),
    '读取告警回执失败',
  )
}

export type AlertSummary = {
  rule_id: number
  rule_name: string
  threshold: string
  consecutive: number
  triggered: number
  consumed: number
  prior: number
  at: string
}
