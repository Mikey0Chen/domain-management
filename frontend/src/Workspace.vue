<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { request } from "./api";
import type { Domain, DomainPage, Overview, Risk } from "./api";
import type { User } from "./api";
import AccountManager from "./AccountManager.vue";
import AuditLog from "./AuditLog.vue";
import CloudInventory from "./CloudInventory.vue";
import RenewalDesk from "./RenewalDesk.vue";
import CloudConnections from "./CloudConnections.vue";
import TodoDesk from "./TodoDesk.vue";
import NotificationRules from "./NotificationRules.vue";

const props = defineProps<{ user: User }>();
const emit = defineEmits<{ logout: [] }>();
const cloudQuery = ref("");
function openAsset(name: string) {
  cloudQuery.value = name;
  tab.value = "cloud";
}
function openCloud() {
  cloudQuery.value = "";
  tab.value = "cloud";
}
const tab = ref(
  props.user.can_read_assets
    ? props.user.demo_enabled
      ? "inventory"
      : "cloud"
    : props.user.role === "security_admin"
      ? "accounts"
      : props.user.can_manage_cloud
        ? "sync"
        : "audit",
);

// The sidebar has to say which page is open. It used to colour its first link, which looked like a
// selection only while that link happened to be the landing page: with the demo entries hidden the
// first link is 我的待办, so the highlight sat there whatever the user clicked.
const hash = ref(window.location.hash);
function syncHash() {
  hash.value = window.location.hash;
}
const activeNav = computed(() => {
  if (tab.value !== "inventory") return tab.value;
  // 资产总览 and 域名台账 are two anchors into the same page; the in-page hash tells them apart.
  return hash.value === "#inventory" ? "inventory" : "overview";
});

const overview = ref<Overview | null>(null);
const overviewError = ref("");
const results = ref<Domain[]>([]);
const total = ref(0);
const query = ref("");
const risk = ref<Risk>("all");
const page = ref(1);
const loading = ref(true);
const error = ref("");
const dialog = ref<HTMLDialogElement | null>(null);
const selected = ref<Domain | null>(null);
const detailError = ref("");
let listController: AbortController | null = null;
let detailController: AbortController | null = null;
let overviewController: AbortController | null = null;
const pages = computed(() => Math.max(1, Math.ceil(total.value / 20)));
const filters: { key: Risk; label: string }[] = [
  { key: "all", label: "全部域名" },
  { key: "due", label: "30 天内到期" },
  { key: "unassigned", label: "待分配负责人" },
  { key: "expired", label: "已过期" },
];
const metrics = computed(() => [
  {
    key: "all" as Risk,
    label: "管理中的域名",
    value: overview.value?.total,
    note: "所有演示资产",
    tone: "",
  },
  {
    key: "due" as Risk,
    label: "30 天内到期",
    value: overview.value?.due,
    note: "需要提前安排续费",
    tone: "warning",
  },
  {
    key: "unassigned" as Risk,
    label: "待分配负责人",
    value: overview.value?.unassigned,
    note: "补齐资产责任归属",
    tone: "",
  },
  {
    key: "expired" as Risk,
    label: "已过期",
    value: overview.value?.expired,
    note: "需要核实处理状态",
    tone: "danger",
  },
]);

function dateTime(value: string) {
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
}
function expiryText(item: Domain) {
  if (item.days_remaining < 0) return `已过期 ${-item.days_remaining} 天`;
  if (item.days_remaining === 0) return "今天到期";
  return `${item.days_remaining} 天后到期`;
}
function renewText(value: boolean | null) {
  return value === null ? "未知" : value ? "已开启" : "未开启";
}
function importanceText(value: Domain["importance"]) {
  return { critical: "关键", normal: "普通", reserve: "品牌保护" }[value];
}
function message(cause: unknown) {
  return cause instanceof Error ? cause.message : "获取失败，请稍后重试。";
}

