<template>
  <section class="page handover-page" data-testid="handover-page">
    <header class="page-head">
      <div>
        <h2>交接复测台 · 航行通告 / 浮标定位共用</h2>
        <p class="page-desc">
          B13 复测关联通告 H12：断网交接只在指定接班台实际签收，复网后按原号补报，
          凭 H12 有效撤回处置与实际签收记录办理正式送检。
        </p>
      </div>
      <div class="page-actions terminal-bar">
        <label class="terminal-field">
          <span>本机值班终端</span>
          <input v-model="terminalId" data-testid="terminal-input" placeholder="如 T-SUCC" @change="persistTerminal" />
        </label>
        <label class="offline-toggle">
          <input type="checkbox" :checked="offlineMode" data-testid="offline-toggle" @change="toggleOffline" />
          模拟断网（只写本机队列）
        </label>
        <span class="net-badge" :class="offlineMode ? 'off' : 'on'" data-testid="net-badge">
          {{ offlineMode ? '断网模式' : '中央在线' }}
        </span>
      </div>
    </header>

    <div v-if="errorMessage" class="error-text handover-error" role="alert" data-testid="handover-error">{{ errorMessage }}</div>
    <div v-if="message" class="handover-message" data-testid="handover-message">{{ message }}</div>

    <!-- 原号 / 关联 -->
    <form class="panel setup-panel" @submit.prevent="loadBoard">
      <h3>准备单（待复测记录板）原号</h3>
      <div class="setup-grid">
        <label><span>准备单原号</span>
          <input v-model="boardNo" data-testid="board-no-input" placeholder="B13" />
        </label>
        <label><span>关联通告编号</span>
          <input v-model="noticeNo" data-testid="notice-no-input" placeholder="H12" />
        </label>
        <label><span>指定接班台</span>
          <input v-model="designatedTerminal" data-testid="designated-input" placeholder="T-SUCC" />
        </label>
        <label><span>原班终端</span>
          <input v-model="originTerminal" data-testid="origin-input" placeholder="T-ORIGIN" />
        </label>
        <label><span>现场交班见证</span>
          <input v-model="witness" data-testid="witness-input" placeholder="现场交班员" />
        </label>
      </div>
      <div class="page-actions">
        <button class="btn primary" type="submit" data-testid="btn-load-board" :disabled="busy">按原号接板 / 载入</button>
        <button class="btn" type="button" data-testid="btn-create-board" :disabled="busy" @click="createBoard">登记准备单</button>
        <button class="btn ghost" type="button" data-testid="btn-query-h12" @click="queryH12">回查 H12 两个撤回请求</button>
      </div>
    </form>

    <!-- 板状态 -->
    <article class="panel" data-testid="board-panel">
      <h3>板状态</h3>
      <div v-if="board" class="board-status">
        <div class="status-line">
          <strong data-testid="board-status">{{ board.status }}</strong>
          <span>进度 {{ board.progress?.done ?? doneCount }}/{{ board.progress?.total ?? board.items.length }}</span>
          <span>浮标 {{ board.buoy_no }} · 关联通告 {{ board.notice_no }}</span>
        </div>
        <dl class="kv-grid">
          <dt>原班签出</dt>
          <dd data-testid="signout-state">
            <template v-if="board.signout?.receipt_no">
              已补报入账：{{ board.signout.terminal }} · {{ board.signout.receipt_no }}
            </template>
            <template v-else-if="localState.signout">本机已离线签出，待复网补报</template>
            <template v-else>尚无签出记录</template>
          </dd>
          <dt>指定接班台实际签收</dt>
          <dd data-testid="signin-state">
            <template v-if="board.signin?.receipt_no">
              <strong>已实际签收：{{ board.signin.terminal }} · {{ board.signin.receipt_no }}</strong>
            </template>
            <template v-else-if="localState.signin">本机已在 {{ terminalId }} 实际签收（离线留存）</template>
            <template v-else>尚未实际签收</template>
          </dd>
          <dt>交接见证</dt><dd>{{ board.witness || '—' }}</dd>
        </dl>
      </div>
      <p v-else class="muted" data-testid="board-missing">
        中央工作台还没有原号 {{ boardNo }} 的准备单；可先“登记准备单”，或在 API 场景中由终端接板。
      </p>
    </article>

    <!-- 交接动作 -->
    <article class="panel">
      <h3>交接办理（原按钮语义不变，回执统一）</h3>
      <div class="flow-actions">
        <button class="btn" type="button" data-testid="btn-signout" :disabled="busy" @click="doSignOut">
          原班签出（签出联）
        </button>
        <button class="btn primary" type="button" data-testid="btn-receive" :disabled="busy" @click="doReceive">
          指定接班台实际签收接板
        </button>
      </div>

      <table class="data-table item-table">
        <thead><tr><th>准备项</th><th>填写内容</th><th>状态</th><th>办理</th></tr></thead>
        <tbody>
          <tr v-for="item in board?.items ?? defaultItems" :key="item.key" :data-testid="`item-row-${item.key}`">
            <td>{{ item.name }}<br /><span class="muted">{{ item.label }}</span></td>
            <td>
              <input
                v-model="itemValues[item.key]"
                :data-testid="`item-input-${item.key}`"
                :placeholder="`填写${item.name}内容`"
              />
            </td>
            <td :data-testid="`item-state-${item.key}`">
              <span v-if="item.done" class="ok-text">已填写{{ item.receipt_no ? `（${item.receipt_no}）` : '' }}</span>
              <span v-else-if="localState.doneItems.includes(item.key)" class="warn-text">本机已填，待补报</span>
              <span v-else class="muted">未填写</span>
            </td>
            <td>
              <button class="link" type="button" :data-testid="`fill-btn-${item.key}`" :disabled="busy"
                      @click="doFill(item.key)">填写该项</button>
            </td>
          </tr>
        </tbody>
      </table>

      <div class="report-row">
        <input v-model="reportText" data-testid="report-input" placeholder="其他终端补报内容（只补报，不授予签收/送检权限）" />
        <button class="btn" type="button" data-testid="btn-report" :disabled="busy" @click="doReport">其他终端补报</button>
      </div>
      <p class="hint">
        同一交接仅指定接班台（{{ designatedTerminal || '—' }}）能实际签收一次；其他终端尝试签收会被拒，只能补报。
      </p>
    </article>

    <!-- 离线队列与复网补报 -->
    <article class="panel queue-panel">
      <h3>离线队列与复网补报 <span class="queue-count" data-testid="queue-count">{{ queueEvents.length }}</span></h3>
      <p v-if="!queueEvents.length" class="muted">
        断网期间的签出 / 签收 / 填写会先存入本机队列；复网后按原号、原事件号补报，重复重送幂等。
      </p>
      <ul v-else class="queue-list" data-testid="queue-list">
        <li v-for="ev in queueEvents" :key="ev.event_id" :data-testid="`queue-event-${ev.event_id}`">
          <code>{{ ev.type }}</code> · {{ ev.terminal }} · {{ ev.occurred_at }} · {{ ev.event_id }}
        </li>
      </ul>
      <div class="page-actions">
        <button class="btn primary" type="button" data-testid="btn-sync" :disabled="busy || !queueEvents.length" @click="doSync">
          复网：按原序补报（支持逆序重送）
        </button>
        <button class="btn ghost" type="button" data-testid="btn-refresh" @click="loadBoard">刷新中央板与回执</button>
      </div>
    </article>

    <!-- 正式送检 -->
    <article class="panel submit-panel">
      <h3>正式送检（凭实际签收 + H12 有效撤回）</h3>
      <div class="report-row">
        <input v-model="borrowNotice" data-testid="borrow-notice-input" placeholder="试借别条通告编号（如 H99，留空则用关联 H12）" />
        <button class="btn" type="button" data-testid="btn-submit-borrow" :disabled="busy" @click="doSubmit(true)">
          试借别条通告送检
        </button>
      </div>
      <div class="page-actions">
        <button class="btn primary" type="button" data-testid="btn-submit" :disabled="busy" @click="doSubmit(false)">
          按 {{ noticeNo || '关联通告' }} 有效撤回处置办理正式送检
        </button>
      </div>
      <p class="hint">规则：只能使用本准备单关联通告的有效撤回；另一条通告的撤回不能给 B13 放行。</p>
    </article>

    <!-- 回执回查 -->
    <article class="panel">
      <h3>回执回查</h3>
      <div class="receipt-cols">
        <div>
          <h4>H12 两个撤回请求（按各自结果）</h4>
          <table class="data-table receipt-table" data-testid="h12-receipts">
            <thead><tr><th>回执号</th><th>结果</th><th>有效处置</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="r in h12Receipts" :key="r.receipt_no" :data-testid="`h12-receipt-${r.receipt_no}`">
                <td>{{ r.receipt_no }}</td>
                <td :class="r.ok ? 'ok-text' : 'bad-text'">{{ r.ok ? '受理' : '不予受理' }}</td>
                <td>{{ r.effective === true ? '有效' : r.effective === false ? '无效/重复' : '—' }}</td>
                <td>{{ r.message }}</td>
              </tr>
              <tr v-if="!h12Receipts.length"><td colspan="4" class="empty-state">尚未查询</td></tr>
            </tbody>
          </table>
        </div>
        <div>
          <h4>原号 {{ boardNo }} 办理回执</h4>
          <table class="data-table receipt-table" data-testid="board-receipts">
            <thead><tr><th>回执号</th><th>类型</th><th>结果</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="r in boardReceipts" :key="r.receipt_no" :data-testid="`board-receipt-${r.receipt_no}`">
                <td>{{ r.receipt_no }}</td>
                <td>{{ r.kind }}</td>
                <td :class="r.ok ? 'ok-text' : 'bad-text'">{{ r.ok ? '成功' : '拒绝' }}</td>
                <td>{{ r.message }}</td>
              </tr>
              <tr v-if="!boardReceipts.length"><td colspan="4" class="empty-state">暂无回执</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import {
  createBoard as apiCreateBoard,
  fetchBoard,
  fetchReceipts,
  fetchWithdrawals,
  fillItem as apiFillItem,
  receiveBoard as apiReceive,
  reportSupplement as apiReport,
  signOut as apiSignOut,
  submitInspection as apiSubmit,
  syncEvents as apiSync,
  type BoardItem,
  type HandoverBoard,
  type Receipt,
  type WorkflowResult,
} from '@/api/handover'

