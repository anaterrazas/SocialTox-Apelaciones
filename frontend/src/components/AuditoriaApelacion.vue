<script setup>
// Auditoría de una apelación: la sugerencia del agente y la decisión humana se
// muestran en bloques separados. Sin datos internos (session_id) ni
// razonamiento privado: solo lo que devuelve GET .../auditoria.
import { computed } from 'vue'
import { formatearFecha } from '../utils/apelaciones.js'
import { etiquetaDecision, etiquetaSugerencia } from '../utils/moderador.js'

const props = defineProps({
  auditoria: { type: Object, default: null },
  cargando: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
defineEmits(['actualizar'])

const recomendaciones = computed(() => props.auditoria?.recomendaciones_ia || [])
const decisiones = computed(() => props.auditoria?.decisiones_humanas || [])

function coincidencia(d) {
  if (d.coincide_con_ia === true) return { texto: 'Coincide con la sugerencia del agente', clase: 'badge-permitido' }
  if (d.coincide_con_ia === false) return { texto: 'Contradice la sugerencia del agente', clase: 'badge-advertencia' }
  return { texto: 'Sin sugerencia de referencia', clase: '' }
}
</script>

<template>
  <section class="content-card auditoria-apelacion" aria-labelledby="titulo-auditoria">
    <div class="aud-cabecera">
      <h2 id="titulo-auditoria" class="card-heading">Auditoría</h2>
      <button class="btn-choose-file" type="button" :disabled="cargando" @click="$emit('actualizar')">
        {{ cargando ? 'Cargando…' : auditoria ? 'Actualizar' : 'Ver auditoría' }}
      </button>
    </div>
    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>

    <template v-if="auditoria">
      <h3 class="policy-heading">Decisión final del moderador</h3>
      <p v-if="!decisiones.length" class="card-subheading">Aún no hay ninguna decisión registrada.</p>
      <article v-for="d in decisiones" :key="d.decision_id" class="aud-bloque aud-humana">
        <p>
          <strong>{{ etiquetaDecision(d.decision) }}</strong> · {{ d.moderador_id }} ·
          {{ formatearFecha(d.fecha) }}
        </p>
        <p class="aud-etiqueta">Justificación humana</p>
        <blockquote class="result-quote">{{ d.justificacion }}</blockquote>
        <span class="decision-badge" :class="coincidencia(d).clase">{{ coincidencia(d).texto }}</span>
        <span v-if="d.decision_sugerida" class="aud-nota">
          (sugerencia citada: {{ etiquetaSugerencia(d.decision_sugerida) }})</span
        >
      </article>

      <h3 class="policy-heading">Recomendaciones del agente (orientativas)</h3>
      <p v-if="!recomendaciones.length" class="card-subheading">El agente no emitió recomendaciones.</p>
      <article v-for="r in recomendaciones" :key="r.recomendacion_id" class="aud-bloque aud-ia">
        <p>
          Sugerencia: <strong>{{ etiquetaSugerencia(r.decision_sugerida) }}</strong> · evidencia
          {{ (r.suficiencia || '—').toLowerCase() }} · {{ formatearFecha(r.fecha) }}
        </p>
        <p class="aud-nota">No es una decisión: la decisión final es siempre del moderador.</p>
      </article>
    </template>
  </section>
</template>

<style scoped>
.aud-cabecera {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.aud-bloque {
  padding: 8px 10px;
  border-radius: 6px;
  margin-bottom: 8px;
  font-size: 13px;
}
.aud-humana {
  border: 1px solid #99f6e4;
  background: #f0fdfa;
}
.aud-ia {
  border: 1px dashed #cbd5e1;
  background: #f8fafc;
}
.aud-etiqueta {
  font-weight: 700;
  font-size: 12px;
  margin: 6px 0 2px;
}
.aud-nota {
  font-size: 12px;
  color: #64748b;
}
</style>
