<script setup>
defineProps({ title: { type: String, default: '' } })
</script>

<template>
  <div class="overlay" @click.self="$emit('close')">
    <div class="modal">
      <h3>{{ title }}</h3>
      <slot />
    </div>
  </div>
</template>