type QueuedEvent = {
  event_id: string
  type: string
  terminal: string
  seq: number
  occurred_at: string
  payload: Record<string, unknown>
}

const TERMINAL_KEY = 's11.handover.terminal'
const OFFLINE_KEY = 's11.handover.offline'
const QUEUE_KEY = 's11.handover.queue.v1'

const route = useRoute()
const queryBoard = typeof route.query.board === 'string' ? route.query.board : 'B13'
const queryNotice = typeof route.query.notice === 'string' ? route.query.notice : 'H12'

const terminalId = ref(localStorage.getItem(TERMINAL_KEY) || 'T-SUCC')
const offlineMode = ref(localStorage.getItem(OFFLINE_KEY) === '1')
const boardNo = ref(queryBoard)
const noticeNo = ref(queryNotice)
const designatedTerminal = ref('T-SUCC')
const originTerminal = ref('T-ORIGIN')
const witness = ref('现场交班员')

const board = ref<HandoverBoard | null>(null)
const h12Receipts = ref<Receipt[]>([])
const boardReceipts = ref<Receipt[]>([])
const itemValues = ref<Record<string, string>>({ '1': '', '2': '', '3': '' })
const reportText = ref('')
const borrowNotice = ref('')
const busy = ref(false)
const message = ref('')
const errorMessage = ref('')
const queue = ref<Record<string, QueuedEvent[]>>(loadQueue())

