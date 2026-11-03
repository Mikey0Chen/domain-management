<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  request,
  downloadAssets,
  type CloudAsset as Asset,
  type User,
} from "./api";
import AssetBusiness from "./AssetBusiness.vue";
import AssetBatch from "./AssetBatch.vue";
const props = defineProps<{ user: User; initialQuery?: string }>();
const checked = ref<string[]>([]);
const exportBusy = ref(false);
const actionError = ref("");
const tag = ref("");
const appliedFilters = ref({ q: "", risk: "all", tag: "" });
const selectedRows = computed(
  () => data.value?.results.filter((a) => checked.value.includes(a.id)) ?? [],
);
async function exportCsv() {
  exportBusy.value = true;
  actionError.value = "";
  try {
    await downloadAssets(appliedFilters.value);
  } catch (cause) {
    actionError.value = cause instanceof Error ? cause.message : "导出失败";
  } finally {
    exportBusy.value = false;
  }
}
function saved(asset: Asset) {
  selected.value = asset;
  void load();
}
interface Result {
  count: number;
  results: Asset[];
  overview: { total: number; due: number; unknown: number; missing: number };
}
const data = ref<Result | null>(null);
const query = ref(props.initialQuery ?? "");
const risk = ref("all");
const page = ref(1);
const error = ref("");
const loading = ref(false);
const selected = ref<Asset | null>(null);
const detailError = ref("");
const dialog = ref<HTMLDialogElement | null>(null);
let controller: AbortController | null = null;
let detailController: AbortController | null = null;
const pages = computed(() =>
  Math.max(1, Math.ceil((data.value?.count ?? 0) / 20)),
);
const filters = [
  { key: "all", label: "全部域名" },
  { key: "due", label: "30 天内到期" },
  { key: "expired", label: "已过期" },
  { key: "unknown", label: "到期未知" },
  { key: "missing", label: "待核查" },
  { key: "unassigned", label: "待分配负责人" },
];
function time(value: string) {
  return new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });
}
function domainStatus(value: string) {
  return (
    (
      { "1": "急需续费", "2": "急需赎回", "3": "正常" } as Record<
        string,
        string
      >
    )[value] || "未知"
  );
}
function renew(value: boolean | null) {
  return value === null ? "未知" : value ? "已开启" : "未开启";
}
function days(value: number | null) {
  if (value === null) return "待核实到期时间";
  return value < 0
    ? `已过期 ${-value} 天`
    : value === 0
      ? "今天到期"
      : `${value} 天后到期`;
}
async function load() {
  checked.value = [];
  controller?.abort();
  const current = new AbortController();
  controller = current;
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      q: query.value.trim(),
      tag: tag.value.trim(),
      risk: risk.value,
      page: String(page.value),
    });
    const result = await request<Result>(
      `/api/v1/cloud/assets?${params}`,
      current.signal,
    );
    if (!current.signal.aborted) {
      data.value = result;
      appliedFilters.value = {
        q: params.get("q")!,
        risk: params.get("risk")!,
        tag: params.get("tag")!,
      };
    }
  } catch (cause) {
    if (!current.signal.aborted)
      error.value = cause instanceof Error ? cause.message : "云端台账加载失败";
  } finally {
    if (!current.signal.aborted) loading.value = false;
  }
}
function search() {
  page.value = 1;
  void load();
}
function filter(value: string) {
  risk.value = value;
  search();
}
function changePage(offset: number) {
  page.value += offset;
  void load();
}
async function detail(item: Asset) {
  detailController?.abort();
  const current = new AbortController();
  detailController = current;
  selected.value = null;
  detailError.value = "";
  dialog.value?.showModal();
  try {
    const result = await request<{ result: Asset }>(
      `/api/v1/cloud/assets/${item.id}`,
      current.signal,
    );
    if (!current.signal.aborted) selected.value = result.result;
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
  <section aria-labelledby="cloud-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">CLOUD INVENTORY</p>
        <h1 id="cloud-title">云端域名台账</h1>
        <p class="subtitle">查看授权范围内的云端注册信息与业务归属。</p>
      </div>
      <button class="primary" :disabled="loading" @click="load">
        刷新台账
      </button>
    </div>
    <div class="demo-notice">
      <p>
        仅查询云端信息。自动续费开启不代表续费成功；同步失败时保留上次成功的数据。
      </p>
    </div>
    <div v-if="data" class="metrics">
      <button class="metric" @click="filter('all')">
        <span class="metric-label">授权范围资产</span
        ><strong>{{ data.overview.total }}<small>个</small></strong
        ><span class="metric-note">当前查询范围</span>
      </button>
      <button class="metric warning" @click="filter('due')">
        <span class="metric-label">30 天内到期</span
        ><strong>{{ data.overview.due }}<small>个</small></strong
        ><span class="metric-note">提前安排续费</span>
      </button>
      <button class="metric" @click="filter('unknown')">
        <span class="metric-label">到期时间未知</span
        ><strong>{{ data.overview.unknown }}<small>个</small></strong
        ><span class="metric-note">待云侧信息核实</span>
      </button>
      <button class="metric warning" @click="filter('missing')">
        <span class="metric-label">本次未见</span
        ><strong>{{ data.overview.missing }}<small>个</small></strong
        ><span class="metric-note">保留资产，等待核查</span>
      </button>
    </div>
    <p v-if="actionError" class="form-error" role="alert">{{ actionError }}</p>
    <div class="business-actions">
      <button
        class="secondary"
        :disabled="exportBusy || loading || !data?.count"
        @click="exportCsv"
      >
        {{ exportBusy ? "正在导出…" : "导出当前筛选 CSV" }}
      </button>
      <AssetBatch
        v-if="props.user.role === 'domain_admin'"
        :assets="selectedRows"
        @completed="load"
      />
    </div>
    <div class="inventory">
      <div class="toolbar">
        <div class="filters" aria-label="云端风险筛选">
          <button
            v-for="item in filters"
            :key="item.key"
            :aria-pressed="risk === item.key"
            :class="{ active: risk === item.key }"
            @click="filter(item.key)"
          >
            {{ item.label }}
          </button>
        </div>
        <form class="search" @submit.prevent="search">
          <label class="visually-hidden" for="cloud-search"
            >搜索云端域名、项目或负责人</label
          ><input
            id="cloud-search"
            v-model="query"
            maxlength="100"
            type="search"
            placeholder="搜索域名、项目或负责人"
          /><label class="visually-hidden" for="cloud-tag">按标签筛选</label
          ><input
            id="cloud-tag"
            v-model="tag"
            maxlength="32"
            placeholder="标签"
          /><button>搜索</button>
        </form>
      </div>
      <div
        class="table-region"
        tabindex="0"
        aria-label="云端域名表格，可横向滚动"
        :aria-busy="loading"
      >
        <div v-if="loading" class="state" role="status">正在获取云端台账…</div>
        <div v-else-if="error" class="state" role="alert">
          <p>{{ error }}</p>
          <button class="secondary" @click="load">重新加载</button>
        </div>
        <div v-else-if="!data?.results.length" class="state">
          <strong>{{
            query || risk !== "all" ? "没有匹配的域名" : "尚无云端资产"
          }}</strong>
          <p>连接账号并完成首次同步后，获授权的域名会显示在这里。</p>
        </div>
        <table v-else>
          <caption class="visually-hidden">
            云端域名资产清单
          </caption>
          <thead>
            <tr>
              <th v-if="props.user.role === 'domain_admin'">
                <input
                  type="checkbox"
                  aria-label="选择本页全部域名"
                  :checked="
                    !!data?.results.length &&
                    checked.length === data.results.length
                  "
                  @change="
                    checked = ($event.target as HTMLInputElement).checked
                      ? data!.results.map((a) => a.id)
                      : []
                  "
                />
              </th>
              <th>域名／云账号</th>
              <th>项目／负责人</th>
              <th>到期时间</th>
              <th>自动续费</th>
              <th>最近观察</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in data.results" :key="item.id">
              <td v-if="props.user.role === 'domain_admin'">
                <input
                  v-model="checked"
                  type="checkbox"
                  :value="item.id"
                  :aria-label="`选择 ${item.name}`"
                />
              </td>
              <td>
                <button class="domain-link" @click="detail(item)">
                  {{ item.name }}
                </button>
                <p class="purpose">
                  {{ item.provider_label }} · {{ item.account }}
                </p>
                <span v-if="item.duplicate_name" class="unassigned"
                  >同名待核实</span
                >
              </td>
              <td>
                {{ item.project }}
                <p class="purpose">{{ item.owner || "待分配" }}</p>
              </td>
              <td>
                {{ item.expires_on || "未知"
                }}<span
                  class="expiry"
                  :class="{
                    'warning-text':
                      item.days_remaining !== null && item.days_remaining <= 30,
                  }"
                  >{{ days(item.days_remaining) }}</span
                >
              </td>
              <td>{{ renew(item.auto_renew) }}</td>
              <td>
                <span v-if="item.missing_since" class="unassigned"
                  >本次未见 · 待核查</span
                ><span v-else-if="item.stale" class="unassigned"
                  >超过 24 小时未刷新</span
                ><span v-else>已观察</span>
                <p class="purpose">{{ time(item.last_seen_at) }}</p>
              </td>
              <td>
                <button
                  class="detail-link"
                  :aria-label="`查看 ${item.name} 云端详情`"
                  @click="detail(item)"
                >
                  详情 ↗
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="table-footer">
        <span
          >{{ data?.count ?? 0 }} 个匹配域名 · 来源：阿里云域名注册服务</span
        >
        <div v-if="pages > 1" class="pagination">
          <button :disabled="page <= 1 || loading" @click="changePage(-1)">
            上一页</button
          ><span>{{ page }} / {{ pages }}</span
          ><button :disabled="page >= pages || loading" @click="changePage(1)">
            下一页
          </button>
        </div>
      </div>
    </div>
  </section>
  <dialog
    ref="dialog"
    aria-labelledby="cloud-detail-title"
    @close="detailController?.abort()"
  >
    <div class="dialog-heading">
      <h2 id="cloud-detail-title">云端域名详情</h2>
      <button
        class="close-button"
        aria-label="关闭云端详情"
        @click="dialog?.close()"
      >
        ×
      </button>
    </div>
    <p v-if="detailError" role="alert">{{ detailError }}</p>
    <p v-else-if="!selected" role="status">正在读取详情…</p>
    <template v-else
      ><h3 class="detail-domain">{{ selected.name }}</h3>
      <dl>
        <div>
          <dt>云账号</dt>
          <dd>{{ selected.account }}</dd>
        </div>
        <div>
          <dt>项目</dt>
          <dd>{{ selected.project }}</dd>
        </div>
        <div>
          <dt>负责人</dt>
          <dd>{{ selected.owner || "待分配" }}</dd>
        </div>
        <div>
          <dt>注册时间</dt>
          <dd>{{ selected.registered_on || "未知" }}</dd>
        </div>
        <div>
          <dt>到期时间</dt>
          <dd>{{ selected.expires_on || "未知" }}</dd>
        </div>
        <div>
          <dt>自动续费</dt>
          <dd>{{ renew(selected.auto_renew) }}</dd>
        </div>
        <div>
          <dt>云侧状态</dt>
          <dd>{{ domainStatus(selected.domain_status) }}</dd>
        </div>
        <div>
          <dt>最近观察</dt>
          <dd>{{ time(selected.last_seen_at) }}（北京时间）</dd>
        </div>
      </dl>
      <p class="detail-note">
        云侧字段只读。未在本次列表中出现的域名保留待核查，不自动删除。
      </p>
      <AssetBusiness
        :key="selected.id"
        :asset="selected"
        :user="user"
        @saved="saved"
      />
    </template>
  </dialog>
</template>
