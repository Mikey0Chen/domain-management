<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { mutate, request, type User } from "./api";
const props = defineProps<{ user: User }>();
interface Renewal {
  id: string;
  domain: string;
  project: string;
  decision: string;
  reason: string;
  status: string;
  status_label: string;
  version: number;
  requester_id: number;
  requester: string;
  baseline_expires_on: string;
  current_expires_on: string | null;
  auto_renew: boolean | null;
  stale: boolean;
  missing: boolean;
  verified_expires_on: string | null;
  verified_at: string | null;
  verification_run_id: string | null;
  events?: {
    actor: string;
    action: string;
    note: string;
    occurred_at: string;
  }[];
  cloud_request_ids?: string[];
}
const rows = ref<Renewal[]>([]);
const count = ref(0);
const page = ref(1);
const status = ref("all");
const query = ref("");
const busy = ref(false);
const error = ref("");
const selected = ref<Renewal | null>(null);
const detailError = ref("");
const message = ref("");
const note = ref("");
const acting = ref(false);
const dialog = ref<HTMLDialogElement | null>(null);
let controller: AbortController | null = null;
let detailController: AbortController | null = null;
const labels: Record<string, string> = {
  all: "全部申请",
  pending: "待审批",
  approved: "待执行",
  verifying: "待核验",
  verified: "已核验",
  rejected: "已退回",
  observing: "待到期观察",
  cancelled: "已撤销",
};
const actionNames: Record<string, string> = {
  submitted: "提交申请",
  approve: "批准",
  reject: "退回",
  execute: "登记执行",
  cancel: "撤销",
  verified: "云侧核验",
};
const actions = computed(() => {
  const item = selected.value;
  if (!item) return [];
  const result: string[] = [];
  if (
    props.user.role === "approver" &&
    item.status === "pending" &&
    item.requester_id !== props.user.id
  )
    result.push("approve", "reject");
  if (props.user.role === "domain_admin" && item.status === "approved")
    result.push("execute");
  if (
    (props.user.role === "domain_admin" &&
      ["pending", "approved", "verifying", "observing"].includes(
        item.status,
      )) ||
    (props.user.role === "owner" &&
      item.status === "pending" &&
      item.requester_id === props.user.id)
  )
    result.push("cancel");
  return result;
});
function time(value: string) {
  return new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });
}
async function load() {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  busy.value = true;
  error.value = "";
  try {
    const result = await request<{ count: number; results: Renewal[] }>(
      `/api/v1/renewals?${new URLSearchParams({ status: status.value, q: query.value, page: String(page.value) })}`,
      current.signal,
    );
    if (!current.signal.aborted) {
      rows.value = result.results;
      count.value = result.count;
    }
  } catch (cause) {
    if (!current.signal.aborted)
      error.value = cause instanceof Error ? cause.message : "读取失败";
  } finally {
    if (!current.signal.aborted) busy.value = false;
  }
}
function search() {
  page.value = 1;
  void load();
}
async function detail(item: Renewal) {
  detailController?.abort();
  const current = new AbortController();
  detailController = current;
  selected.value = null;
  detailError.value = "";
  note.value = "";
  message.value = "";
  dialog.value?.showModal();
  try {
    const data = await request<{ result: Renewal }>(
      `/api/v1/renewals/${item.id}`,
      current.signal,
    );
    if (!current.signal.aborted) selected.value = data.result;
  } catch (cause) {
    if (!current.signal.aborted)
      detailError.value =
        cause instanceof Error ? cause.message : "读取详情失败";
  }
}
async function act(action: string) {
  if (!selected.value) return;
  acting.value = true;
  detailError.value = "";
  message.value = "";
  try {
    const data = await mutate<{ result: Renewal }>(
      `/api/v1/renewals/${selected.value.id}`,
      { action, version: selected.value.version, note: note.value },
    );
    selected.value = data.result;
    note.value = "";
    message.value = `${actionNames[action]}已保存。`;
    void load();
  } catch (cause) {
    detailError.value = cause instanceof Error ? cause.message : "操作失败";
  } finally {
    acting.value = false;
  }
}
onMounted(load);
onBeforeUnmount(() => {
  controller?.abort();
  detailController?.abort();
});
</script>
<template>
  <section aria-labelledby="renewal-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">RENEWAL WORKSPACE</p>
        <h1 id="renewal-title">续费工作台</h1>
        <p class="subtitle">跟踪申请、审批、人工执行与云侧核验。</p>
      </div>
      <button class="primary" :disabled="busy" @click="load">刷新申请</button>
    </div>
    <div class="demo-notice">
      <p>
        从云端台账的域名详情发起申请。实际续费在阿里云控制台执行；系统只读同步到期信息。
      </p>
    </div>
    <div class="inventory">
      <form class="toolbar business-filters" @submit.prevent="search">
        <label
          >申请状态<select v-model="status" @change="search">
            <option v-for="(label, key) in labels" :key="key" :value="key">
              {{ label }}
            </option>
          </select></label
        ><label
          >搜索域名<input
            v-model="query"
            maxlength="100"
            type="search" /></label
        ><button class="secondary">搜索申请</button>
      </form>
      <p v-if="error" class="state" role="alert">
        {{ error }} <button class="secondary" @click="load">重新加载</button>
      </p>
      <p v-else-if="busy" class="state" role="status">正在读取申请…</p>
      <div v-else-if="!rows.length" class="state">
        <strong>暂无匹配的续费申请</strong>
        <p>接入域名后，在详情中填写理由并提交续费或放弃意见。</p>
      </div>
      <div
        v-else
        class="table-region"
        tabindex="0"
        aria-label="续费申请表格，可横向滚动"
      >
        <table>
          <caption class="visually-hidden">
            授权范围续费申请
          </caption>
          <thead>
            <tr>
              <th>域名／项目</th>
              <th>申请类型</th>
              <th>状态与风险</th>
              <th>申请人</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in rows" :key="item.id">
              <td>
                {{ item.domain }}
                <p class="purpose">{{ item.project }}</p>
              </td>
              <td>{{ item.decision === "renew" ? "续费" : "放弃续费" }}</td>
              <td>
                <strong>{{ item.status_label }}</strong>
                <p
                  v-if="
                    item.decision === 'abandon' &&
                    item.auto_renew &&
                    item.status === 'observing'
                  "
                  class="warning-text"
                >
                  放弃与自动续费冲突
                </p>
                <p v-if="item.missing || item.stale" class="warning-text">
                  云侧信息待核实
                </p>
                <p class="purpose">
                  云侧到期：{{ item.current_expires_on || "未知" }}
                </p>
              </td>
              <td>{{ item.requester }}</td>
              <td>
                <button
                  class="detail-link"
                  :aria-label="`处理 ${item.domain} 申请`"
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
        <span>{{ count }} 条申请</span>
        <div class="pagination">
          <button
            :disabled="page <= 1 || busy"
            @click="
              page--;
              load();
            "
          >
            上一页</button
          ><span>{{ page }} / {{ Math.max(1, Math.ceil(count / 20)) }}</span
          ><button
            :disabled="page * 20 >= count || busy"
            @click="
              page++;
              load();
            "
          >
            下一页
          </button>
        </div>
      </div>
    </div>
  </section>
  <dialog
    ref="dialog"
    aria-labelledby="renewal-detail-title"
    @close="detailController?.abort()"
    @cancel="acting && $event.preventDefault()"
  >
    <div class="dialog-heading">
      <h2 id="renewal-detail-title">续费申请详情</h2>
      <button
        class="close-button"
        aria-label="关闭申请详情"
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
        {{ selected.decision === "renew" ? "续费" : "放弃续费" }} ·
        <strong>{{ selected.status_label }}</strong>
      </p>
      <p class="plain-note">申请理由：{{ selected.reason }}</p>
      <p>
        申请时到期：{{ selected.baseline_expires_on }} → 当前云侧到期：{{
          selected.current_expires_on || "未知"
        }}
      </p>
      <p v-if="selected.stale || selected.missing" class="warning-text">
        最近云侧信息过期或本次未见，请核实当前状态。
      </p>
      <p
        v-if="selected.decision === 'abandon' && selected.auto_renew"
        class="warning-text"
      >
        云端自动续费仍开启。放弃决定不会关闭云端设置。
      </p>
      <p v-if="selected.status === 'approved'" class="detail-note">
        由域名管理员在阿里云控制台执行续费，再填写操作时间、操作人及订单参考信息。请勿填写云密钥。
      </p>
      <p
        v-if="
          selected.status === 'approved' &&
          selected.current_expires_on &&
          selected.current_expires_on > selected.baseline_expires_on
        "
        class="warning-text"
      >
        云侧到期日已延长，请核对实际订单后补登记执行记录，避免重复续费。补登记后仍需下一次完整同步核验。
      </p>
      <p v-if="selected.status === 'verifying'" class="detail-note">
        已登记执行，等待之后启动的完整同步观察到更晚的到期日期。可以在“云账号与同步”触发只读查询。
      </p>
      <div v-if="selected.verified_at" class="business-section">
        <h3>核验证据</h3>
        <p>
          {{ selected.baseline_expires_on }} →
          {{ selected.verified_expires_on }}
        </p>
        <p>核验时间：{{ time(selected.verified_at) }}</p>
        <p class="plain-note">同步任务：{{ selected.verification_run_id }}</p>
        <p class="plain-note">
          云请求 ID：{{ selected.cloud_request_ids?.join("、") || "未记录" }}
        </p>
      </div>
      <form v-if="actions.length" class="business-form" @submit.prevent>
        <label
          >处理说明（审批意见／执行记录／撤销原因）<textarea
            v-model="note"
            required
            maxlength="1000"
            rows="3"
          ></textarea>
        </label>
        <div class="business-actions">
          <button
            v-for="action in actions"
            :key="action"
            class="secondary"
            :disabled="acting || !note.trim()"
            @click="act(action)"
          >
            {{ actionNames[action] }}
          </button>
        </div>
      </form>
      <section class="business-section">
        <h3>处理历史</h3>
        <ol class="history-list">
          <li v-for="(event, index) in selected.events" :key="index">
            <strong>{{ actionNames[event.action] || event.action }}</strong> ·
            {{ event.actor }}
            <p class="purpose">{{ time(event.occurred_at) }}（北京时间）</p>
            <p class="plain-note">{{ event.note }}</p>
          </li>
        </ol>
      </section>
    </template>
  </dialog>
</template>
