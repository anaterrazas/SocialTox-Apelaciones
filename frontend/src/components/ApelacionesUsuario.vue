<script setup>
// Apelaciones del usuario: formulario y lista. Toda la identidad sale de la
// cookie de sesión (el componente nunca envía session_id ni incidente_id).
import { nextTick, onMounted, ref, toRef, watch } from 'vue'
import EstadoApelacion from './EstadoApelacion.vue'
import ResolucionApelacionUsuario from './ResolucionApelacionUsuario.vue'
import { useApelaciones } from '../composables/useApelaciones.js'
import { useSondeoApelaciones } from '../composables/useSondeoSesion.js'
import { describirExpiracion, formatearFecha, infoEstado } from '../utils/apelaciones.js'

const props = defineProps({
  solicitarApi: { type: Function, required: true },
  bloqueado: { type: Boolean, default: false },
  sesionLista: { type: Boolean, default: false },
})
// 'verificar-sesion': pide a App.vue que vuelva a consultar /api/sesion
// (apelación aprobada detectada o sondeo de respaldo).
const emit = defineEmits(['verificar-sesion'])
const pedirVerificacion = () => emit('verificar-sesion')

const {
  MAX_MOTIVO,
  motivo,
  enviando,
  errorEnvio,
  exitoEnvio,
  errorMotivo,
  apelacionesOrdenadas,
  cargandoLista,
  errorLista,
  listaCargada,
  detalle,
  cargandoDetalle,
  errorDetalle,
  motivoNoDisponible,
  puedeApelar,
  puedeEnviar,
  cargarApelaciones,
  refrescarEstado,
  presentarApelacion,
  verDetalle,
  cerrarDetalle,
  hayPendiente,
  aprobacionSinConfirmar,
} = useApelaciones({
  alDetectarAprobada: pedirVerificacion,
  solicitarAPI: props.solicitarApi,
  bloqueado: toRef(props, 'bloqueado'),
  sesionLista: toRef(props, 'sesionLista'),
})

const campoMotivo = ref(null)
const dialogo = ref(null)

// Sondeo de respaldo (cada 20 s) solo en el navegador, con la sesión
// bloqueada y una apelación PENDIENTE o una APROBADA aún sin confirmar:
//   * refresca discretamente la lista (/api/sesion no informa de la resolución);
//   * tras detectar una APROBADA, reintenta la consulta de sesión en cada tic
//     hasta que la sesión se desbloquee (si la primera consulta falló);
//   * una RECHAZADA lo detiene sin reintentos de sesión.
// También se detiene al desmontar el componente. Ver useSondeoApelaciones.
const montado = ref(false)
useSondeoApelaciones({
  montado,
  bloqueado: toRef(props, 'bloqueado'),
  hayPendiente,
  aprobacionSinConfirmar,
  refrescarEstado,
  cargarApelaciones,
  verificarSesion: pedirVerificacion,
})

onMounted(() => {
  montado.value = true
  void cargarApelaciones()
})

watch(detalle, async (valor) => {
  await nextTick()
  if (!dialogo.value) return
  if (valor && !dialogo.value.open) dialogo.value.showModal()
  else if (!valor && dialogo.value.open) dialogo.value.close()
})


function enfocarFormulario() {
  campoMotivo.value?.focus()
}
// Abre el detalle de una apelación propia (p. ej. desde el historial de
// análisis). El backend solo la devuelve si es de esta sesión (si no, 404).
function abrirApelacion(id) {
  if (typeof id === 'string' && id) void verDetalle(id)
}
defineExpose({ enfocarFormulario, abrirApelacion })
</script>

