<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { confirmDialog } from '../confirm'

const emit = defineEmits(['notify'])
const certs = ref([])
const busy = ref(false)
const form = reactive({ domain: '', cert_pem: '', key_pem: '' })

async function load() {
  try {
    certs.value = await api.certs()
  } catch (e) {
    emit('notify', '加载证书失败：' + e.message)
  }
}

async function pickFile(e, key) {
  const file = e.target.files?.[0]
  if (!file) return
  form[key] = await file.text()
}

async function upload() {
  if (!form.cert_pem.trim() || !form.key_pem.trim()) {
    return emit('notify', '证书和私钥都要填')
  }
  busy.value = true
  try {
    const body = { cert_pem: form.cert_pem, key_pem: form.key_pem }
    if (form.domain.trim()) body.domain = form.domain.trim()
    const row = await api.uploadCert(body)
    form.cert_pem = ''
    form.key_pem = ''
    form.domain = ''
    await load()
    emit('notify', `证书已导入：${row.domain}（${row.days_left} 天后到期）`)
  } catch (e) {
    emit('notify', '导入失败：' + e.message)
  } finally {
    busy.value = false
  }
}

async function remove(c) {
  if (!(await confirmDialog(`删除证书 ${c.domain}？使用它的站点会退回自签证书。`, { title: '删除证书', okText: '删除' }))) return
  busy.value = true
  api
    .deleteCert(c.id)
    .then(load)
    .then(() => emit('notify', '证书已删除'))
    .catch((e) => emit('notify', '删除失败：' + e.message))
    .finally(() => (busy.value = false))
}

function barColor(days) {
  if (days === null) return 'var(--muted)'
  if (days < 7) return 'var(--err)'
  if (days < 30) return 'var(--warn)'
  return 'var(--ok)'
}

function pct(days) {
  if (days === null) return 0
  return Math.max(2, Math.min(100, (days / 365) * 100))
}

function shortDate(s) {
  if (!s) return '—'
  return s.slice(0, 10)
}

onMounted(load)
</script>

<template>
  <div class="grid c2" style="align-items: start">
    <div class="card">
      <div class="card-head">
        <h3>导入证书</h3>
        <span class="hint">PEM 格式，前端自动按 SNI 匹配域名</span>
      </div>
      <div class="field">
        <label>域名（可留空，自动从证书 SAN/CN 取）</label>
        <input v-model="form.domain" class="input mono" placeholder="example.com" />
      </div>
      <div class="field">
        <label>证书链（fullchain.pem）</label>
        <input type="file" accept=".pem,.crt,.cer,.txt" class="input" style="padding: 6px" @change="pickFile($event, 'cert_pem')" />
        <textarea v-model="form.cert_pem" class="input" placeholder="-----BEGIN CERTIFICATE-----" spellcheck="false"></textarea>
      </div>
      <div class="field">
        <label>私钥（privkey.pem）</label>
        <input type="file" accept=".pem,.key,.txt" class="input" style="padding: 6px" @change="pickFile($event, 'key_pem')" />
        <textarea v-model="form.key_pem" class="input" placeholder="-----BEGIN PRIVATE KEY-----" spellcheck="false"></textarea>
      </div>
      <div style="display: flex; justify-content: space-between; align-items: center">
        <span class="hint-line" style="margin: 0">上传后会校验证书与私钥是否配对。</span>
        <button class="btn primary" :disabled="busy" @click="upload">导入</button>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>已安装证书</h3>
        <span class="hint">{{ certs.length }} 张</span>
      </div>
      <div v-if="certs.length" class="tbl-wrap">
        <table class="tbl">
          <thead>
            <tr>
              <th>域名</th>
              <th>覆盖</th>
              <th>到期</th>
              <th style="width: 130px">剩余</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="c in certs" :key="c.id">
              <td class="mono">{{ c.domain }}</td>
              <td class="dim mono" style="font-size: 11.5px; max-width: 190px; white-space: normal">
                {{ (c.domains || []).join(', ') }}
              </td>
              <td class="num dim">{{ shortDate(c.not_after) }}</td>
              <td>
                <div class="bar-track" style="margin-bottom: 4px">
                  <div class="bar-fill" :style="{ width: pct(c.days_left) + '%', background: barColor(c.days_left) }"></div>
                </div>
                <span class="mono" style="font-size: 11.5px; color: barColor(c.days_left)">
                  {{ c.days_left === null ? '未知' : c.days_left + ' 天' }}
                </span>
              </td>
              <td style="text-align: right">
                <button class="btn sm danger" :disabled="busy" @click="remove(c)">删除</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">
        还没有证书。TLS 站点未匹配到证书时会用运行时自签兜底，浏览器会报警。
      </div>
    </div>
  </div>
</template>