const defaultItems: BoardItem[] = [
  { key: '1', name: '第一项准备', label: '核对浮标编号与关联通告、签出联', done: false },
  { key: '2', name: '第二项准备', label: '按原号继续填写复测数据', done: false },
  { key: '3', name: '第三项准备', label: '整理送检材料', done: false },
]

const queueEvents = computed<QueuedEvent[]>(() => queue.value[boardNo.value] ?? [])
const doneCount = computed(() => board.value?.items.filter((i) => i.done).length ?? 0)

const localState = computed(() => reduceQueue(queueEvents.value))

function loadQueue(): Record<string, QueuedEvent[]> {
  try {
    const raw = localStorage.getItem(QUEUE_KEY)
    return raw ? (JSON.parse(raw) as Record<string, QueuedEvent[]>) : {}
  } catch {
    return {}
  }
}

function persistQueue() {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(queue.value))
}

function persistTerminal() {
  localStorage.setItem(TERMINAL_KEY, terminalId.value)
}

function toggleOffline(event: Event) {
  offlineMode.value = (event.target as HTMLInputElement).checked
  localStorage.setItem(OFFLINE_KEY, offlineMode.value ? '1' : '0')
  flash(offlineMode.value ? '已切换为断网模式：动作写入本机队列' : '已恢复中央连接')
}

