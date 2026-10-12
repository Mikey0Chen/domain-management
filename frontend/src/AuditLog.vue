<script setup lang="ts">
import { onMounted, ref } from "vue";
import { request } from "./api";
interface Event {
  id: string;
  occurred_at: string;
  actor: string;
  role: string;
  action: string;
  object_id: string;
  outcome: string;
  request_id: string | null;
}
const events = ref<Event[]>([]);
const error = ref("");
async function load() {
  try {
    error.value = "";
    events.value = (
      await request<{ results: Event[] }>("/api/v1/audit")
    ).results;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : "读取失败";
  }
}
onMounted(load);
</script>
<template>
  <section aria-labelledby="audit-title">
    <div class="page-heading">
      <div>
        <p class="eyebrow">AUDIT TRAIL</p>
        <h1 id="audit-title">操作审计</h1>
        <p class="subtitle">
          最近 100 条事件 · 当前为数据库审计记录，独立留存平台待接入。
        </p>
      </div>
      <button class="primary" @click="load">刷新记录</button>
    </div>
    <p v-if="error" role="alert" class="form-error">{{ error }}</p>
    <div class="inventory">
      <div class="table-region">
        <table>
          <caption class="visually-hidden">
            审计事件
          </caption>
          <thead>
            <tr>
              <th>时间</th>
              <th>执行人</th>
              <th>动作</th>
              <th>结果</th>
              <th>关联请求</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="event in events" :key="event.id">
              <td>
                {{
                  new Date(event.occurred_at).toLocaleString("zh-CN", {
                    timeZone: "Asia/Shanghai",
                  })
                }}
              </td>
              <td>{{ event.actor }}</td>
              <td>{{ event.action }}</td>
              <td>{{ event.outcome === "success" ? "成功" : "拒绝" }}</td>
              <td>{{ event.request_id || "—" }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>
