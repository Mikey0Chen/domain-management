<script setup lang="ts">
import { ref } from "vue";
import { mutate, type User } from "./api";
const emit = defineEmits<{ authenticated: [user: User] }>();
const username = ref("");
const password = ref("");
const newPassword = ref("");
const confirmPassword = ref("");
const mustChange = ref(false);
const error = ref("");
const busy = ref(false);
async function start() {
  error.value = "";
  busy.value = true;
  try {
    const result = await mutate<{
      user?: User;
      password_change_required?: boolean;
    }>("/api/v1/auth/login", {
      username: username.value,
      password: password.value,
    });
    password.value = "";
    if (result.user) emit("authenticated", result.user);
    else mustChange.value = !!result.password_change_required;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "登录失败";
  } finally {
    busy.value = false;
  }
}
async function changePassword() {
  error.value = "";
  if (newPassword.value !== confirmPassword.value) {
    error.value = "两次输入的新密码不一致。";
    return;
  }
  busy.value = true;
  try {
    const result = await mutate<{ user: User }>(
      "/api/v1/auth/password/initial",
      { new_password: newPassword.value },
    );
    newPassword.value = "";
    confirmPassword.value = "";
    emit("authenticated", result.user);
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "修改密码失败";
  } finally {
    busy.value = false;
  }
}
function back() {
  mustChange.value = false;
  password.value = "";
  newPassword.value = "";
  confirmPassword.value = "";
  error.value = "";
}
</script>
<template>
  <main class="login-shell">
    <section class="login-intro">
      <div class="brand">
        <span class="brand-mark">域</span
        ><span>域名管理台<small>企业资产管理</small></span>
      </div>
      <div>
        <p class="eyebrow">YOUR DOMAINS, ACCOUNTED FOR.</p>
        <h1>每一个域名，<br />都有清晰的归属。</h1>
        <p>统一管理资产，及时安排续费，<br />让每一次操作有据可查。</p>
      </div>
      <small>开发预览 · 请使用个人账号登录</small>
    </section>
    <section class="login-panel" aria-labelledby="login-title">
      <div class="login-card">
        <p class="eyebrow">SECURE WORKSPACE</p>
        <h2 id="login-title">
          {{ mustChange ? "设置个人密码" : "登录工作空间" }}
        </h2>
        <p class="login-subtitle">
          {{
            mustChange
              ? "首次登录请更换初始密码，至少 12 个字符。"
              : "使用个人账号和密码登录域名管理台。"
          }}
        </p>
        <p v-if="error" role="alert" class="form-error">{{ error }}</p>
        <form v-if="!mustChange" class="auth-form" @submit.prevent="start">
          <label
            >账号<input
              v-model="username"
              name="username"
              autocomplete="username"
              required
              maxlength="80"
          /></label>
          <label
            >密码<input
              v-model="password"
              name="password"
              type="password"
              autocomplete="current-password"
              required
              maxlength="256"
          /></label>
          <button class="primary" :disabled="busy">
            {{ busy ? "正在登录…" : "登录" }}
          </button>
        </form>
        <form v-else class="auth-form" @submit.prevent="changePassword">
          <label
            >新密码<input
              v-model="newPassword"
              type="password"
              autocomplete="new-password"
              minlength="12"
              maxlength="256"
              required
          /></label>
          <label
            >确认新密码<input
              v-model="confirmPassword"
              type="password"
              autocomplete="new-password"
              minlength="12"
              maxlength="256"
              required
          /></label>
          <button class="primary" :disabled="busy">
            {{ busy ? "正在保存…" : "设置密码并登录" }}
          </button>
          <button
            type="button"
            class="secondary"
            :disabled="busy"
            @click="back"
          >
            返回账号登录
          </button>
        </form>
        <p class="login-footnote">
          没有账号或忘记密码，请联系管理员。<br />账号由管理员分配，不开放自行注册。
        </p>
      </div>
    </section>
  </main>
</template>
