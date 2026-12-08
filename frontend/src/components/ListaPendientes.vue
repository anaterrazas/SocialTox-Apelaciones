<script setup>
// Lista del moderador con dos pestañas: «Pendientes» e «Historial»
// (APROBADAS, RECHAZADAS y EXPIRADAS). El mismo componente muestra ambas
// listas. En el historial, una APROBADA o RECHAZADA indica su fecha de
// resolución; una EXPIRADA indica cuándo expiró (si se conoce), nunca
// «Resuelta», porque no hubo decisión humana.
import { computed } from 'vue'
import EstadoApelacion from './EstadoApelacion.vue'
import { describirExpiracion, formatearFecha } from '../utils/apelaciones.js'

const props = defineProps({
  apelaciones: { type: Array, default: () => [] },
  seleccionadaId: { type: String, default: null },
  cargando: { type: Boolean, default: false },
  cargadas: { type: Boolean, default: false },
  error: { type: String, default: '' },
  pestana: { type: String, default: 'pendientes' },
})
defineEmits(['seleccionar', 'actualizar', 'cambiar-pestana'])

const PESTANAS = [
  { id: 'pendientes', etiqueta: 'Pendientes' },
  { id: 'resueltas', etiqueta: 'Historial' },
]
const resueltas = computed(() => props.pestana === 'resueltas')
const titulo = computed(() => (resueltas.value ? 'Historial de apelaciones' : 'Apelaciones pendientes'))
function textoExpiracion(a) {
  const fecha = describirExpiracion(a)?.fechaExpiracion
  return fecha ? `Expiró: ${fecha}` : 'Expiró sin decisión humana (fecha exacta no disponible)'
}
</script>

<template>
  <section class="content-card lista-pendientes" aria-labelledby="titulo-pendientes">
    <div class="lista-pestanas" role="tablist" aria-label="Apelaciones del moderador">
      <button
        v-for="p in PESTANAS"
        :id="`pestana-${p.id}`"
        :key="p.id"
        type="button"
        role="tab"
        class="lista-pestana"
        :class="{ activa: p.id === pestana }"
        :aria-selected="p.id === pestana ? 'true' : 'false'"
        @click="$emit('cambiar-pestana', p.id)"
      >
        {{ p.etiqueta }}
      </button>
    </div>
    <div class="lista-cabecera">
      <h2 id="titulo-pendientes" class="card-heading">{{ titulo }}</h2>
      <button class="btn-choose-file" type="button" :disabled="cargando" @click="$emit('actualizar')">
        {{ cargando ? 'Actualizando…' : 'Actualizar' }}
      </button>
    </div>
    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
    <p v-else-if="cargando && !cargadas" class="card-subheading">Cargando apelaciones…</p>
    <p v-else-if="cargadas && !apelaciones.length" class="empty-state-card">
      {{ resueltas ? 'No hay apelaciones en el historial.' : 'No hay apelaciones pendientes.' }}
    </p>
    <ul v-if="apelaciones.length" class="pendientes" :aria-label="titulo">
      <li v-for="a in apelaciones" :key="a.id">
        <button
          type="button"
          class="pendiente"
          :class="{ activa: a.id === seleccionadaId }"
          :aria-current="a.id === seleccionadaId ? 'true' : undefined"
          @click="$emit('seleccionar', a.id)"
        >
          <span class="font-mono" :title="a.id">{{ a.id.slice(0, 8) }}</span>
          <span v-if="resueltas" class="pendiente-fecha pendiente-fechas">
            <span>Presentada: {{ formatearFecha(a.fecha_creacion) }}</span>
            <span v-if="a.estado === 'EXPIRADA'" class="pendiente-expirada">{{
              textoExpiracion(a)
            }}</span>
            <span v-else>Resuelta: {{ formatearFecha(a.fecha_resolucion) }}</span>
          </span>
          <span v-else class="pendiente-fecha">{{ formatearFecha(a.fecha_creacion) }}</span>
          <EstadoApelacion :estado="a.estado" />
        </button>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.lista-pestanas {
  display: flex;
  gap: 4px;
  margin-bottom: 12px;
  border-bottom: 1px solid #e2e8f0;
}
.lista-pestana {
  padding: 6px 12px;
  border: none;
  border-bottom: 2px solid transparent;
  background: none;
  font: inherit;
  font-weight: 600;
  color: #64748b;
  cursor: pointer;
}
.lista-pestana.activa {
  color: #00796b;
  border-bottom-color: #00796b;
}
.pendiente-fechas span {
  display: block;
}
.pendiente-expirada {
  font-style: italic;
}
.lista-cabecera {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.pendientes {
  list-style: none;
  margin: 12px 0 0;
  padding: 0;
  display: grid;
  gap: 8px;
}
.pendiente {
  width: 100%;
  /* Si falta espacio, la fila se reparte en varias líneas dentro de la tarjeta. */
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  column-gap: 10px;
  row-gap: 4px;
  padding: 10px 12px;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #fff;
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.pendiente.activa {
  border-color: #00796b;
  background: #f0fdfa;
}
.pendiente-fecha {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 12px;
  color: #64748b;
}
/* La etiqueta (raíz de EstadoApelacion) se alinea a la derecha, sin el margen
   inferior de .decision-badge, y baja de línea antes que desbordar. */
.pendiente :deep(.decision-badge) {
  margin-left: auto;
  margin-bottom: 0;
}
</style>