async function loadOverview() {
  overviewController?.abort();
  const controller = new AbortController();
  overviewController = controller;
  overviewError.value = "";
  try {
    overview.value = await request<Overview>(
      "/api/v1/demo/overview",
      controller.signal,
    );
  } catch (cause) {
    if (!controller.signal.aborted) {
      overview.value = null;
      overviewError.value = message(cause);
    }
  }
}
async function loadDomains() {
  listController?.abort();
  const controller = new AbortController();
  listController = controller;
  loading.value = true;
  error.value = "";
  try {
    const params = new URLSearchParams({
      q: query.value.trim(),
      risk: risk.value,
      page: String(page.value),
    });
    const data = await request<DomainPage>(
      `/api/v1/demo/domains?${params}`,
      controller.signal,
    );
    if (controller.signal.aborted) return;
    results.value = data.results;
    total.value = data.count;
  } catch (cause) {
    if (!controller.signal.aborted) {
      results.value = [];
      total.value = 0;
      error.value = message(cause);
    }
  } finally {
    if (!controller.signal.aborted) loading.value = false;
  }
}
function search() {
  page.value = 1;
  void loadDomains();
}
function setRisk(value: Risk) {
  risk.value = value;
  search();
}
function clearFilters() {
  query.value = "";
  risk.value = "all";
  search();
}
function changePage(offset: number) {
  page.value += offset;
  void loadDomains();
}
async function refresh() {
  await Promise.all([loadOverview(), loadDomains()]);
}
async function openDetail(item: Domain) {
  detailController?.abort();
  const controller = new AbortController();
  detailController = controller;
  selected.value = null;
  detailError.value = "";
  await nextTick();
  dialog.value?.showModal();
  try {
    const data = await request<{ source: "demo"; result: Domain }>(
      `/api/v1/demo/domains/${item.id}`,
      controller.signal,
    );
    if (!controller.signal.aborted) selected.value = data.result;
  } catch (cause) {
    if (!controller.signal.aborted) detailError.value = message(cause);
  }
}
function closeDetail() {
  detailController?.abort();
  dialog.value?.close();
}
onMounted(() => {
  window.addEventListener("hashchange", syncHash);
  if (props.user.can_read_assets) void refresh();
});
onBeforeUnmount(() => {
  window.removeEventListener("hashchange", syncHash);
  listController?.abort();
  detailController?.abort();
  overviewController?.abort();
});
</script>

