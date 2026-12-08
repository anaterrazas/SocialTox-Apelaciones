<script setup>
// Detalle de una apelación para el moderador: motivo, comentario original y
// clasificación. Solo lectura: la recomendación y la decisión van en
// RecomendacionAgente y FormularioResolucion (Etapa 4G).
import { computed } from 'vue'
import EstadoApelacion from './EstadoApelacion.vue'
import { describirExpiracion, formatearFecha } from '../utils/apelaciones.js'
import {
  describirRestriccionActual,
  etiquetaDecision,
  formatearPorcentaje,
  probabilidadesOrdenadas,
} from '../utils/moderador.js'

const props = defineProps({
  detalle: { type: Object, default: null },
  cargando: { type: Boolean, default: false },
  error: { type: String, default: '' },
})
const incidente = computed(() => props.detalle?.incidente || null)
const probabilidades = computed(() => probabilidadesOrdenadas(incidente.value?.probabilidades))
// Resuelta por un moderador (APROBADA/RECHAZADA). Las EXPIRADAS no tienen
// decisión humana y nunca se les atribuye una justificación.
const resuelta = computed(() => ['APROBADA', 'RECHAZADA'].includes(props.detalle?.estado))
// EXPIRADA: motivo y fecha real si se conocen (nunca se inventa una fecha).
const expiracion = computed(() => describirExpiracion(props.detalle))
// Restricción vigente AHORA en la sesión del usuario (no la histórica del incidente).
const restriccionActual = computed(() =>
  describirRestriccionActual(props.detalle?.restriccion_actual, props.detalle?.estado, formatearFecha),
)
</script>

