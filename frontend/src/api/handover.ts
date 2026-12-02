/**
 * 共用工作台（航行通告 notice + 浮标定位 position）交接复测工作流接口。
 *
 * 所有命令沿用工作台统一回执写法：HTTP 200 且业务结果放在 JSON 的 ok/message 中，
 * 并附带 receipt / board；网络不可达时由调用方转入本地离线队列。
 */
import { request } from './client'

export type Receipt = {
  receipt_no: string
  kind: string
  module?: string
  ref_no?: string
  action?: string
  request_id?: string
  terminal?: string
  ok: boolean
  message: string
  effective?: boolean | null
  result_status?: string
  created_at?: string
  sync_state?: string
  scope?: string
  [key: string]: unknown
}

export type BoardItem = {
  key: string
  name: string
  label?: string
  required?: boolean
  done: boolean
  value?: string
  filled_by?: string | null
  filled_at?: string | null
  receipt_no?: string | null
}

export type HandoverBoard = {
  board_no: string
  title?: string
  buoy_no: string
  notice_no: string
  designated_terminal: string
  origin_terminal?: string
  witness?: string
  status: string
  items: BoardItem[]
  signout?: (Record<string, unknown> & { receipt_no?: string; terminal?: string }) | null
  signin?: (Record<string, unknown> & { receipt_no?: string; terminal?: string }) | null
  reports?: unknown[]
  submission?: Record<string, unknown> | null
  progress?: { done: number; total: number }
  actual_sign_received?: boolean
  signout_synced?: boolean
}

export type WorkflowResult = {
  ok: boolean
  message: string
  board?: HandoverBoard
  entry?: Record<string, unknown>
  receipt?: Receipt
  receipt_no?: string
  results?: Array<{ event_id?: string; type?: string; ok: boolean; message?: string; receipt_no?: string; duplicated?: boolean }>
  receipts?: Receipt[]
  duplicated?: boolean
  [key: string]: unknown
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

export function createBoard(payload: Record<string, unknown>): Promise<WorkflowResult> {
  return postJson('/api/handover/boards', payload)
}

export function fetchBoard(boardNo: string): Promise<{ ok: boolean; board: HandoverBoard }> {
  return getJson(`/api/handover/boards/${encodeURIComponent(boardNo)}`)
}

export function fetchReceipts(params: Record<string, string>): Promise<{
  ok: boolean
  items: Receipt[]
  total: number
}> {
  const query = new URLSearchParams(params).toString()
  return getJson(`/api/receipts?${query}`)
}

export function fetchWithdrawals(ref: string): Promise<{ ok: boolean; items: Receipt[]; total: number }> {
  return getJson(`/api/withdrawals?ref=${encodeURIComponent(ref)}`)
}

export function signOut(boardNo: string, payload: Record<string, unknown>): Promise<WorkflowResult> {
  return postJson(`/api/handover/boards/${encodeURIComponent(boardNo)}/sign-out`, payload)
}

export function receiveBoard(boardNo: string, payload: Record<string, unknown>): Promise<WorkflowResult> {
  return postJson(`/api/handover/boards/${encodeURIComponent(boardNo)}/receive`, payload)
}

export function fillItem(
  boardNo: string,
  item: string | number,
  payload: Record<string, unknown>,
): Promise<WorkflowResult> {
  return postJson(
    `/api/handover/boards/${encodeURIComponent(boardNo)}/items/${encodeURIComponent(String(item))}/fill`,
    payload,
  )
}

export function reportSupplement(boardNo: string, payload: Record<string, unknown>): Promise<WorkflowResult> {
  return postJson(`/api/handover/boards/${encodeURIComponent(boardNo)}/report`, payload)
}

export function syncEvents(
  boardNo: string,
  events: Array<Record<string, unknown>>,
): Promise<WorkflowResult> {
  return postJson(`/api/handover/boards/${encodeURIComponent(boardNo)}/sync`, { board_no: boardNo, events })
}

export function submitInspection(
  boardNo: string,
  payload: Record<string, unknown>,
): Promise<WorkflowResult> {
  return postJson(`/api/handover/boards/${encodeURIComponent(boardNo)}/submit`, payload)
}

export function terminalBoard(terminal: string, boardNo: string): Promise<Record<string, unknown>> {
  return getJson(
    `/api/terminal/${encodeURIComponent(terminal)}/board/${encodeURIComponent(boardNo)}`,
  )
}
