<script setup>
import { computed } from 'vue'

const props = defineProps({
  data: { type: Array, default: () => [] },
  color: { type: String, default: 'var(--accent)' },
  height: { type: Number, default: 140 }
})

const W = 720
const gid = 'grad' + Math.random().toString(36).slice(2, 8)

const points = computed(() => {
  const d = props.data
  if (!d || !d.length) return []
  const max = Math.max(1, ...d)
  const step = d.length > 1 ? W / (d.length - 1) : W
  const h = props.height - 14
  return d.map((v, i) => [i * step, props.height - 8 - (v / max) * h])
})

const line = computed(() =>
  points.value.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ')
)

const area = computed(() =>
  line.value ? `${line.value} L ${W} ${props.height} L 0 ${props.height} Z` : ''
)
</script>

<template>
  <svg class="chart" :viewBox="`0 0 ${W} ${height}`" preserveAspectRatio="none">
    <defs>
      <linearGradient :id="gid" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" :style="{ stopColor: color }" stop-opacity="0.32" />
        <stop offset="100%" :style="{ stopColor: color }" stop-opacity="0" />
      </linearGradient>
    </defs>
    <g class="chart-grid">
      <line v-for="n in 4" :key="n" x1="0" :y1="(height / 4) * n" :x2="W" :y2="(height / 4) * n" />
    </g>
    <path :d="area" :fill="`url(#${gid})`" />
    <path :d="line" :style="{ stroke: color }" fill="none" stroke-width="1.6" stroke-linejoin="round" />
  </svg>
</template>

