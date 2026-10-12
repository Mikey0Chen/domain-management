<script setup lang="ts">
import { computed, ref } from "vue";
import { mutate, request, type BusinessOptions, type CloudAsset } from "./api";
const props = defineProps<{ assets: CloudAsset[] }>();
const emit = defineEmits<{ completed: [] }>();
const dialog = ref<HTMLDialogElement | null>(null);
const options = ref<BusinessOptions | null>(null);
const snapshot = ref<CloudAsset[]>([]);
const mode = ref("tags");
const owner = ref<number | null>(null);
const tags = ref("");
const confirm = ref(false);
const busy = ref(false);
const error = ref("");
const results = ref<{ id: string; status: string; error?: string }[] | null>(
  null,
);
const people = computed(
  () =>
    options.value?.people.filter((p) =>
      snapshot.value.every(
        (a) => p.all_projects || p.project_ids.includes(a.project_id),
      ),
    ) ?? [],
);
async function open() {
  snapshot.value = [...props.assets];
  confirm.value = false;
  results.value = null;
  error.value = "";
  dialog.value?.showModal();
  try {
    options.value = await request<BusinessOptions>("/api/v1/cloud/options");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "读取人员失败";
  }
}
async function submit() {
  busy.value = true;
  error.value = "";
  try {
    const result = await mutate<{ results: typeof results.value }>(
      "/api/v1/cloud/assets/batch",
      {
        items: snapshot.value.map((a) => ({
          id: a.id,
          version: a.business_version,
        })),
        ...(mode.value === "tags"
          ? {
              tags: tags.value
                .split(/[,，]/)
                .map((t) => t.trim())
                .filter(Boolean),
            }
          : { responsible_user_id: owner.value }),
      },
    );
    results.value = result.results;
    emit("completed");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "批量操作失败";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <button class="secondary" :disabled="!assets.length" @click="open">
    批量维护（{{ assets.length }}）
  </button>
  <dialog
    ref="dialog"
    aria-labelledby="batch-title"
    @cancel="busy && $event.preventDefault()"
  >
    <div class="dialog-heading">
      <h2 id="batch-title">批量维护</h2>
      <button
        class="close-button"
        aria-label="关闭批量维护"
        :disabled="busy"
        @click="dialog?.close()"
      >
        ×
      </button>
    </div>
    <p>
      选中
      {{ snapshot.length }}
      个域名。操作将替换其对应字段；每项单独校验权限和版本。
    </p>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <ul v-if="results" aria-label="批量操作结果">
      <li v-for="r in results" :key="r.id">
        {{ snapshot.find((a) => a.id === r.id)?.name }}：{{
          r.status === "success" ? "已保存" : r.error
        }}
      </li>
    </ul>
    <form v-else class="business-form" @submit.prevent="submit">
      <label
        >修改内容<select v-model="mode" @change="confirm = false">
          <option value="tags">替换标签</option>
          <option value="owner">分配负责人</option>
        </select></label
      >
      <label v-if="mode === 'tags'"
        >标签（留空将清除）<input
          v-model="tags"
          maxlength="329"
          @input="confirm = false"
      /></label>
      <label v-else
        >负责人<select v-model="owner" @change="confirm = false">
          <option :value="null">清除负责人</option>
          <option v-for="p in people" :key="p.id" :value="p.id">
            {{ p.name }}
          </option>
        </select></label
      >
      <label class="checkbox-label"
        ><input v-model="confirm" type="checkbox" required />确认对这
        {{ snapshot.length }} 个域名执行以上变更</label
      >
      <button class="primary" :disabled="busy || !confirm || !options">
        确认批量保存
      </button>
    </form>
  </dialog>
</template>
