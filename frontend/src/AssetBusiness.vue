<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  mutate,
  request,
  type BusinessOptions,
  type CloudAsset,
  type User,
} from "./api";
const props = defineProps<{ asset: CloudAsset; user: User }>();
const emit = defineEmits<{ saved: [CloudAsset] }>();
const options = ref<BusinessOptions | null>(null);
const project = ref("");
const owner = ref<number | null>(null);
const purpose = ref("");
const tags = ref("");
const importance = ref("normal");
const notes = ref("");
const busy = ref(false);
const error = ref("");
const message = ref("");
const editing = ref(false);
const applying = ref(false);
const decision = ref("renew");
const reason = ref("");
let submissionKey = crypto.randomUUID();
const manager = computed(() => props.user.role === "domain_admin");
const writer = computed(() => manager.value || props.user.role === "owner");
const people = computed(
  () =>
    options.value?.people.filter(
      (p) => p.all_projects || p.project_ids.includes(project.value),
    ) ?? [],
);
function reset() {
  project.value = props.asset.project_id;
  owner.value = props.asset.responsible_user_id;
  purpose.value = props.asset.purpose;
  tags.value = (props.asset.tags ?? []).join("，");
  importance.value = props.asset.importance;
  notes.value = props.asset.notes;
}
watch(() => props.asset, reset, { immediate: true });
watch([decision, reason], () => {
  submissionKey = crypto.randomUUID();
});
onMounted(async () => {
  if (!writer.value) return;
  try {
    options.value = await request<BusinessOptions>("/api/v1/cloud/options");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "读取项目失败";
  }
});
async function save() {
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    const data = {
      version: props.asset.business_version,
      purpose: purpose.value,
      notes: notes.value,
      ...(manager.value
        ? {
            project_id: project.value,
            responsible_user_id: owner.value,
            tags: tags.value
              .split(/[,，]/)
              .map((t) => t.trim())
              .filter(Boolean),
            importance: importance.value,
          }
        : {}),
    };
    const result = await mutate<{ result: CloudAsset }>(
      `/api/v1/cloud/assets/${props.asset.id}/business`,
      data,
      "PATCH",
    );
    emit("saved", result.result);
    editing.value = false;
    message.value = "业务信息已保存。";
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "保存失败";
  } finally {
    busy.value = false;
  }
}
async function submit() {
  busy.value = true;
  error.value = "";
  message.value = "";
  try {
    await mutate(`/api/v1/cloud/assets/${props.asset.id}/renewals`, {
      submission_key: submissionKey,
      decision: decision.value,
      reason: reason.value,
      baseline_expires_on: props.asset.expires_on,
    });
    message.value = "申请已提交，请在续费工作台查看审批进度。";
    applying.value = false;
    reason.value = "";
    submissionKey = crypto.randomUUID();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "提交失败";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="business-section" aria-label="业务信息与续费申请">
    <h3>业务信息</h3>
    <p>用途：{{ asset.purpose || "待填写" }}</p>
    <p>
      重要程度：{{
        { critical: "关键", normal: "普通", reserve: "品牌保护" }[
          asset.importance
        ] || "普通"
      }}
      · 标签：{{ asset.tags?.join("、") || "未设置" }}
    </p>
    <p class="plain-note">备注：{{ asset.notes || "无" }}</p>
    <p
      v-if="asset.responsible_user_id && !asset.responsible_valid"
      class="warning-text"
    >
      负责人已停用或不再具备项目权限，请安排交接。
    </p>
    <p v-else-if="!asset.responsible_user_id" class="warning-text">
      尚未关联人员账号，请域名管理员分配负责人。
    </p>
    <div v-if="writer" class="business-actions">
      <button
        class="secondary"
        :disabled="busy"
        @click="
          reset();
          editing = !editing;
        "
      >
        {{ editing ? "收起编辑" : "编辑业务信息" }}
      </button>
      <button
        class="primary"
        :disabled="busy || !asset.expires_on"
        @click="applying = !applying"
      >
        发起续费／放弃申请
      </button>
    </div>
    <p v-if="writer && !asset.expires_on" class="purpose">
      先核实云侧到期日期，再发起申请。
    </p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <form v-if="editing" class="business-form" @submit.prevent="save">
      <template v-if="manager">
        <label
          >所属项目<select v-model="project" required @change="owner = null">
            <option v-for="p in options?.projects" :key="p.id" :value="p.id">
              {{ p.name }}
            </option>
          </select></label
        >
        <label
          >负责人<select v-model="owner">
            <option :value="null">待分配</option>
            <option v-for="p in people" :key="p.id" :value="p.id">
              {{ p.name }}
            </option>
          </select></label
        >
        <label
          >重要程度<select v-model="importance">
            <option value="normal">普通</option>
            <option value="critical">关键</option>
            <option value="reserve">品牌保护</option>
          </select></label
        >
        <label
          >标签（逗号分隔，最多 10 个）<input v-model="tags" maxlength="329"
        /></label>
      </template>
      <label>业务用途<input v-model="purpose" maxlength="240" /></label>
      <label
        >备注<textarea v-model="notes" maxlength="2000" rows="3"></textarea>
      </label>
      <button class="primary" :disabled="busy || !options">
        {{ busy ? "正在保存…" : "保存业务信息" }}
      </button>
    </form>
    <form v-if="applying" class="business-form" @submit.prevent="submit">
      <h3>提交业务决定</h3>
      <p>
        当前到期日期：{{ asset.expires_on }}。申请需要另一位获授权的审批人处理。
      </p>
      <p v-if="asset.stale || asset.missing_since" class="warning-text">
        云侧信息过期或本次未见，请先核实。申请仍可保留待处理事项。
      </p>
      <label
        >申请类型<select v-model="decision">
          <option value="renew">续费</option>
          <option value="abandon">放弃续费</option>
        </select></label
      >
      <p v-if="decision === 'abandon' && asset.auto_renew" class="warning-text">
        云端自动续费仍开启。批准放弃不会自动关闭它。
      </p>
      <label
        >申请理由<textarea
          v-model="reason"
          required
          maxlength="1000"
          rows="3"
        ></textarea>
      </label>
      <button class="primary" :disabled="busy || !reason.trim()">
        提交申请
      </button>
    </form>
  </section>
</template>
