<script setup>
import { computed } from 'vue'
import { infoEstado } from '../utils/apelaciones.js'

const props = defineProps({ estado: { type: String, required: true } })
const info = computed(() => infoEstado(props.estado))
</script>
<template>
  <span class="decision-badge estado-apelacion" :class="info.clase" :title="info.descripcion">{{
    info.etiqueta
  }}</span>
</template>
<style scoped>
.estado-apelacion {
  margin-bottom: 0;
  text-transform: uppercase;
}
</style>
