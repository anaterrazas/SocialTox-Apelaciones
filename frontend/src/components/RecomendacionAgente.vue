<script setup>
// Recomendación del agente (orientativa). Separa lo VERIFICADO por el
// servidor de lo INFERIDO por el modelo y de lo NO VERIFICABLE.
// Todo el texto se muestra escapado (interpolación), nunca como HTML.
import { computed } from 'vue'
import { formatearFecha } from '../utils/apelaciones.js'
import {
  ETIQUETA_SUFICIENCIA,
  etiquetaSugerencia,
  formatearValorEvidencia,
} from '../utils/moderador.js'

const props = defineProps({
  recomendacion: { type: Object, default: null },
  cargando: { type: Boolean, default: false },
  error: { type: String, default: '' },
  sinRecomendacion: { type: Boolean, default: false },
  puedeSolicitar: { type: Boolean, default: true },
})
defineEmits(['solicitar'])

const r = computed(() => props.recomendacion)
const suficiencia = computed(
  () => ETIQUETA_SUFICIENCIA[r.value?.suficiencia] || { texto: r.value?.suficiencia || '—', clase: '' },
)
const evidencias = computed(() => (Array.isArray(r.value?.evidencias) ? r.value.evidencias : []))
const limitaciones = computed(() => (Array.isArray(r.value?.limitaciones) ? r.value.limitaciones : []))
const noVerificables = computed(() => {
  const n = Number(r.value?.evidencias_no_verificables)
  return Number.isInteger(n) && n > 0 ? n : 0
})
const origen = computed(() =>
  [r.value?.proveedor, r.value?.modelo].filter((x) => typeof x === 'string' && x).join(' · '),
)
</script>

<template>
  <section class="content-card recomendacion-agente" aria-labelledby="titulo-recomendacion">
    <div class="rec-cabecera">
      <h2 id="titulo-recomendacion" class="card-heading">Recomendación del agente</h2>
      <button
        v-if="puedeSolicitar"
        class="btn-choose-file"
        type="button"
        :disabled="cargando"
        @click="$emit('solicitar')"
      >
        {{ cargando ? 'Analizando…' : r ? 'Actualizar recomendación' : 'Solicitar recomendación' }}
      </button>
    </div>
    <p class="rec-aviso">
      Orientativa: el agente solo recomienda. La decisión y su justificación son del moderador.
    </p>

    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    <p v-if="cargando" class="card-subheading" role="status">
      El agente está analizando la apelación. Puede tardar unos segundos…
    </p>
    <p v-else-if="!r && sinRecomendacion && !error" class="empty-state-card">
      Todavía no hay recomendación para esta apelación. Puedes solicitarla o resolver manualmente.
    </p>

    <template v-if="r && !cargando">
      <div class="rec-resumen">
        <span class="decision-badge" :class="suficiencia.clase">{{ suficiencia.texto }}</span>
        <span class="rec-sugerencia">
          Sugerencia: <strong>{{ etiquetaSugerencia(r.decision_sugerida) }}</strong>
        </span>
      </div>
      <p v-if="!r.decision_sugerida" class="rec-nota">
        Con la evidencia disponible el agente no respalda ninguna decisión. Revisa el caso y decide
        manualmente.
      </p>

      <h3 class="policy-heading">Justificación sugerida <span class="rec-tipo inferencia">Inferencia del modelo · no verificada</span></h3>
      <blockquote v-if="r.justificacion_sugerida" class="result-quote rec-inferencia">{{ r.justificacion_sugerida }}</blockquote>
      <p v-else class="card-subheading">El agente no aportó justificación.</p>

      <h3 class="policy-heading">Evidencias verificadas <span class="rec-tipo verificada">Comprobadas por el servidor</span></h3>
      <ul v-if="evidencias.length" class="rec-evidencias" aria-label="Evidencias verificadas">
        <li v-for="(e, i) in evidencias" :key="i">
          <span class="font-mono">{{ e.herramienta }} · {{ e.campo }}</span>
          <span class="rec-valor">{{ formatearValorEvidencia(e.valor) }}</span>
        </li>
      </ul>
      <p v-else class="card-subheading">No hay evidencias verificadas.</p>

      <p class="rec-no-verificables">
        Citas descartadas por no verificables: <strong>{{ noVerificables }}</strong>
        <span class="rec-nota"> (texto del usuario que el servidor no pudo comprobar; no cuenta como evidencia)</span>
      </p>

      <h3 class="policy-heading">Limitaciones y advertencias</h3>
      <ul v-if="limitaciones.length" class="rec-limitaciones">
        <li v-for="(l, i) in limitaciones" :key="i">{{ l }}</li>
      </ul>
      <p v-else class="card-subheading">El análisis no declaró limitaciones.</p>

      <p class="rec-pie">
        <span v-if="origen">Origen: {{ origen }} · </span>{{ formatearFecha(r.fecha) }}
        <span v-if="r.desde_cache"> · resultado reutilizado (sin nueva consulta al modelo)</span>
      </p>
    </template>
  </section>
</template>

<style scoped>
.rec-cabecera,
.rec-resumen {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.rec-resumen {
  justify-content: flex-start;
  margin: 8px 0;
}
.rec-aviso,
.rec-nota,
.rec-pie {
  font-size: 12px;
  color: #64748b;
}
.rec-tipo {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: 4px;
  margin-left: 6px;
  text-transform: none;
}
.rec-tipo.inferencia {
  background: #fef3c7;
  color: #92400e;
}
.rec-tipo.verificada {
  background: #dcfce7;
  color: #166534;
}
.rec-inferencia {
  border-left-style: dashed;
  font-style: italic;
}
.rec-evidencias {
  list-style: none;
  padding: 0;
  display: grid;
  gap: 6px;
}
.rec-evidencias li {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 8px;
  border-left: 3px solid #16a34a;
  background: #f0fdf4;
  font-size: 13px;
}
.rec-valor {
  font-weight: 700;
  word-break: break-word;
}
.rec-limitaciones {
  font-size: 13px;
  padding-left: 18px;
}
.rec-no-verificables {
  font-size: 13px;
  margin-top: 10px;
}
</style>
