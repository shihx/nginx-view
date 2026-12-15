import { reactive } from 'vue'

// 全局确认框：不用 window.confirm，避免浏览器原生弹窗阻塞页面
export const confirmState = reactive({
  open: false,
  title: '确认操作',
  message: '',
  okText: '确定',
  danger: true,
  resolve: null
})

export function confirmDialog(message, opts = {}) {
  if (confirmState.open) finish(false)
  confirmState.message = message
  confirmState.title = opts.title || '确认操作'
  confirmState.okText = opts.okText || '确定'
  confirmState.danger = opts.danger !== false
  confirmState.open = true
  return new Promise((resolve) => {
    confirmState.resolve = resolve
  })
}

export function finish(ok) {
  const resolve = confirmState.resolve
  confirmState.open = false
  confirmState.resolve = null
  if (resolve) resolve(!!ok)
}
