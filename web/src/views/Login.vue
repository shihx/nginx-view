<script setup>
import { computed, reactive, ref } from 'vue'
import { api } from '../api'

const props = defineProps({
  info: { type: Object, default: null }
})
const emit = defineEmits(['done'])

const setupMode = computed(() => !!props.info?.setup_required)
const loopback = computed(() => !!props.info?.loopback)
const needToken = computed(() => setupMode.value && !loopback.value)

const form = reactive({ username: 'admin', password: '', confirm: '', token: '' })
const err = ref('')
const busy = ref(false)

async function submit() {
  err.value = ''
  if (!form.password) {
    err.value = '请填写密码'
    return
  }
  if (setupMode.value) {
    if (form.password.length < 8) {
      err.value = '密码至少 8 位'
      return
    }
    if (form.password !== form.confirm) {
      err.value = '两次输入的密码不一致'
      return
    }
  }
  busy.value = true
  try {
    if (setupMode.value) {
      await api.setup({
        username: form.username || 'admin',
        password: form.password,
        token: form.token || null
      })
    } else {
      await api.login({ username: form.username, password: form.password })
    }
    emit('done')
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <div class="login-card">
      <div class="login-brand">
        <span class="dot"></span>
        <span>nginx<span class="accent">-view</span></span>
      </div>

      <h2>{{ setupMode ? '创建管理员' : '登录控制台' }}</h2>
      <p class="login-sub">
        {{
          setupMode
            ? '第一次使用，设置一个管理员账号；之后所有配置都需要登录。'
            : '配置了反向代理的这台机器，登录后才能改站点。'
        }}
      </p>

      <form class="login-form" @submit.prevent="submit">
        <div class="field">
          <label>用户名</label>
          <input v-model.trim="form.username" class="input" autocomplete="username" :disabled="busy" />
        </div>
        <div class="field">
          <label>密码</label>
          <input
            v-model="form.password"
            class="input"
            type="password"
            :autocomplete="setupMode ? 'new-password' : 'current-password'"
            :placeholder="setupMode ? '至少 8 位，建议字母+数字' : ''"
            :disabled="busy"
          />
        </div>
        <div v-if="setupMode" class="field">
          <label>确认密码</label>
          <input v-model="form.confirm" class="input" type="password" autocomplete="new-password" :disabled="busy" />
        </div>
        <div v-if="needToken" class="field">
          <label>初始化令牌</label>
          <input v-model.trim="form.token" class="input mono" placeholder="启动日志里的 setup token" :disabled="busy" />
          <span class="tip">
            控制台不在本机监听，远程创建管理员需要启动日志里打印的 token；
            也可以在环境变量里设 <code>NGINXVIEW_ADMIN_PASSWORD</code> 预设密码。
          </span>
        </div>

        <p v-if="err" class="login-err">{{ err }}</p>

        <button class="btn primary login-submit" type="submit" :disabled="busy">
          {{ busy ? '处理中…' : setupMode ? '创建并进入' : '登录' }}
        </button>
      </form>

      <div class="login-foot">
        <span>控制台 {{ info?.admin || '—' }}</span>
        <span>来源 {{ info?.client_ip || '—' }}</span>
        <span v-if="info?.auth_enabled === false" class="warn">鉴权已关闭</span>
      </div>
    </div>
  </div>
</template>