<template>
  <a class="skip-link" href="#main">跳到主要内容</a>
  <div class="shell">
    <aside class="sidebar">
      <a class="brand" href="#overview" aria-label="域名管理台首页"
        ><span class="brand-mark">域</span
        ><span>域名管理台<small>企业资产管理</small></span></a
      >
      <p class="nav-label">工作空间</p>
      <nav aria-label="主导航">
        <template v-if="user.can_read_assets"
          ><a
            v-if="user.demo_enabled"
            href="#overview"
            :class="{ active: activeNav === 'overview' }"
            :aria-current="activeNav === 'overview' ? 'page' : undefined"
            @click="tab = 'inventory'"
            ><span aria-hidden="true">◫</span>资产总览</a
          >
          <a
            href="#todos"
            :class="{ active: activeNav === 'todos' }"
            :aria-current="activeNav === 'todos' ? 'page' : undefined"
            @click="tab = 'todos'"
            >我的待办</a
          >
          <a
            v-if="user.demo_enabled"
            href="#inventory"
            :class="{ active: activeNav === 'inventory' }"
            :aria-current="activeNav === 'inventory' ? 'page' : undefined"
            @click="tab = 'inventory'"
            ><span aria-hidden="true">≡</span>域名台账</a
          >
          <a
            href="#cloud-assets"
            :class="{ active: activeNav === 'cloud' }"
            :aria-current="activeNav === 'cloud' ? 'page' : undefined"
            @click="openCloud"
            >云端台账</a
          ><a
            href="#renewals"
            :class="{ active: activeNav === 'renewals' }"
            :aria-current="activeNav === 'renewals' ? 'page' : undefined"
            @click="tab = 'renewals'"
            >续费工作台</a
          ></template
        >
        <a
          v-if="user.can_manage_cloud"
          href="#cloud-sync"
          :class="{ active: activeNav === 'sync' }"
          :aria-current="activeNav === 'sync' ? 'page' : undefined"
          @click="tab = 'sync'"
          >云账号与同步</a
        >
        <a
          v-if="user.can_manage_cloud"
          href="#notify-rules"
          :class="{ active: activeNav === 'rules' }"
          :aria-current="activeNav === 'rules' ? 'page' : undefined"
          @click="tab = 'rules'"
          >通知规则</a
        >
        <a
          v-if="user.role === 'security_admin'"
          href="#accounts"
          :class="{ active: activeNav === 'accounts' }"
          :aria-current="activeNav === 'accounts' ? 'page' : undefined"
          @click="tab = 'accounts'"
          >账号与授权</a
        >
        <a
          v-if="user.role === 'auditor'"
          href="#audit"
          :class="{ active: activeNav === 'audit' }"
          :aria-current="activeNav === 'audit' ? 'page' : undefined"
          @click="tab = 'audit'"
          >操作审计</a
        >
      </nav>
      <div class="sidebar-note">
        <span class="small-dot"></span>开发演示环境
        <p>先让每一个域名都有清晰的归属。</p>
        <small>v0.5.0-dev</small>
      </div>
    </aside>

    <main id="main">
      <header class="topbar">
        <span>资产管理 <span class="slash">/</span> {{ user.role_label }}</span>
        <div class="user-bar">
          <span>{{ user.display_name }}</span
          ><span class="environment">开发预览</span
          ><button class="detail-link" @click="emit('logout')">退出登录</button>
        </div>
      </header>
      <div class="content">
        <template
          v-if="
            tab === 'inventory' && user.can_read_assets && user.demo_enabled
          "
        >
          <section id="overview" aria-labelledby="page-title">
            <div class="page-heading">
              <div>
                <p class="eyebrow">DOMAIN INVENTORY</p>
                <h1 id="page-title">域名资产，一目了然。</h1>
                <p class="subtitle">掌握资产归属，及时处理每一次到期。</p>
              </div>
              <button class="primary" :disabled="loading" @click="refresh">
                {{ loading ? "正在加载…" : "刷新台账" }}
              </button>
            </div>
            <div class="demo-notice">
              <span class="notice-icon" aria-hidden="true">i</span>
              <p>
                <strong>当前展示模拟资产。</strong> 所有域名使用保留的 .example
                后缀；同步数据请查看“云端台账”。
              </p>
            </div>
            <p v-if="overviewError" role="alert" class="error-inline">
              总览获取失败：{{ overviewError }}
              <button @click="loadOverview">重试总览</button>
            </p>
            <div class="metrics">
              <button
                v-for="metric in metrics"
                :key="metric.key"
                class="metric"
                :class="metric.tone"
                :aria-pressed="risk === metric.key"
                @click="setRisk(metric.key)"
              >
                <span class="metric-label"
                  >{{ metric.label }}<span aria-hidden="true">↗</span></span
                ><strong>{{ metric.value ?? "—" }}<small>个</small></strong
                ><span class="metric-note">{{ metric.note }}</span>
              </button>
            </div>
          </section>

          <section
            id="inventory"
            class="inventory"
            aria-labelledby="inventory-title"
          >
            <div class="section-heading">
              <div>
                <h2 id="inventory-title">域名台账</h2>
                <p>按业务归属和到期状态查看资产</p>
              </div>
              <span class="count" aria-live="polite">{{
                loading ? "加载中" : `${total} 个匹配域名`
              }}</span>
            </div>
            <div class="toolbar">
              <div class="filters" aria-label="风险筛选">
                <button
                  v-for="filter in filters"
                  :key="filter.key"
                  :class="{ active: risk === filter.key }"
                  :aria-pressed="risk === filter.key"
                  @click="setRisk(filter.key)"
                >
                  {{ filter.label }}
                </button>
              </div>
              <form class="search" @submit.prevent="search">
                <label class="visually-hidden" for="domain-search"
                  >搜索域名、项目或负责人</label
                ><input
                  id="domain-search"
                  v-model="query"
                  maxlength="100"
                  placeholder="搜索域名、项目或负责人"
                  type="search"
                /><button type="submit">搜索</button>
              </form>
            </div>
            <div
              class="table-region"
              :aria-busy="loading"
              tabindex="0"
              aria-label="域名资产表格，可横向滚动"
            >
              <div v-if="loading" class="state" role="status">
                正在获取域名资产…
              </div>
              <div v-else-if="error" class="state" role="alert">
                <strong>台账暂时无法加载</strong>
                <p>{{ error }}</p>
                <button class="secondary" @click="loadDomains">重新加载</button>
              </div>
              <div v-else-if="!results.length" class="state">
                <strong>没有匹配的域名</strong>
                <p>试试其他关键词，或清除筛选查看全部资产。</p>
                <button class="secondary" @click="clearFilters">
                  清除筛选
                </button>
              </div>
              <table v-else>
                <caption class="visually-hidden">
                  模拟域名资产清单
                </caption>
                <thead>
                  <tr>
                    <th scope="col">域名 / 用途</th>
                    <th scope="col">所属项目</th>
                    <th scope="col">负责人</th>
                    <th scope="col">到期时间</th>
                    <th scope="col">自动续费</th>
                    <th scope="col">重要程度</th>
                    <th scope="col">
                      <span class="visually-hidden">操作</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in results" :key="item.id">
                    <td>
                      <button class="domain-link" @click="openDetail(item)">
                        {{ item.name }}
                      </button>
                      <p class="purpose">{{ item.purpose }}</p>
                    </td>
                    <td>{{ item.project }}</td>
                    <td>
                      <span :class="item.owner ? 'owner' : 'unassigned'">{{
                        item.owner || "待分配"
                      }}</span>
                    </td>
                    <td>
                      <span class="date">{{ item.expires_on }}</span
                      ><span
                        class="expiry"
                        :class="
                          item.days_remaining < 0
                            ? 'danger-text'
                            : item.days_remaining <= 30
                              ? 'warning-text'
                              : ''
                        "
                        >{{ expiryText(item) }}</span
                      >
                    </td>
                    <td>
                      <span
                        class="renew"
                        :class="{ enabled: item.auto_renew === true }"
                        >{{ renewText(item.auto_renew) }}</span
                      >
                    </td>
                    <td>
                      <span class="badge" :class="item.importance">{{
                        importanceText(item.importance)
                      }}</span>
                    </td>
                    <td>
                      <button
                        class="detail-link"
                        :aria-label="`查看 ${item.name} 详情`"
                        @click="openDetail(item)"
                      >
                        详情 <span aria-hidden="true">↗</span>
                      </button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="table-footer">
              <span>数据来源：演示数据库 · 自动续费状态不代表续费成功</span>
              <div v-if="pages > 1" class="pagination">
                <button
                  :disabled="page <= 1 || loading"
                  @click="changePage(-1)"
                >
                  上一页</button
                ><span>{{ page }} / {{ pages }}</span
                ><button
                  :disabled="page >= pages || loading"
                  @click="changePage(1)"
                >
                  下一页
                </button>
              </div>
            </div>
          </section>
          <footer class="page-footer">
            <span>当前是模拟台账。阿里云同步数据请查看“云端台账”。</span
            ><span v-if="overview"
              >数据读取于 {{ dateTime(overview.as_of) }}（北京时间）</span
            >
          </footer>
        </template>
        <TodoDesk
          v-else-if="tab === 'todos' && user.can_read_assets"
          :user="user"
          @open-asset="openAsset"
        />
        <CloudInventory
          v-else-if="tab === 'cloud' && user.can_read_assets"
          :user="user"
          :initial-query="cloudQuery"
        />
        <RenewalDesk
          v-else-if="tab === 'renewals' && user.can_read_assets"
          :user="user"
        />
        <CloudConnections v-else-if="tab === 'sync' && user.can_manage_cloud" />
        <NotificationRules
          v-else-if="tab === 'rules' && user.can_manage_cloud"
        />
        <AccountManager
          v-else-if="tab === 'accounts' && user.role === 'security_admin'"
          :current-user="user"
        />
        <AuditLog v-else-if="tab === 'audit' && user.role === 'auditor'" />
        <p v-else>当前角色没有可用的业务页面，请联系安全管理员确认授权。</p>
      </div>
    </main>
  </div>

  <dialog
    ref="dialog"
    aria-labelledby="detail-title"
    @close="detailController?.abort()"
  >
    <div class="dialog-heading">
      <div>
        <p class="eyebrow">DOMAIN DETAILS</p>
        <h2 id="detail-title">域名详情</h2>
      </div>
      <button class="close-button" aria-label="关闭详情" @click="closeDetail">
        ×
      </button>
    </div>
    <p v-if="detailError" role="alert">{{ detailError }}</p>
    <p v-else-if="!selected" role="status">正在读取详情…</p>
    <template v-else
      ><h3 class="detail-domain">{{ selected.name }}</h3>
      <p class="detail-demo">模拟资产 · 演示数据</p>
      <dl>
        <div>
          <dt>所属项目</dt>
          <dd>{{ selected.project }}</dd>
        </div>
        <div>
          <dt>负责人</dt>
          <dd>{{ selected.owner || "待分配" }}</dd>
        </div>
        <div>
          <dt>用途</dt>
          <dd>{{ selected.purpose }}</dd>
        </div>
        <div>
          <dt>到期时间</dt>
          <dd>{{ selected.expires_on }} · {{ expiryText(selected) }}</dd>
        </div>
        <div>
          <dt>自动续费</dt>
          <dd>{{ renewText(selected.auto_renew) }}</dd>
        </div>
        <div>
          <dt>重要程度</dt>
          <dd>{{ importanceText(selected.importance) }}</dd>
        </div>
      </dl>
      <p class="detail-note">
        域名到期与证书到期独立管理。当前仅展示域名注册到期的模拟信息。
      </p></template
    >
  </dialog>
</template>