<template>
  <section id="apelar-restriccion" class="content-card apelaciones-card" aria-labelledby="titulo-apelar">
    <h2 id="titulo-apelar" class="card-heading">Apelar mi restricción</h2>
    <p class="card-subheading">
      Explica por qué crees que la restricción no es correcta. Un moderador revisará tu caso; la
      decisión final siempre es humana.
    </p>

    <p v-if="!puedeApelar" class="apelacion-aviso" role="status">{{ motivoNoDisponible }}</p>

    <form class="apelacion-form" novalidate @submit.prevent="presentarApelacion">
      <label class="apelacion-label" for="motivo-apelacion">Motivo de la apelación</label>
      <textarea
        id="motivo-apelacion"
        ref="campoMotivo"
        v-model="motivo"
        class="comment-textarea"
        rows="4"
        :maxlength="MAX_MOTIVO"
        :disabled="!puedeApelar || enviando"
        :aria-invalid="!!(errorMotivo || errorEnvio)"
        aria-describedby="contador-motivo"
        placeholder="Por ejemplo: el comentario era una cita, no un insulto dirigido a nadie…"
      ></textarea>
      <div class="textarea-footer">
        <span id="contador-motivo" class="char-count">{{ motivo.length }} / {{ MAX_MOTIVO }}</span>
        <button class="btn-primary-analyze" type="submit" :disabled="!puedeEnviar">
          <span v-if="enviando" class="spinner" aria-hidden="true"></span>
          {{ enviando ? 'Enviando…' : 'Presentar apelación' }}
        </button>
      </div>
      <p v-if="errorMotivo && !errorEnvio" class="apelacion-ayuda">{{ errorMotivo }}</p>
    </form>

    <p v-if="exitoEnvio" class="apelacion-exito" role="status">{{ exitoEnvio }}</p>
    <p v-if="errorEnvio" class="error-banner" role="alert">{{ errorEnvio }}</p>

    <div class="apelaciones-lista-cabecera">
      <h3 class="policy-heading">Mis apelaciones</h3>
      <button
        class="btn-choose-file"
        type="button"
        :disabled="cargandoLista"
        @click="cargarApelaciones"
      >
        {{ cargandoLista ? 'Actualizando…' : 'Actualizar' }}
      </button>
    </div>
    <p v-if="errorLista" class="error-banner" role="alert">{{ errorLista }}</p>
    <p v-else-if="cargandoLista && !listaCargada" class="card-subheading">Cargando apelaciones…</p>
    <p v-else-if="listaCargada && !apelacionesOrdenadas.length" class="empty-state-card">
      Todavía no has presentado apelaciones.
    </p>
    <div v-if="apelacionesOrdenadas.length" class="table-scroll">
      <table class="batch-results-table">
        <thead>
          <tr>
            <th>Apelación</th>
            <th>Fecha</th>
            <th>Estado</th>
            <th><span class="sr-only">Acciones</span></th>
          </tr>
        </thead>
        <tbody>
          <!-- El UUID solo se usa internamente (clave y consulta del detalle);
               al usuario se le muestra un número de orden por fecha. -->
          <tr v-for="(a, i) in apelacionesOrdenadas" :key="a.id">
            <td>Apelación {{ apelacionesOrdenadas.length - i }}</td>
            <td>{{ formatearFecha(a.fecha_creacion) }}</td>
            <td><EstadoApelacion :estado="a.estado" /></td>
            <td>
              <button
                class="btn-text-action"
                type="button"
                :disabled="cargandoDetalle"
                @click="verDetalle(a.id)"
              >
                Ver detalle
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="errorDetalle" class="error-banner" role="alert">{{ errorDetalle }}</p>

    <dialog
      ref="dialogo"
      class="detail-dialog"
      aria-label="Detalle de la apelación"
      @cancel="cerrarDetalle"
      @close="cerrarDetalle"
    >
      <template v-if="detalle">
        <h2>Detalle de la apelación</h2>
        <p><EstadoApelacion :estado="detalle.estado" /></p>
        <p>{{ infoEstado(detalle.estado).descripcion }}</p>
        <p>Presentada: {{ formatearFecha(detalle.fecha_creacion) }}</p>
        <!-- EXPIRADA: motivo y fecha real si se conocen (no se presenta como «Resuelta»). -->
        <template v-if="describirExpiracion(detalle)">
          <p>{{ describirExpiracion(detalle).motivo }}</p>
          <p>
            Expiró:
            {{ describirExpiracion(detalle).fechaExpiracion || 'fecha exacta no disponible' }}
          </p>
        </template>
        <p v-else-if="detalle.fecha_resolucion">
          Resuelta: {{ formatearFecha(detalle.fecha_resolucion) }}
        </p>
        <p>Motivo:</p>
        <blockquote class="result-quote">{{ detalle.motivo }}</blockquote>
        <ResolucionApelacionUsuario :estado="detalle.estado" :justificacion="detalle.justificacion" />
        <button class="btn-primary-analyze" type="button" @click="cerrarDetalle">
          Cerrar detalle
        </button>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.apelaciones-card {
  margin-top: 20px;
}
.apelacion-form {
  display: grid;
  gap: 8px;
  margin-top: 12px;
}
.apelacion-label {
  font-weight: 700;
  font-size: 13px;
}
.apelacion-aviso {
  background: #f1f5f9;
  border-left: 4px solid #94a3b8;
  padding: 10px 14px;
  border-radius: 6px;
  font-size: 13px;
  color: #334155;
}
.apelacion-ayuda {
  font-size: 12px;
  color: #b45309;
}
.apelacion-exito {
  background: #f0fdf4;
  color: #166534;
  border: 1px solid #bbf7d0;
  padding: 10px 14px;
  border-radius: 6px;
  margin-top: 14px;
  font-size: 13px;
}
.apelaciones-lista-cabecera {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 24px;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
</style>
