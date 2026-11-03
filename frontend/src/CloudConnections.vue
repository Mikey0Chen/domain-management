<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { mutate, request } from "./api";
interface Run {
  id: string;
  status: string;
  created_at: string;
  finished_at: string | null;
  pages: number;
  items: number;
  error: string;
  request_ids: string[];
}
interface Connection {
  id: string;
  name: string;
  provider: string;
  provider_label: string;
  enabled: boolean;
  default_project: string;
  last_success_at: string | null;
  stale: boolean;
  latest_run: Run | null;
}
const accounts = ref<Connection[]>([]);
const enabled = ref(false);
const busy = ref(false);
const error = ref("");
const notice = ref("");
const dialog = ref<HTMLDialogElement | null>(null);
const runs = ref<Run[]>([]);
const detailError = ref("");
let controller: AbortController | null = null;
let detailController: AbortController | null = null;
function status(value: string) {
  return (
    (
      {
        queued: "排队中",
        running: "同步中",
        success: "成功",
        failed: "失败",
      } as Record<string, string>
    )[value] ?? value
  );
}
function time(value: string | null) {
  return value
    ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "尚未成功同步";
}
async function load() {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  error.value = "";
  busy.value = true;
  try {
    const data = await request<{
      results: Connection[];
      sync_enabled: boolean;
    }>("/api/v1/cloud/accounts", current.signal);
    if (!current.signal.aborted) {
      accounts.value = data.results;
      enabled.value = data.sync_enabled;
    }
  } catch (cause) {
    if (!current.signal.aborted)
      error.value = cause instanceof Error ? cause.message : "读取失败";
  } finally {
    if (!current.signal.aborted) busy.value = false;
  }
}
async function sync(account: Connection) {
  busy.value = true;
  notice.value = "";
  error.value = "";
  try {
    await mutate(`/api/v1/cloud/accounts/${account.id}/runs`);
    notice.value = `已提交 ${account.name} 的只读同步，可刷新状态查看进度。`;
    await load();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
async function history(account: Connection) {
  detailController?.abort();
  const current = new AbortController();
  detailController = current;
  runs.value = [];
  detailError.value = "";
  dialog.value?.showModal();
  try {
    const data = await request<{ results: Run[] }>(
      `/api/v1/cloud/accounts/${account.id}/runs`,
      current.signal,
    );
    if (!current.signal.aborted) runs.value = data.results;
  } catch (cause) {
    if (!current.signal.aborted)
      detailError.value = cause instanceof Error ? cause.message : "读取失败";
  }
}
onMounted(load);
onBeforeUnmount(() => {
  controller?.abort();
  detailController?.abort();
});
</script>
<template>
  <section aria-labelledby="sync-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">CLOUD CONNECTIONS</p>
        <h1 id="sync-title">云账号与同步</h1>
        <p class="subtitle">跟踪只读同步进度，核对最近成功的数据时间。</p>
      </div>
      <button class="primary" :disabled="busy" @click="load">刷新状态</button>
    </div>
    <div class="demo-notice">
      <p>
        默认每 6 小时同步，失败后 15
        分钟重新安排。失败时保留上次成功的资产数据。
      </p>
    </div>
    <p v-if="notice" class="setup-note" role="status">{{ notice }}</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <div v-if="!enabled" class="setup-note">
      只读同步尚未启用。请由运维完成专用只读身份配置后启用连接。
    </div>
    <div class="inventory">
      <div v-if="!accounts.length" class="state">
        <strong>{{ busy ? "正在读取连接…" : "尚未配置云账号" }}</strong>
        <p>
          准备阿里云专用只读身份后，由运维登记连接。配置完成的账号会显示在这里。
        </p>
      </div>
      <div
        v-else
        class="table-region"
        tabindex="0"
        aria-label="云账号同步表格，可横向滚动"
      >
        <table>
          <caption class="visually-hidden">
            云账号同步状态
          </caption>
          <thead>
            <tr>
              <th>连接／默认项目</th>
              <th>最近成功</th>
              <th>最近任务</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="account in accounts" :key="account.id">
              <td>
                <strong>{{ account.name }}</strong>
                <p class="purpose">
                  {{ account.provider_label }} · {{ account.default_project }}
                </p>
                <span v-if="!account.enabled" class="unassigned"
                  >连接已停用</span
                >
              </td>
              <td>
                {{ time(account.last_success_at) }}
                <p
                  v-if="account.stale && account.last_success_at"
                  class="warning-text"
                >
                  超过 24 小时未刷新
                </p>
              </td>
              <td>
                <template v-if="account.latest_run"
                  ><span>{{ status(account.latest_run.status) }}</span>
                  <p class="purpose">
                    已读取 {{ account.latest_run.pages }} 页 /
                    {{ account.latest_run.items }} 条
                  </p>
                  <p v-if="account.latest_run.error" class="warning-text">
                    {{ account.latest_run.error }}
                  </p></template
                ><span v-else>尚无任务</span>
              </td>
              <td>
                <button
                  class="detail-link"
                  :disabled="
                    busy ||
                    !enabled ||
                    !account.enabled ||
                    ['queued', 'running'].includes(
                      account.latest_run?.status ?? '',
                    )
                  "
                  @click="sync(account)"
                >
                  立即同步</button
                ><button class="detail-link" @click="history(account)">
                  最近记录
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
  <dialog
    ref="dialog"
    aria-labelledby="runs-title"
    @close="detailController?.abort()"
  >
    <div class="dialog-heading">
      <h2 id="runs-title">最近 20 次同步</h2>
      <button
        class="close-button"
        aria-label="关闭同步记录"
        @click="dialog?.close()"
      >
        ×
      </button>
    </div>
    <p v-if="detailError" role="alert">{{ detailError }}</p>
    <p v-else-if="!runs.length">暂无同步记录。</p>
    <div v-for="run in runs" :key="run.id" class="sync-record">
      <strong>{{ status(run.status) }} · {{ time(run.created_at) }}</strong>
      <p>{{ run.pages }} 页 / {{ run.items }} 条</p>
      <p v-if="run.error" class="warning-text">{{ run.error }}</p>
      <p class="purpose">任务编号：{{ run.id }}</p>
    </div>
  </dialog>
</template>
<style scoped>
.sync-record {
  padding: 18px 0;
  border-bottom: 1px solid var(--border);
  line-height: 1.8;
  overflow-wrap: anywhere;
}
</style>
