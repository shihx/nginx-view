<script setup>
import Modal from './Modal.vue'
import { confirmState, finish } from '../confirm'
</script>

<template>
  <Modal v-if="confirmState.open" :title="confirmState.title" @close="finish(false)">
    <p class="confirm-msg">{{ confirmState.message }}</p>
    <div class="modal-actions">
      <button class="btn" type="button" @click="finish(false)">取消</button>
      <button class="btn" :class="confirmState.danger ? 'danger' : 'primary'" type="button" @click="finish(true)">
        {{ confirmState.okText }}
      </button>
    </div>
  </Modal>
</template>

<style scoped>
.confirm-msg {
  margin: 4px 0 18px;
  line-height: 1.7;
  color: var(--fg);
  word-break: break-word;
}
</style>
