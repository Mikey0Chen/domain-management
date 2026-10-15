<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  mutate,
  request,
  type Reminder,
  type ReminderPage,
  type User,
} from "./api";
const props = defineProps<{ user: User }>();
const emit = defineEmits<{ "open-asset": [string] }>();
const data = ref<ReminderPage | null>(null);
const status = ref("active");
const query = ref("");
const page = ref(1);
const busy = ref(false);
const error = ref("");
const selected = ref<Reminder | null>(null);
const detailError = ref("");
const message = ref("");
const note = ref("");
const acting = ref(false);
const dialog = ref<HTMLDialogElement | null>(null);
let controller: AbortController | null = null;
let detailController: AbortController | null = null;
const statusLabels: Record<string, string> = {
  active: "待处理与已知悉",
  open: "待处理",
  acknowledged: "已知悉",
  closed: "已关闭",
  all: "全部事项",
};
const kindLabels: Record<string, string> = {
  level: "到期提醒",
  reopened: "重新提醒",
  escalated: "升级给域名管理员",
  digest: "每日汇总",
  acknowledged: "确认知悉",
  closed: "关闭",
};
const renewalLabels: Record<string, string> = {
  pending: "待审批",
  approved: "待执行",
  verifying: "待核验",
  observing: "待到期观察",
};
const pages = computed(() =>
  Math.max(1, Math.ceil((data.value?.count ?? 0) / 20)),
);
const canAcknowledge = computed(
  () =>
    ["domain_admin", "owner"].includes(props.user.role) &&
    selected.value !== null &&
    selected.value.status !== "closed",
);
const metrics = computed(() => {
  const overview = data.value?.overview;
  return [
    { label: "待处理", value: overview?.open, tone: "warning" },
    { label: "已升级", value: overview?.escalated, tone: "danger" },
    {
      label: `${data.value?.digest_within_days ?? 7} 天内到期`,
      value: overview?.within_digest,
      tone: "warning",
    },
    { label: "已过期", value: overview?.expired, tone: "danger" },
    { label: "申请处理中", value: overview?.in_renewal, tone: "" },
    { label: "已知悉", value: overview?.acknowledged, tone: "" },
  ];
});
function time(value: string | null) {
  return value
    ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "—";
}
function days(value: number | null) {
  if (value === null) return "到期时间未知";
  return value < 0
    ? `已过期 ${-value} 天`
    : value === 0
      ? "今天到期"
      : `${value} 天后到期`;
}
function levelText(value: number) {
  return value === 0 ? "已到期" : `${value} 天级别`;
}
function renewalText(value: string | null, empty: string) {
  return value ? (renewalLabels[value] ?? value) : empty;
}
async function load() {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  busy.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      status: status.value,
      q: query.value.trim(),
      page: String(page.value),
    });
    const result = await request<ReminderPage>(
      `/api/v1/reminders?${params}`,
      current.signal,
    );
    if (!current.signal.aborted) data.value = result;
  } catch (cause) {
    if (!current.signal.aborted)
      error.value = cause instanceof Error ? cause.message : "读取待办失败";
  } finally {
    if (!current.signal.aborted) busy.value = false;
  }
}
function search() {
  page.value = 1;
  void load();
}
function changePage(offset: number) {
  page.value += offset;
  void load();
}
async function detail(item: Reminder) {
  detailController?.abort();
  const current = new AbortController();
  detailController = current;
  selected.value = null;
  detailError.value = "";
  note.value = "";
  message.value = "";
  dialog.value?.showModal();
  try {
    const result = await request<{ result: Reminder }>(
      `/api/v1/reminders/${item.id}`,
      current.signal,
    );
    if (!current.signal.aborted) selected.value = result.result;
  } catch (cause) {
    if (!current.signal.aborted)
      detailError.value =
        cause instanceof Error ? cause.message : "读取详情失败";
  }
}
async function acknowledge() {
  if (!selected.value) return;
  acting.value = true;
  detailError.value = "";
  message.value = "";
  try {
    const result = await mutate<{ result: Reminder }>(
      `/api/v1/reminders/${selected.value.id}`,
      {
        action: "acknowledge",
        version: selected.value.version,
        note: note.value,
      },
    );
    selected.value = result.result;
    note.value = "";
    message.value = "已确认知悉。续费或放弃仍需在云端台账发起申请。";
    void load();
  } catch (cause) {
    detailError.value = cause instanceof Error ? cause.message : "操作失败";
  } finally {
    acting.value = false;
  }
}
function openAsset() {
  if (!selected.value) return;
  const domain = selected.value.domain;
  dialog.value?.close();
  emit("open-asset", domain);
}
onMounted(load);
onBeforeUnmount(() => {
  controller?.abort();
  detailController?.abort();
});
</script>
<template>
  <section aria-labelledby="todo-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">MY TO-DO</p>
        <h1 id="todo-title">我的待办</h1>
        <p class="subtitle">授权范围内临近到期、已升级和待确认的域名事项。</p>
      </div>
      <button class="primary" :disabled="busy" @click="load">刷新待办</button>
    </div>
    <div class="demo-notice">
      <p>
        待办由每日到期扫描生成。确认知悉只表示已知晓；续费或放弃仍需在云端台账发起申请并经审批。
      </p>
    </div>
    <div v-if="data" class="metrics">
      <div
        v-for="metric in metrics"
        :key="metric.label"
        class="metric"
        :class="metric.tone"
      >
        <span class="metric-label">{{ metric.label }}</span
        ><strong>{{ metric.value ?? "—" }}<small>个</small></strong>
      </div>
    </div>
    <div class="inventory">
      <form class="toolbar business-filters" @submit.prevent="search">
        <label
          >事项状态<select v-model="status" @change="search">
            <option
              v-for="(label, key) in statusLabels"
              :key="key"
              :value="key"
            >
              {{ label }}
            </option>
          </select></label
        ><label
          >搜索域名<input
            v-model="query"
            maxlength="100"
            type="search" /></label
        ><button class="secondary">搜索待办</button>
      </form>
      <p v-if="error" class="state" role="alert">
        {{ error }} <button class="secondary" @click="load">重新加载</button>
      </p>
      <p v-else-if="busy && !data" class="state" role="status">正在读取待办…</p>
      <div v-else-if="!data?.results.length" class="state">
        <strong>暂无匹配的待办</strong>
        <p>到期扫描每天执行；接入云资产并进入提醒窗口后，事项会显示在这里。</p>
      </div>
      <div
        v-else
        class="table-region"
        tabindex="0"
        aria-label="待办事项表格，可横向滚动"
      >
        <table>
          <caption class="visually-hidden">
            授权范围到期待办
          </caption>
          <thead>
            <tr>
              <th>域名／项目</th>
              <th>负责人</th>
              <th>到期</th>
              <th>级别与状态</th>
              <th>续费申请</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in data.results" :key="item.id">
              <td>
                {{ item.domain }}
                <p class="purpose">{{ item.project }}</p>
              </td>
              <td>
                <span :class="item.owner ? 'owner' : 'unassigned'">{{
                  item.owner || "待分配"
                }}</span>
                <p
                  v-if="item.owner && !item.responsible_valid"
                  class="warning-text"
                >
                  负责人已失效
                </p>
              </td>
              <td>
                {{ item.expires_on || "未知" }}
                <p
                  class="purpose"
                  :class="{
                    'warning-text':
                      item.days_remaining !== null && item.days_remaining <= 7,
                  }"
                >
                  {{ days(item.days_remaining) }}
                </p>
              </td>
              <td>
                <strong>{{ item.status_label }}</strong>
                <p class="purpose">{{ levelText(item.level_days) }}</p>
                <p v-if="item.escalated_at" class="warning-text">
                  已升级给域名管理员
                </p>
                <p v-if="item.stale || item.missing" class="warning-text">
                  云侧信息待核实
                </p>
              </td>
              <td>{{ renewalText(item.renewal_status, "无") }}</td>
              <td>
                <button
                  class="detail-link"
                  :aria-label="`处理 ${item.domain} 待办`"
                  @click="detail(item)"
                >
                  详情／处理
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="table-footer">
        <span
          >{{ data?.count ?? 0 }} 条事项 ·
          通知发送成功不代表已处理，以系统内确认为准</span
        >
        <div v-if="pages > 1" class="pagination">
          <button :disabled="page <= 1 || busy" @click="changePage(-1)">
            上一页</button
          ><span>{{ page }} / {{ pages }}</span
          ><button :disabled="page >= pages || busy" @click="changePage(1)">
            下一页
          </button>
        </div>
      </div>
    </div>
  </section>
  <dialog
    ref="dialog"
    aria-labelledby="todo-detail-title"
    @close="detailController?.abort()"
    @cancel="acting && $event.preventDefault()"
  >
    <div class="dialog-heading">
      <h2 id="todo-detail-title">待办详情</h2>
      <button
        class="close-button"
        aria-label="关闭待办详情"
        :disabled="acting"
        @click="dialog?.close()"
      >
        ×
      </button>
    </div>
    <p v-if="detailError" class="form-error" role="alert">{{ detailError }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="!selected && !detailError" role="status">正在读取详情…</p>
    <template v-if="selected">
      <h3 class="detail-domain">{{ selected.domain }}</h3>
      <p>
        {{ selected.project }} · <strong>{{ selected.status_label }}</strong> ·
        {{ levelText(selected.level_days) }}
      </p>
      <dl>
        <div>
          <dt>负责人</dt>
          <dd>{{ selected.owner || "待分配" }}</dd>
        </div>
        <div>
          <dt>到期时间</dt>
          <dd>
            {{ selected.expires_on || "未知" }} ·
            {{ days(selected.days_remaining) }}
          </dd>
        </div>
        <div>
          <dt>提醒周期</dt>
          <dd>{{ selected.cycle_expires_on }}</dd>
        </div>
        <div>
          <dt>待处理起始</dt>
          <dd>{{ time(selected.opened_at) }}</dd>
        </div>
        <div v-if="selected.escalated_at">
          <dt>升级时间</dt>
          <dd>{{ time(selected.escalated_at) }}</dd>
        </div>
        <div v-if="selected.acknowledged_at">
          <dt>确认知悉</dt>
          <dd>
            {{ selected.acknowledged_by }} ·
            {{ time(selected.acknowledged_at) }}
          </dd>
        </div>
        <div>
          <dt>续费申请</dt>
          <dd>{{ renewalText(selected.renewal_status, "尚未发起") }}</dd>
        </div>
      </dl>
      <p
        v-if="selected.owner && !selected.responsible_valid"
        class="warning-text"
      >
        负责人已停用或不再具备项目权限，提醒已转发域名管理员，请安排交接。
      </p>
      <p v-else-if="!selected.owner" class="warning-text">
        尚未分配负责人，提醒已直接发送域名管理员。
      </p>
      <p v-if="selected.stale || selected.missing" class="warning-text">
        云侧信息超过 24 小时未刷新或本次同步未见，请先核实再决定。
      </p>
      <div class="business-actions">
        <button class="secondary" :disabled="acting" @click="openAsset">
          在云端台账中打开
        </button>
      </div>
      <form
        v-if="canAcknowledge"
        class="business-form"
        @submit.prevent="acknowledge"
      >
        <label
          >知悉说明（记录到处理历史）<textarea
            v-model="note"
            required
            maxlength="1000"
            rows="3"
          ></textarea>
        </label>
        <button class="primary" :disabled="acting || !note.trim()">
          确认已知悉
        </button>
      </form>
      <section class="business-section">
        <h3>处理历史</h3>
        <ol class="history-list">
          <li v-for="(event, index) in selected.events" :key="index">
            <strong>{{ kindLabels[event.kind] || event.kind }}</strong>
            <span v-if="event.level_days !== null">
              · {{ levelText(event.level_days) }}</span
            >
            <span v-if="event.backfilled"> · 补发</span>
            · {{ event.actor }}
            <p class="purpose">{{ time(event.occurred_at) }}（北京时间）</p>
            <p v-if="event.note" class="plain-note">{{ event.note }}</p>
          </li>
        </ol>
      </section>
    </template>
  </dialog>
</template>
