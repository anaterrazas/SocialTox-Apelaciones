<script setup>
// Resolución de una apelación vista por el USUARIO (dentro del detalle de
// ApelacionesUsuario). Muestra el texto exacto que registró el moderador,
// sin identificarlo. Nunca inventa una justificación:
//   * PENDIENTE: no se muestra nada (aún no hay decisión).
//   * APROBADA / RECHAZADA: «Justificación del moderador».
//   * EXPIRADA: venció sin decisión humana.
import { computed } from 'vue'

const props = defineProps({
  estado: { type: String, required: true },
  justificacion: { type: String, default: null },
})
const resuelta = computed(() => props.estado === 'APROBADA' || props.estado === 'RECHAZADA')
</script>

<template>
  <div v-if="resuelta" class="resolucion-usuario">
    <p>Justificación del moderador:</p>
    <blockquote v-if="justificacion" class="result-quote justificacion-moderador">{{
      justificacion
    }}</blockquote>
    <p v-else class="resolucion-nota">No consta una justificación registrada para esta decisión.</p>
  </div>
  <p v-else-if="estado === 'EXPIRADA'" class="resolucion-usuario resolucion-nota">
    Esta apelación venció sin decisión humana: la sanción apelada dejó de estar vigente antes de
    que un moderador la revisara, así que no hay justificación del moderador.
  </p>
</template>

<style scoped>
.resolucion-nota {
  font-size: 13px;
  color: #64748b;
}
</style>
