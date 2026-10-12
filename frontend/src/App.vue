<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import LoginScreen from "./LoginScreen.vue";
import Workspace from "./Workspace.vue";
import { mutate, request } from "./api";
import type { User } from "./api";
const user = ref<User | null>(null);
const loading = ref(true);
const error = ref("");

async function loadSession() {
  error.value = "";
  try {
    user.value = (
      await request<{ user: User | null }>("/api/v1/auth/session")
    ).user;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "无法连接服务";
  } finally {
    loading.value = false;
  }
}
async function expire() {
  user.value = null;
  await loadSession();
}
async function logout() {
  try {
    await mutate("/api/v1/auth/logout");
    user.value = null;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "退出失败";
  }
}
onMounted(() => {
  window.addEventListener("session-expired", expire);
  void loadSession();
});
onBeforeUnmount(() => window.removeEventListener("session-expired", expire));
</script>
<template>
  <div v-if="loading" class="state" role="status">正在连接工作空间…</div>
  <template v-else
    ><div v-if="error" role="alert" class="form-error">
      {{ error }}
      <button class="secondary" @click="loadSession">重试连接</button>
    </div>
    <Workspace v-if="user" :user="user" @logout="logout" /><LoginScreen
      v-else
      @authenticated="user = $event"
  /></template>
</template>
