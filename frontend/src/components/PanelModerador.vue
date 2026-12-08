<script setup>
// "Revisión de apelaciones": login del moderador y panel de solo lectura.
// Sin sesión válida solo se muestra el formulario; no se pide ningún dato.
import { computed, onMounted, onUnmounted } from 'vue'
import AnalisisAgente from './AnalisisAgente.vue'
import AuditoriaApelacion from './AuditoriaApelacion.vue'
import DetalleApelacionModerador from './DetalleApelacionModerador.vue'
import FormularioResolucion from './FormularioResolucion.vue'
import RecomendacionAgente from './RecomendacionAgente.vue'
import ListaPendientes from './ListaPendientes.vue'
import LoginModerador from './LoginModerador.vue'
import { useModerador } from '../composables/useModerador.js'
import { formatearFecha } from '../utils/apelaciones.js'

const props = defineProps({ solicitarApi: { type: Function, required: true } })
// 'resolucion-registrada': tras una decisión registrada, App.vue vuelve a
// consultar /api/sesion. Solo afecta a la sesión de ESTE navegador (p. ej.
// si el moderador prueba con la misma sesión que el usuario); el estado de
// la sesión apelante se muestra aparte en el detalle (restriccion_actual).
const emit = defineEmits(['resolucion-registrada'])
const m = useModerador({ solicitarAPI: props.solicitarApi })
const r = m.resolucion
async function resolver(...args) {
  const registrada = await r.resolver(...args)
  if (registrada) emit('resolucion-registrada')
  return registrada
}
const detalleListo = computed(() => !!m.detalle.value && !m.cargandoDetalle.value)
const pendiente = computed(() => m.detalle.value?.estado === 'PENDIENTE')
// La lista visible depende de la pestaña (Pendientes / Historial).
const lista = computed(() =>
  m.pestana.value === 'resueltas'
    ? {
        apelaciones: m.resueltas.value,
        cargando: m.cargandoResueltas.value,
        cargadas: m.resueltasCargadas.value,
        error: m.errorResueltas.value,
        actualizar: m.cargarResueltas,
      }
    : {
        apelaciones: m.pendientes.value,
        cargando: m.cargandoPendientes.value,
        cargadas: m.pendientesCargadas.value,
        error: m.errorPendientes.value,
        actualizar: m.cargarPendientes,
      },
)

let intervalo = null
onMounted(async () => {
  intervalo = setInterval(m.tic, 1000) // cuenta atrás de Retry-After
  if (await m.verificarSesion()) void m.cargarPendientes()
})
onUnmounted(() => clearInterval(intervalo))
</script>

<template>
  <div class="panel-moderador">
    <p v-if="!m.sesionVerificada.value" class="card-subheading" role="status">
      Comprobando la sesión de moderador…
    </p>

    <template v-else-if="!m.autenticado.value">
      <p v-if="m.errorSesion.value" class="error-banner" role="alert">{{ m.errorSesion.value }}</p>
      <LoginModerador
        :enviando="m.enviandoLogin.value"
        :error="m.errorLogin.value"
        :segundos-espera="m.segundosEspera.value"
        @entrar="m.iniciarSesion"
      />
    </template>

    <template v-else>
      <div class="content-card sesion-moderador" role="status">
        <span
          >Sesión de moderador activa: <strong>{{ m.sesion.value.moderador_id }}</strong></span
        >
        <span class="sesion-expira">Vence: {{ formatearFecha(m.sesion.value.expira) }}</span>
        <button
          class="btn-danger-outline"
          type="button"
          :disabled="m.cerrando.value"
          @click="m.cerrarSesion"
        >
          {{ m.cerrando.value ? 'Cerrando…' : 'Cerrar sesión' }}
        </button>
      </div>
      <p v-if="m.errorSesion.value" class="error-banner" role="alert">{{ m.errorSesion.value }}</p>
      <div class="revision-grid">
        <ListaPendientes
          :pestana="m.pestana.value"
          :apelaciones="lista.apelaciones"
          :seleccionada-id="m.seleccionadaId.value"
          :cargando="lista.cargando"
          :cargadas="lista.cargadas"
          :error="lista.error"
          @actualizar="lista.actualizar()"
          @seleccionar="m.seleccionar"
          @cambiar-pestana="m.cambiarPestana"
        />
        <div class="revision-columna">
          <DetalleApelacionModerador
            :detalle="m.detalle.value"
            :cargando="m.cargandoDetalle.value"
            :error="m.errorDetalle.value"
          />
          <template v-if="detalleListo">
            <RecomendacionAgente
              v-if="pendiente || r.recomendacion.value"
              :recomendacion="r.recomendacion.value"
              :cargando="r.cargandoRecomendacion.value"
              :error="r.errorRecomendacion.value"
              :sin-recomendacion="r.sinRecomendacion.value"
              :puede-solicitar="pendiente && !r.resultado.value"
              @solicitar="r.solicitarRecomendacion()"
            />
            <AnalisisAgente
              v-if="pendiente || r.analisisAgente.value"
              v-model="r.textoAnalisis.value"
              :analisis="r.analisisAgente.value"
              :cargando="r.cargandoAnalisis.value"
              :error="r.errorAnalisis.value"
              :puede-analizar="pendiente && !r.resultado.value"
              @analizar="r.analizarConAgente()"
            />
            <FormularioResolucion
              v-if="pendiente || r.resultado.value || r.errorResolucion.value"
              v-model="r.justificacion.value"
              :enviando="r.enviando.value"
              :decision-en-curso="r.decisionEnCurso.value"
              :error="r.errorResolucion.value"
              :resultado="r.resultado.value"
              :hay-sugerencia="!!r.recomendacion.value?.justificacion_sugerida"
              :estado-actual="m.detalle.value?.estado"
              @resolver="resolver"
              @usar-sugerencia="r.usarSugerencia"
            />
            <AuditoriaApelacion
              :auditoria="r.auditoria.value"
              :cargando="r.cargandoAuditoria.value"
              :error="r.errorAuditoria.value"
              @actualizar="r.cargarAuditoria"
            />
          </template>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.sesion-moderador {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  justify-content: space-between;
}
.sesion-expira {
  font-size: 12px;
  color: #64748b;
}
.revision-columna {
  display: grid;
  gap: 20px;
  align-content: start;
}
.revision-grid {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) 2fr;
  gap: 20px;
  margin-top: 20px;
  align-items: start;
}
/* Ningún elemento puede ensanchar su columna e invadir la vecina. */
.revision-grid > * {
  min-width: 0;
}
@media (max-width: 900px) {
  .revision-grid {
    grid-template-columns: 1fr;
  }
}
</style>
