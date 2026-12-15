const BASE = ''

export class AuthError extends Error {
  constructor(msg) {
    super(msg || '未登录或会话已过期')
    this.name = 'AuthError'
  }
}

async function req(method, path, body) {
  const res = await fetch(BASE + path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'same-origin'
  })
  if (res.status === 204) return null
  const text = await res.text()
  let data = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!res.ok) {
    let msg = data && data.detail !== undefined ? data.detail : res.status
    if (typeof msg !== 'string') msg = JSON.stringify(msg)
    if (res.status === 401) throw new AuthError(msg)
    throw new Error(msg)
  }
  return data
}

function qs(params) {
  const p = new URLSearchParams()
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== '' && v !== null && v !== undefined) p.set(k, v)
  })
  const s = p.toString()
  return s ? '?' + s : ''
}

export const api = {
  // 登录相关
  me: () => req('GET', '/api/auth/me'),
  login: (b) => req('POST', '/api/auth/login', b),
  setup: (b) => req('POST', '/api/auth/setup', b),
  logout: () => req('POST', '/api/auth/logout'),
  changePassword: (b) => req('POST', '/api/auth/password', b),

  status: () => req('GET', '/api/status'),
  metrics: () => req('GET', '/api/metrics'),
  series: (minutes = 60) => req('GET', `/api/metrics/series?minutes=${minutes}`),
  balancer: () => req('GET', '/api/balancer'),
  kinds: () => req('GET', '/api/kinds'),
  overview: (minutes = 30) => req('GET', `/api/overview?minutes=${minutes}`),

  sites: () => req('GET', '/api/sites'),
  createSite: (b) => req('POST', '/api/sites', b),
  updateSite: (id, b) => req('PATCH', `/api/sites/${id}`, b),
  deleteSite: (id) => req('DELETE', `/api/sites/${id}`),
  createRoute: (siteId, b) => req('POST', `/api/sites/${siteId}/routes`, b),
  updateRoute: (id, b) => req('PATCH', `/api/routes/${id}`, b),
  deleteRoute: (id) => req('DELETE', `/api/routes/${id}`),

  certs: () => req('GET', '/api/certs'),
  uploadCert: (b) => req('POST', '/api/certs', b),
  deleteCert: (id) => req('DELETE', `/api/certs/${id}`),

  logs: (filters) => req('GET', '/api/logs' + qs(filters)),
  clearLogs: () => req('DELETE', '/api/logs'),
  settings: () => req('GET', '/api/settings'),
  saveSettings: (b) => req('PATCH', '/api/settings', b)
}
