<script setup lang="ts">
import { onMounted, ref } from "vue";
import { mutate, request } from "./api";
import type { User } from "./api";
const props = defineProps<{ currentUser: User }>();
const users = ref<User[]>([]);
const projects = ref<{ id: string; name: string }[]>([]);
const error = ref("");
const busy = ref(false);
const projectName = ref("");
const projectMessage = ref("");
async function createProject() {
  busy.value = true;
  error.value = "";
  projectMessage.value = "";
  try {
    await mutate("/api/v1/projects", { name: projectName.value });
    projectMessage.value = "项目已创建，请为人员分配项目访问范围。";
    projectName.value = "";
    await load();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "创建项目失败";
  } finally {
    busy.value = false;
  }
}
const editing = ref<number | null>(null);
const opened = ref(false);
const initial = ref<{ username: string; password: string } | null>(null);
const form = ref({
  username: "",
  display_name: "",
  email: "",
  role: "owner",
  all_projects: false,
  project_ids: [] as string[],
});
const roles = [
  { value: "owner", label: "业务负责人" },
  { value: "domain_admin", label: "域名管理员" },
  { value: "approver", label: "续费审批人" },
  { value: "auditor", label: "审计员" },
];
async function load() {
  error.value = "";
  try {
    const [a, p] = await Promise.all([
      request<{ results: User[] }>("/api/v1/accounts"),
      request<{ results: { id: string; name: string }[] }>("/api/v1/projects"),
    ]);
    users.value = a.results;
    projects.value = p.results;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "加载失败";
  }
}
function open(user?: User) {
  initial.value = null;
  editing.value = user?.id ?? null;
  opened.value = true;
  form.value = {
    username: user?.username ?? "",
    display_name: user?.display_name ?? "",
    email: user?.email ?? "",
    role: user?.role ?? "owner",
    all_projects: user?.all_projects ?? false,
    project_ids: [...(user?.project_ids ?? [])],
  };
}
async function save() {
  busy.value = true;
  error.value = "";
  try {
    const data = {
      display_name: form.value.display_name,
      email: form.value.email.trim(),
      role: form.value.role,
      all_projects: form.value.all_projects,
      project_ids: form.value.project_ids,
      ...(editing.value === null ? { username: form.value.username } : {}),
    };
    const result = await mutate<{ user: User; initial_password?: string }>(
      editing.value === null
        ? "/api/v1/accounts"
        : `/api/v1/accounts/${editing.value}`,
      data,
      editing.value === null ? "POST" : "PATCH",
    );
    opened.value = false;
    if (result.initial_password)
      initial.value = {
        username: result.user.username,
        password: result.initial_password,
      };
    await load();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "保存失败";
  } finally {
    busy.value = false;
  }
}
async function toggle(user: User) {
  if (
    !window.confirm(
      `${user.is_active ? "停用" : "启用"}账号 ${user.username}？现有会话会立即失效。`,
    )
  )
    return;
  busy.value = true;
  try {
    await mutate(
      `/api/v1/accounts/${user.id}`,
      { is_active: !user.is_active },
      "PATCH",
    );
    await load();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "操作失败";
  } finally {
    busy.value = false;
  }
}
function managed(user: User) {
  return (
    user.id !== props.currentUser.id &&
    !["security_admin", "system_admin"].includes(user.role)
  );
}
onMounted(load);
</script>

<template>
  <section aria-labelledby="accounts-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">ACCESS MANAGEMENT</p>
        <h1 id="accounts-title">账号与项目授权</h1>
        <p class="subtitle">每人一个账号，按角色和项目分配访问范围。</p>
      </div>
      <button class="primary" @click="open()">创建账号</button>
    </div>
    <p v-if="error" class="form-error" role="alert">{{ error }}</p>
    <details class="business-section">
      <summary>创建业务项目</summary>
      <form class="business-form" @submit.prevent="createProject">
        <label
          >新项目名称<input
            v-model="projectName"
            required
            maxlength="80" /></label
        ><button class="secondary" :disabled="busy || !projectName.trim()">
          创建项目
        </button>
      </form>
      <p v-if="projectMessage" role="status">{{ projectMessage }}</p>
    </details>
    <div v-if="initial" class="credential-once">
      <strong>账号已创建：{{ initial.username }}</strong>
      <p>
        初始密码仅本次显示，请通过公司受控渠道交付。首次登录须更换初始密码。
      </p>
      <code>{{ initial.password }}</code
      ><button class="secondary" @click="initial = null">
        已保存，隐藏密码
      </button>
    </div>
    <form v-if="opened" class="account-editor" @submit.prevent="save">
      <h2>{{ editing === null ? "创建个人账号" : "调整访问范围" }}</h2>
      <label
        >账号<input
          v-model="form.username"
          :disabled="editing !== null"
          pattern="[A-Za-z0-9._-]{3,80}"
          required /></label
      ><label
        >姓名或显示名称<input
          v-model="form.display_name"
          maxlength="80" /></label
      ><label
        >邮箱（用于到期提醒，可留空）<input
          v-model="form.email"
          type="email"
          maxlength="254" /></label
      ><label
        >角色<select v-model="form.role">
          <option v-for="role in roles" :key="role.value" :value="role.value">
            {{ role.label }}
          </option>
        </select></label
      ><label v-if="form.role === 'domain_admin'" class="checkbox-label"
        ><input
          v-model="form.all_projects"
          type="checkbox"
        />访问全部项目</label
      >
      <fieldset
        v-if="
          ['domain_admin', 'owner', 'approver'].includes(form.role) &&
          !(form.role === 'domain_admin' && form.all_projects)
        "
      >
        <legend>允许访问的项目</legend>
        <label
          v-for="project in projects"
          :key="project.id"
          class="checkbox-label"
          ><input
            v-model="form.project_ids"
            type="checkbox"
            :value="project.id"
          />{{ project.name }}</label
        >
      </fieldset>
      <div class="editor-actions">
        <button class="primary" :disabled="busy">保存授权</button
        ><button type="button" class="secondary" @click="opened = false">
          取消
        </button>
      </div>
      <p class="login-footnote">
        授权变更会使该账号现有会话失效。修改自身或系统／安全管理员需要独立管理流程。
      </p>
    </form>
    <div class="inventory">
      <div class="table-region">
        <table>
          <caption class="visually-hidden">
            账号与权限清单
          </caption>
          <thead>
            <tr>
              <th>账号</th>
              <th>角色</th>
              <th>访问范围</th>
              <th>登录准备</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="user in users" :key="user.id">
              <td>
                <strong>{{ user.display_name }}</strong>
                <p class="purpose">{{ user.username }}</p>
                <p class="purpose">{{ user.email || "未填写邮箱" }}</p>
              </td>
              <td>{{ user.role_label }}</td>
              <td>
                {{
                  user.all_projects
                    ? "全部项目"
                    : `${user.project_ids.length} 个项目`
                }}
              </td>
              <td>
                {{
                  user.must_change_password ? "待首次改密" : "可使用密码登录"
                }}
              </td>
              <td>{{ user.is_active ? "正常" : "已停用" }}</td>
              <td>
                <template v-if="managed(user)"
                  ><button class="detail-link" @click="open(user)">
                    调整授权</button
                  ><button
                    class="detail-link"
                    :disabled="busy"
                    @click="toggle(user)"
                  >
                    {{ user.is_active ? "停用" : "启用" }}
                  </button></template
                ><span v-else class="purpose">独立管理</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>