function flash(text: string, isError = false) {
  message.value = isError ? '' : text
  errorMessage.value = isError ? text : ''
}

function nowIso() {
  return new Date().toISOString().replace(/\.\d+Z$/, '')
}

function eventId(type: string) {
  return `${boardNo.value}-${type}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

function reduceQueue(events: QueuedEvent[]) {
  const doneItems: string[] = []
  let signout = false
  let signin = false
  for (const ev of [...events].sort((a, b) => a.seq - b.seq)) {
    if (ev.type === 'signout') signout = true
    if (ev.type === 'receive') signin = true
    if (ev.type === 'fill') {
      const key = String(ev.payload.item ?? ev.payload.item_key ?? '')
      if (key && !doneItems.includes(key)) doneItems.push(key)
    }
  }
  return { signout, signin, doneItems }
}

function enqueue(type: string, payload: Record<string, unknown>, seq: number): QueuedEvent {
  const event: QueuedEvent = {
    event_id: eventId(type),
    type,
    terminal: terminalId.value,
    seq,
    occurred_at: nowIso(),
    payload: { ...payload, terminal: terminalId.value, request_id: payload.request_id ?? '' },
  }
  const list = queue.value[boardNo.value] ?? []
  list.push(event)
  queue.value = { ...queue.value, [boardNo.value]: list }
  persistQueue()
  return event
}

function isNetworkError(error: unknown): boolean {
  const text = error instanceof Error ? error.message : String(error)
  return /请求未送达|Failed to fetch|NetworkError|网络|fetch|load failed/i.test(text)
}

async function handleResult(result: WorkflowResult, successText: string): Promise<boolean> {
  if (result.ok) {
    flash(result.message || successText)
    await Promise.all([loadBoard(), queryBoardReceipts()])
    return true
  }
  flash(result.message || '办理被拒', true)
  return false
}

async function loadBoard() {
  try {
    const result = await fetchBoard(boardNo.value)
    board.value = result.board
  } catch (error) {
    board.value = null
    if (!isNetworkError(error)) {
      flash(error instanceof Error ? error.message : '准备单读取失败', true)
    }
  }
  await queryBoardReceipts()
}

async function queryH12() {
  try {
    const result = await fetchWithdrawals(noticeNo.value || 'H12')
    h12Receipts.value = result.items
    flash(`H12 共回查到 ${result.total} 个撤回请求，按各自回执结果展示`)
  } catch (error) {
    flash(error instanceof Error ? error.message : 'H12 撤回回查失败', true)
  }
}

async function queryBoardReceipts() {
  try {
    const result = await fetchReceipts({ ref: boardNo.value, size: '200' })
    boardReceipts.value = result.items
  } catch {
    boardReceipts.value = []
  }
}

async function createBoard() {
  busy.value = true
  flash('')
  errorMessage.value = ''
  try {
    const result = await apiCreateBoard({
      board_no: boardNo.value,
      buoy_no: boardNo.value,
      notice_no: noticeNo.value,
      designated_terminal: designatedTerminal.value,
      origin_terminal: originTerminal.value,
      witness: witness.value,
    })
    await handleResult(result, '准备单已登记')
  } catch (error) {
    flash(error instanceof Error ? error.message : '准备单登记失败', true)
  } finally {
    busy.value = false
  }
}

async function doSignOut() {
  busy.value = true
  try {
    const payload = {
      operator: terminalId.value,
      witness: witness.value,
      slip_no: `QCL-${boardNo.value}-01`,
    }
    if (offlineMode.value) {
      const ev = enqueue('signout', payload, 10)
      flash(`已在本机离线签出（事件 ${ev.event_id}），复网后补报中央`)
      return
    }
    try {
      const result = await apiSignOut(boardNo.value, { ...payload, terminal: terminalId.value })
      await handleResult(result, '签出完成')
    } catch (error) {
      if (isNetworkError(error)) {
        const ev = enqueue('signout', payload, 10)
        flash(`中央不可达，签出已转本机队列（${ev.event_id}）`)
      } else {
        throw error
      }
    }
  } catch (error) {
    flash(error instanceof Error ? error.message : '签出失败', true)
  } finally {
    busy.value = false
  }
}

async function doReceive() {
  busy.value = true
  try {
    const payload = { operator: '接班人', designated_terminal: designatedTerminal.value }
    if (offlineMode.value) {
      const ev = enqueue('receive', payload, 20)
      flash(`指定接班台 ${terminalId.value} 已本机实际签收（事件 ${ev.event_id}），复网后以此接续`)
      return
    }
    try {
      const result = await apiReceive(boardNo.value, { ...payload, terminal: terminalId.value })
      await handleResult(result, '实际签收完成')
    } catch (error) {
      if (isNetworkError(error)) {
        const ev = enqueue('receive', payload, 20)
        flash(`中央不可达，实际签收已留存本机（${ev.event_id}）；复网补报后才能送检`)
      } else {
        throw error
      }
    }
  } catch (error) {
    flash(error instanceof Error ? error.message : '签收失败', true)
  } finally {
    busy.value = false
  }
}

async function doFill(key: string) {
  const value = (itemValues.value[key] ?? '').trim()
  if (!value) {
    flash(`请先填写第 ${key} 项准备内容`, true)
    return
  }
  busy.value = true
  try {
    const payload = { item: key, value }
    if (offlineMode.value) {
      const ev = enqueue('fill', payload, 30)
      itemValues.value[key] = ''
      flash(`第 ${key} 项已离线填写并入本机队列（${ev.event_id}）`)
      return
    }
    try {
      const result = await apiFillItem(boardNo.value, key, { ...payload, terminal: terminalId.value })
      if (await handleResult(result, `第 ${key} 项已填写`)) itemValues.value[key] = ''
    } catch (error) {
      if (isNetworkError(error)) {
        const ev = enqueue('fill', payload, 30)
        itemValues.value[key] = ''
        flash(`中央不可达，第 ${key} 项填写已转本机队列（${ev.event_id}）`)
      } else {
        throw error
      }
    }
  } catch (error) {
    flash(error instanceof Error ? error.message : '填写失败', true)
  } finally {
    busy.value = false
  }
}

async function doReport() {
  const text = reportText.value.trim()
  if (!text) {
    flash('请填写补报内容', true)
    return
  }
  busy.value = true
  const payload = { message: text }
  try {
    if (offlineMode.value) {
      enqueue('report', payload, 40)
      reportText.value = ''
      flash('补报已入本机队列（补报不授予签收/送检权限）')
      return
    }
    const result = await apiReport(boardNo.value, { ...payload, terminal: terminalId.value })
    if (await handleResult(result, '补报完成')) reportText.value = ''
  } catch (error) {
    if (isNetworkError(error)) {
      enqueue('report', payload, 40)
      reportText.value = ''
      flash('中央不可达，补报已转本机队列')
    } else {
      flash(error instanceof Error ? error.message : '补报失败', true)
    }
  } finally {
    busy.value = false
  }
}

async function doSync() {
  const events = queueEvents.value
  if (!events.length) {
    flash('本机没有待补报事件')
    return
  }
  busy.value = true
  try {
    const result = await apiSync(
      boardNo.value,
      events.map((ev) => ({
        event_id: ev.event_id,
        type: ev.type,
        terminal: ev.terminal,
        seq: ev.seq,
        occurred_at: ev.occurred_at,
        payload: ev.payload,
      })),
    )
    if (result.ok) {
      queue.value = { ...queue.value, [boardNo.value]: [] }
      persistQueue()
      flash(result.message || `已补报 ${events.length} 条事件`)
      await Promise.all([loadBoard(), queryH12()])
    } else {
      flash(result.message || '补报存在被拒事件', true)
      await loadBoard()
    }
  } catch (error) {
    flash(error instanceof Error ? error.message : '复网补报失败', true)
  } finally {
    busy.value = false
  }
}

async function doSubmit(borrow: boolean) {
  busy.value = true
  try {
    const payload: Record<string, unknown> = { terminal: terminalId.value }
    if (borrow) {
      const other = borrowNotice.value.trim()
      if (!other) {
        flash('请填写要试借的别条通告编号', true)
        busy.value = false
        return
      }
      payload.notice_no = other
    }
    const result = await apiSubmit(boardNo.value, payload)
    await handleResult(result, '正式送检完成')
  } catch (error) {
    flash(error instanceof Error ? error.message : '正式送检失败', true)
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void loadBoard()
  void queryH12()
})
</script>

<style scoped>
.handover-error { margin: 8px 0; }
.handover-message {
  background: #eef6ff; border: 1px solid #b6d4fe; color: #0b5cad;
  border-radius: 8px; padding: 8px 12px; font-size: 13px; margin: 8px 0;
}
.panel {
  background: #fff; border: 1px solid var(--border); border-radius: 10px;
  padding: 14px 16px; margin-bottom: 14px;
}
.panel h3 { margin: 0 0 10px; font-size: 15px; }
.panel h4 { margin: 0 0 8px; font-size: 13px; color: var(--muted); }
.terminal-bar { gap: 12px; align-items: flex-end; flex-wrap: wrap; }
.terminal-field { display: flex; flex-direction: column; font-size: 12px; color: var(--muted); gap: 4px; }
.terminal-field input { width: 150px; }
.offline-toggle { display: flex; align-items: center; gap: 6px; font-size: 13px; color: #374151; }
.net-badge { font-size: 12px; border-radius: 999px; padding: 3px 10px; }
.net-badge.on { background: #e7f6ec; color: #15803d; border: 1px solid #a7e0b8; }
.net-badge.off { background: #fff1f0; color: #b42318; border: 1px solid #f3b4ad; }
.setup-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; }
.setup-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.setup-grid input, .report-row input, .item-table input {
  border: 1px solid var(--border); border-radius: 6px; padding: 7px 9px; font-size: 13px; width: 100%;
}
.status-line { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; font-size: 13px; }
.kv-grid { display: grid; grid-template-columns: 180px 1fr; gap: 6px 12px; margin: 0; font-size: 13px; }
.kv-grid dt { color: var(--muted); }
.kv-grid dd { margin: 0; }
.flow-actions { display: flex; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.item-table { margin-bottom: 12px; }
.item-table td:first-child { width: 260px; }
.report-row { display: flex; gap: 10px; align-items: center; margin: 8px 0; }
.report-row input { flex: 1; }
.hint { font-size: 12px; color: var(--muted); margin: 6px 0 0; }
.muted { color: var(--muted); font-size: 12px; }
.ok-text { color: #15803d; }
.bad-text { color: #b42318; }
.warn-text { color: #b45309; }
.queue-count { background: #1f6feb; color: #fff; border-radius: 999px; font-size: 12px; padding: 1px 9px; }
.queue-list { margin: 0 0 10px; padding-left: 18px; font-size: 12px; max-height: 160px; overflow: auto; }
.queue-list code { background: #f1f5f9; padding: 1px 6px; border-radius: 4px; }
.receipt-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.receipt-table { font-size: 12px; }
.receipt-table td { vertical-align: top; }
@media (max-width: 1100px) { .receipt-cols { grid-template-columns: 1fr; } }
</style>
