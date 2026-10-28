<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  mutate,
  request,
  type NotificationRule,
  type NotificationTask,
  type NotifyStatus,
  type OpsStatus,
} from "./api";
const rule = ref<NotificationRule | null>(null);
const status = ref<NotifyStatus | null>(null);
const ops = ref<OpsStatus | null>(null);
const form = ref({
  levels: "",
  digest_within_days: 7,
  escalation_workdays: 2,
  scan_time: "09:00",
  include_domain_names: false,
  login_url: "",
  admin_recipients: "",
});
const busy = ref(false);
const saving = ref(false);
const error = ref("");
const notice = ref("");
let controller: AbortController | null = null;
const failed = computed(
  () => status.value?.tasks.filter((task) => task.status === "failed") ?? [],
);
function time(value: string | null) {
  return value
    ? new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })
    : "—";
}
function relative(seconds: number | null | undefined) {
  if (seconds == null) return "—";
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分钟前`;
  return `${Math.round(seconds / 3600)} 小时前`;
}
function fill(value: NotificationRule) {
  rule.value = value;
  form.value = {
    levels: value.levels.join(", "),
    digest_within_days: value.digest_within_days,
    escalation_workdays: value.escalation_workdays,
    scan_time: value.scan_time,
    include_domain_names: value.include_domain_names,
    login_url: value.login_url,
    admin_recipients: value.admin_recipients.join("\n"),
  };
}
function list(text: string) {
  return text
    .split(/[\s,，;；]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}
async function load() {
  controller?.abort();
  const current = new AbortController();
  controller = current;
  busy.value = true;
  error.value = "";
  try {
    const [rules, state, opsState] = await Promise.all([
      request<{ result: NotificationRule }>(
        "/api/v1/notify/rules",
        current.signal,
      ),
      request<NotifyStatus>("/api/v1/notify/status", current.signal),
      request<OpsStatus>("/api/v1/ops/status", current.signal),
    ]);
    if (!current.signal.aborted) {
      fill(rules.result);
      status.value = state;
      ops.value = opsState;
    }
  } catch (cause) {
    if (!current.signal.aborted)
      error.value = cause instanceof Error ? cause.message : "读取失败";
  } finally {
    if (!current.signal.aborted) busy.value = false;
  }
}
async function save() {
  if (!rule.value) return;
  saving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const result = await mutate<{ result: NotificationRule }>(
      "/api/v1/notify/rules",
      {
        version: rule.value.version,
        levels: list(form.value.levels).map(Number),
        digest_within_days: Number(form.value.digest_within_days),
        escalation_workdays: Number(form.value.escalation_workdays),
        scan_time: form.value.scan_time,
        include_domain_names: form.value.include_domain_names,
        login_url: form.value.login_url.trim(),
        admin_recipients: list(form.value.admin_recipients),
      },
      "PATCH",
    );
    fill(result.result);
    notice.value = "通知规则已保存，下一次扫描起生效。";
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "保存失败";
  } finally {
    saving.value = false;
  }
}
async function act(path: string, success: (task?: NotificationTask) => string) {
  saving.value = true;
  error.value = "";
  notice.value = "";
  try {
    const result = await mutate<{ result?: NotificationTask }>(path);
    notice.value = success(result.result);
    await load();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "操作失败";
  } finally {
    saving.value = false;
  }
}
function scan() {
  void act("/api/v1/notify/scan", () => "已排队扫描，worker 将在下一轮执行。");
}
function test() {
  void act("/api/v1/notify/test", (task) =>
    task?.status === "suppressed"
      ? "通知开关未启用，测试邮件已记录为已抑制。"
      : "测试邮件已加入发送队列。",
  );
}
function retry(task: NotificationTask) {
  void act(`/api/v1/notify/tasks/${task.id}/retry`, () => "已重新排队发送。");
}
onMounted(load);
onBeforeUnmount(() => controller?.abort());
</script>
<template>
  <section aria-labelledby="rules-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">NOTIFICATION RULES</p>
        <h1 id="rules-title">通知规则</h1>
        <p class="subtitle">
          配置到期提醒级别、升级与汇总规则，查看邮件渠道状态。
        </p>
      </div>
      <button class="primary" :disabled="busy" @click="load">刷新状态</button>
    </div>
    <div class="demo-notice">
      <p>
        SMTP 凭据只在 worker
        上由运维配置，页面不接收或回显密码。邮件默认只发送事项数量与登录链接。
      </p>
    </div>
    <p v-if="notice" class="setup-note" role="status">{{ notice }}</p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <section v-if="status" class="business-section" aria-label="渠道状态">
      <h3>邮件渠道状态</h3>
      <p v-if="!status.enabled" class="setup-note">
        通知开关未启用（ENABLE_NOTIFICATIONS=false）。待办与扫描照常运行，邮件记录为已抑制。
      </p>
      <p v-if="!status.channel.configured" class="warning-text">
        尚未配置 SMTP 渠道。请由运维执行配置脚本后重建 worker。
      </p>
      <p
        v-else-if="status.channel.consecutive_failures >= 3"
        class="warning-text"
      >
        渠道连续失败 {{ status.channel.consecutive_failures }} 次：{{
          status.channel.last_error
        }}
      </p>
      <dl>
        <div>
          <dt>最近检查</dt>
          <dd>{{ time(status.channel.checked_at) }}</dd>
        </div>
        <div>
          <dt>最近成功发送</dt>
          <dd>{{ time(status.channel.last_success_at) }}</dd>
        </div>
        <div>
          <dt>最近失败</dt>
          <dd>
            {{ time(status.channel.last_failure_at) }}
            <span v-if="status.channel.last_error">
              · {{ status.channel.last_error }}</span
            >
          </dd>
        </div>
        <div>
          <dt>队列</dt>
          <dd>
            排队 {{ status.counts.queued ?? 0 }} · 已发送
            {{ status.counts.sent ?? 0 }} · 失败
            {{ status.counts.failed ?? 0 }} · 已抑制
            {{ status.counts.suppressed ?? 0 }}
          </dd>
        </div>
        <div>
          <dt>最近扫描</dt>
          <dd>
            <template v-if="status.last_scan"
              >{{ status.last_scan.status_label }} ·
              {{ time(status.last_scan.created_at) }}
              <span v-if="status.last_scan.error" class="warning-text">
                · {{ status.last_scan.error }}</span
              ></template
            ><span v-else>尚未扫描</span>
          </dd>
        </div>
      </dl>
      <div class="business-actions">
        <button class="secondary" :disabled="saving || busy" @click="scan">
          立即扫描
        </button>
        <button class="secondary" :disabled="saving || busy" @click="test">
          发送测试邮件
        </button>
      </div>
    </section>
    <section v-if="ops" class="business-section" aria-label="运行状态">
      <h3>运行状态</h3>
      <dl>
        <div>
          <dt>发布版本</dt>
          <dd>
            {{ ops.release.version || "未标记" }} ·
            {{
              ops.release.commit ? ops.release.commit.slice(0, 12) : "未标记"
            }}
          </dd>
        </div>
        <div>
          <dt>任务进程</dt>
          <dd>
            {{ ops.worker.available ? "运行中" : "无心跳" }} ·
            {{ time(ops.worker.last_seen) }}
          </dd>
        </div>
        <div>
          <dt>数据库备份</dt>
          <dd v-if="!ops.backup.configured">未配置备份状态文件</dd>
          <dd v-else>
            {{ ops.backup.healthy ? "正常" : "异常" }} ·
            {{ relative(ops.backup.age_seconds) }}
            <span v-if="ops.backup.encrypted"> · 已加密</span>
            <span v-if="ops.backup.file"> · {{ ops.backup.file }}</span>
            <span v-if="ops.backup.error" class="warning-text">
              · {{ ops.backup.error }}</span
            >
          </dd>
        </div>
        <div>
          <dt>审计转存</dt>
          <dd>
            目标 {{ ops.audit.sink }} · 待转存 {{ ops.audit.pending }} · 失败
            {{ ops.audit.failed }}
            <span v-if="ops.audit.oldest_pending_seconds != null">
              · 最久 {{ relative(ops.audit.oldest_pending_seconds) }}</span
            >
          </dd>
        </div>
        <div>
          <dt>运行告警</dt>
          <dd v-if="!ops.alerts.length">暂无告警记录</dd>
          <dd v-else>
            <ul class="history-list">
              <li v-for="alert in ops.alerts" :key="alert.key">
                {{ alert.label }}：{{ alert.active ? "告警中" : "已恢复" }} ·
                {{ time(alert.last_attempt_at || alert.since) }}
                <span
                  v-if="alert.active && alert.last_error"
                  class="warning-text"
                >
                  邮件未送达：{{ alert.last_error }}</span
                >
              </li>
            </ul>
          </dd>
        </div>
      </dl>
    </section>
    <form v-if="rule" class="business-form" @submit.prevent="save">
      <h3>提醒规则</h3>
      <label
        >提醒级别（到期前天数，逗号分隔）<input
          v-model="form.levels"
          required
          maxlength="60"
      /></label>
      <label
        >每日汇总窗口（到期前天数）<input
          v-model="form.digest_within_days"
          type="number"
          min="1"
          max="90"
          required
      /></label>
      <label
        >升级工作日（未确认即升级给域名管理员）<input
          v-model="form.escalation_workdays"
          type="number"
          min="1"
          max="30"
          required
      /></label>
      <label
        >扫描时间（北京时间）<input
          v-model="form.scan_time"
          type="time"
          required
      /></label>
      <label class="checkbox-label"
        ><input
          v-model="form.include_domain_names"
          type="checkbox"
        />邮件中包含域名明细（默认只发送数量）</label
      >
      <label
        >登录链接（https，用于邮件）<input
          v-model="form.login_url"
          maxlength="200"
          placeholder="https://域名管理台地址"
      /></label>
      <label
        >管理员收件人（每行一个邮箱，接收升级与汇总）<textarea
          v-model="form.admin_recipients"
          rows="3"
        ></textarea>
      </label>
      <p class="purpose">
        当前版本 {{ rule.version }}，最近由
        {{ rule.updated_by || "系统默认" }} 于
        {{ time(rule.updated_at) }} 更新。
      </p>
      <button class="primary" :disabled="saving">
        {{ saving ? "正在保存…" : "保存规则" }}
      </button>
    </form>
    <section
      v-if="failed.length"
      class="business-section"
      aria-label="失败队列"
    >
      <h3>发送失败</h3>
      <ul class="history-list">
        <li v-for="task in failed" :key="task.id">
          <strong>{{ task.subject }}</strong> · {{ task.kind_label }} ·
          {{ task.recipient_count }} 位收件人
          <p class="warning-text">{{ task.error || "发送失败" }}</p>
          <p class="purpose">
            尝试 {{ task.attempts }} 次 · {{ time(task.created_at) }}
          </p>
          <button class="detail-link" :disabled="saving" @click="retry(task)">
            重试发送
          </button>
        </li>
      </ul>
    </section>
    <div v-if="status" class="inventory">
      <div class="section-heading">
        <div>
          <h2>最近 20 条通知任务</h2>
          <p>不展示正文与收件人地址</p>
        </div>
      </div>
      <div v-if="!status.tasks.length" class="state">
        <strong>尚无通知任务</strong>
        <p>扫描产生新事项后会在这里显示发送记录。</p>
      </div>
      <div
        v-else
        class="table-region"
        tabindex="0"
        aria-label="通知任务表格，可横向滚动"
      >
        <table>
          <caption class="visually-hidden">
            通知任务记录
          </caption>
          <thead>
            <tr>
              <th>主题</th>
              <th>类型</th>
              <th>状态</th>
              <th>收件人数</th>
              <th>时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in status.tasks" :key="task.id">
              <td>{{ task.subject }}</td>
              <td>{{ task.kind_label }}</td>
              <td>
                {{ task.status_label }}
                <p v-if="task.error" class="warning-text">{{ task.error }}</p>
              </td>
              <td>{{ task.recipient_count }}</td>
              <td>
                {{ time(task.created_at) }}
                <p v-if="task.sent_at" class="purpose">
                  发送 {{ time(task.sent_at) }}
                </p>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>