<template>
  <section class="content-card detalle-moderador" aria-labelledby="titulo-detalle-moderador">
    <h2 id="titulo-detalle-moderador" class="card-heading">Detalle de la apelación</h2>
    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    <p v-else-if="cargando" class="card-subheading">Cargando detalle…</p>
    <p v-else-if="!detalle" class="empty-state-card">Selecciona una apelación de la lista.</p>

    <template v-if="detalle && !cargando">
      <div class="detalle-cabecera">
        <EstadoApelacion :estado="detalle.estado" />
        <span class="font-mono" :title="detalle.id">{{ detalle.id.slice(0, 8) }}</span>
        <span class="detalle-fecha">Presentada: {{ formatearFecha(detalle.fecha_creacion) }}</span>
      </div>

      <h3 class="policy-heading">Motivo del usuario</h3>
      <blockquote class="result-quote">{{ detalle.motivo }}</blockquote>

      <template v-if="resuelta">
        <h3 class="policy-heading">Resolución</h3>
        <dl class="detalle-datos resolucion-datos">
          <div>
            <dt>Decisión</dt>
            <dd>{{ etiquetaDecision(detalle.estado) }}</dd>
          </div>
          <div>
            <dt>Moderador</dt>
            <dd>{{ detalle.moderador_id || '—' }}</dd>
          </div>
          <div>
            <dt>Fecha de resolución</dt>
            <dd>{{ formatearFecha(detalle.fecha_resolucion) }}</dd>
          </div>
        </dl>
        <p class="detalle-etiqueta">Justificación registrada</p>
        <blockquote v-if="detalle.justificacion" class="result-quote justificacion-registrada">{{
          detalle.justificacion
        }}</blockquote>
        <p v-else class="card-subheading">No consta una justificación registrada.</p>
      </template>
      <template v-else-if="expiracion">
        <h3 class="policy-heading">Expiración</h3>
        <p class="card-subheading">
          Venció sin decisión humana: no hay moderador ni justificación.
          {{ expiracion.motivo }}
        </p>
        <dl class="detalle-datos expiracion-datos">
          <div>
            <dt>Fecha de expiración</dt>
            <dd>{{ expiracion.fechaExpiracion || 'No disponible' }}</dd>
          </div>
          <div v-if="expiracion.fechaRegistro">
            <dt>Registrada como expirada</dt>
            <dd>{{ expiracion.fechaRegistro }}</dd>
          </div>
        </dl>
      </template>

      <template v-if="restriccionActual">
        <h3 class="policy-heading">Restricción actual de la sesión del usuario</h3>
        <p
          class="restriccion-actual"
          :class="restriccionActual.activa ? 'restriccion-actual-activa' : 'restriccion-actual-libre'"
          role="status"
        >
          {{ restriccionActual.texto }}
        </p>
      </template>

      <h3 class="policy-heading">Incidente apelado</h3>
      <p v-if="!incidente || !incidente.disponible" class="card-subheading">
        {{ incidente?.mensaje || 'El incidente no está disponible.' }}
      </p>
      <template v-else>
        <p class="detalle-etiqueta">Comentario original</p>
        <blockquote class="result-quote">{{ incidente.comentario }}</blockquote>
        <dl class="detalle-datos">
          <div>
            <dt>Categoría</dt>
            <dd>{{ incidente.categoria || '—' }}</dd>
          </div>
          <div>
            <dt>Margen</dt>
            <dd>{{ formatearPorcentaje(incidente.margen) }}</dd>
          </div>
          <div>
            <dt>N.º de infracción</dt>
            <dd>{{ incidente.numero_infraccion ?? '—' }}</dd>
          </div>
          <div>
            <dt>Tipo de infracción</dt>
            <dd>{{ incidente.tipo_infraccion || '—' }}</dd>
          </div>
          <div>
            <dt>Fecha del incidente</dt>
            <dd>{{ formatearFecha(incidente.fecha_incidente) }}</dd>
          </div>
          <div>
            <dt>Fin de la sanción original</dt>
            <dd>{{ formatearFecha(incidente.fecha_fin_restriccion) }}</dd>
          </div>
        </dl>
        <p class="detalle-etiqueta">Probabilidades del clasificador original</p>
        <ul class="probabilidades" aria-label="Probabilidades por categoría">
          <li v-for="p in probabilidades" :key="p.categoria">
            <span class="prob-categoria">{{ p.categoria }}</span>
            <span class="prob-barra"
              ><span :style="{ width: `${Math.min(100, Math.max(0, p.valor * 100))}%` }"></span
            ></span>
            <span class="prob-valor">{{ formatearPorcentaje(p.valor) }}</span>
          </li>
        </ul>
      </template>
      <p class="detalle-nota">
        La recomendación del agente es orientativa. La decisión final, con su justificación,
        siempre corresponde al moderador.
      </p>
    </template>
  </section>
</template>

<style scoped>
.restriccion-actual {
  padding: 10px 14px;
  border-radius: 6px;
  font-size: 13px;
}
.restriccion-actual-activa {
  background: #fef2f2;
  border-left: 4px solid #dc2626;
  color: #7f1d1d;
}
.restriccion-actual-libre {
  background: #f0fdf4;
  border-left: 4px solid #16a34a;
  color: #14532d;
}
.detalle-cabecera {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.detalle-fecha,
.detalle-nota {
  font-size: 12px;
  color: #64748b;
}
.detalle-etiqueta {
  font-weight: 700;
  font-size: 13px;
  margin-top: 12px;
}
.detalle-datos {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin: 12px 0;
}
.detalle-datos dt {
  font-size: 11px;
  text-transform: uppercase;
  color: #64748b;
}
.detalle-datos dd {
  margin: 2px 0 0;
  font-weight: 700;
}
.probabilidades {
  list-style: none;
  padding: 0;
  display: grid;
  gap: 6px;
}
.probabilidades li {
  display: grid;
  grid-template-columns: 48px 1fr 80px;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.prob-barra {
  height: 8px;
  background: #e2e8f0;
  border-radius: 4px;
  overflow: hidden;
}
.prob-barra span {
  display: block;
  height: 100%;
  background: #00796b;
}
.prob-valor {
  text-align: right;
  font-family: var(--font-mono);
}
</style>
