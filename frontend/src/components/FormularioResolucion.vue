<script setup>
// Decisión humana con justificación obligatoria (1–1000 caracteres tras
// eliminar espacios). Los botones solo se habilitan con una justificación
// válida y sin otra solicitud en curso. La sugerencia del agente se copia al
// campo únicamente si el moderador lo pide, y puede editarse.
import { computed } from 'vue'
import { DECISIONES, MAX_JUSTIFICACION, etiquetaDecision, validarJustificacion } from '../utils/moderador.js'

const props = defineProps({
  modelValue: { type: String, default: '' },
  enviando: { type: Boolean, default: false },
  decisionEnCurso: { type: String, default: null },
  error: { type: String, default: '' },
  resultado: { type: Object, default: null },
  haySugerencia: { type: Boolean, default: false },
  // Estado real de la apelación (del servidor). Solo PENDIENTE admite decisión.
  estadoActual: { type: String, default: 'PENDIENTE' },
})
const emit = defineEmits(['update:modelValue', 'resolver', 'usar-sugerencia'])

const validacion = computed(() => validarJustificacion(props.modelValue))
const tocado = computed(() => props.modelValue.length > 0)
const pendiente = computed(() => props.estadoActual === 'PENDIENTE')
const bloqueado = computed(() => props.enviando || !!props.resultado || !pendiente.value)
const puedeDecidir = computed(() => validacion.value.valida && !bloqueado.value)

function decidir(decision) {
  if (puedeDecidir.value) emit('resolver', decision)
}
</script>

<template>
  <section class="content-card formulario-resolucion" aria-labelledby="titulo-resolucion">
    <h2 id="titulo-resolucion" class="card-heading">Decisión del moderador</h2>

    <div v-if="resultado" class="resolucion-resultado" role="status">
      <strong>{{ etiquetaDecision(resultado.apelacion?.estado) }}</strong>
      <span> por {{ resultado.decision?.moderador_id || resultado.apelacion?.moderador_id }}.</span>
      <!-- La justificación se muestra una sola vez: en «Resolución» del detalle. -->
    </div>

    <p v-else-if="!pendiente" class="card-subheading resolucion-cerrada" role="status">
      Esta apelación ya no está pendiente (estado actual: <strong>{{ estadoActual }}</strong>). No
      admite nuevas decisiones; consulta la auditoría.
    </p>

    <form v-else novalidate class="resolucion-form" @submit.prevent>
      <div class="resolucion-etiquetas">
        <label class="apelacion-label" for="justificacion-moderador">Justificación de la decisión (obligatoria)</label>
        <button
          v-if="haySugerencia"
          class="btn-text-action"
          type="button"
          :disabled="bloqueado"
          @click="emit('usar-sugerencia')"
        >
          Usar la justificación sugerida como borrador
        </button>
      </div>
      <!-- Visible siempre, antes de escribir: el usuario leerá este texto. -->
      <p id="aviso-privacidad-justificacion" class="aviso-privacidad" role="note">
        Esta justificación será visible para el usuario. Escribe una explicación clara de la
        decisión. No incluyas contraseñas, datos personales innecesarios, información confidencial
        ni notas internas de moderación.
      </p>
      <textarea
        id="justificacion-moderador"
        class="comment-textarea"
        rows="4"
        :value="modelValue"
        :disabled="bloqueado"
        :aria-invalid="tocado && !validacion.valida"
        aria-describedby="aviso-privacidad-justificacion contador-justificacion ayuda-justificacion"
        placeholder="Explica por qué apruebas o rechazas la apelación…"
        @input="emit('update:modelValue', $event.target.value)"
      ></textarea>
      <div class="textarea-footer">
        <span
          id="contador-justificacion"
          class="char-count"
          :class="{ 'contador-excedido': validacion.longitud > MAX_JUSTIFICACION }"
          >{{ validacion.longitud }} / {{ MAX_JUSTIFICACION }}</span
        >
        <div class="resolucion-botones">
          <button
            class="btn-primary-analyze"
            type="button"
            :disabled="!puedeDecidir"
            @click="decidir(DECISIONES.APROBADA)"
          >
            {{ decisionEnCurso === DECISIONES.APROBADA ? 'Aprobando…' : 'Aprobar apelación' }}
          </button>
          <button
            class="btn-danger-outline"
            type="button"
            :disabled="!puedeDecidir"
            @click="decidir(DECISIONES.RECHAZADA)"
          >
            {{ decisionEnCurso === DECISIONES.RECHAZADA ? 'Rechazando…' : 'Rechazar apelación' }}
          </button>
        </div>
      </div>
      <p id="ayuda-justificacion" class="apelacion-ayuda">
        {{ tocado && !validacion.valida ? validacion.mensaje : 'Entre 1 y 1000 caracteres.' }}
      </p>
    </form>

    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.resolucion-form {
  display: grid;
  gap: 8px;
}
.resolucion-etiquetas {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.apelacion-label {
  font-weight: 700;
  font-size: 13px;
}
.resolucion-botones {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.aviso-privacidad {
  margin: 0;
  padding: 8px 10px;
  border-left: 3px solid #d97706;
  border-radius: 4px;
  background: #fffbeb;
  color: #78350f;
  font-size: 13px;
}
.apelacion-ayuda {
  font-size: 12px;
  color: #64748b;
}
.contador-excedido {
  color: #b91c1c;
  font-weight: 700;
}
.resolucion-resultado {
  padding: 10px 12px;
  border-radius: 6px;
  background: #f0fdfa;
  border: 1px solid #99f6e4;
}
</style>
