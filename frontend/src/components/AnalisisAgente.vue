<script setup>
// Caso de uso 2: análisis con texto libre del moderador (POST .../analisis).
// El backend hace primero el triaje (ANALIZAR / SOLICITAR_INFORMACION /
// FUERA_DE_ALCANCE) y solo si es ANALIZAR ejecuta el agente con herramientas.
// Solo muestra lo que devuelve la API; no decide nada.
import { computed } from 'vue'
import { MAX_TEXTO_ANALISIS, etiquetaSugerencia } from '../utils/moderador.js'

const props = defineProps({
  modelValue: { type: String, default: '' },
  analisis: { type: Object, default: null }, // respuesta de POST .../analisis
  cargando: { type: Boolean, default: false },
  error: { type: String, default: '' },
  puedeAnalizar: { type: Boolean, default: false },
})
defineEmits(['update:modelValue', 'analizar'])

const textoValido = computed(() => {
  const t = props.modelValue.trim()
  return t.length > 0 && props.modelValue.length <= MAX_TEXTO_ANALISIS
})
const resultado = computed(() => props.analisis?.analisis?.resultado ?? null)
const ruta = computed(() => resultado.value?.metadatos?.ruta ?? null)
const traza = computed(() => {
  const t = resultado.value?.metadatos?.traza_herramientas
  return Array.isArray(t) ? t : []
})
</script>

<template>
  <section class="content-card analisis-agente" aria-labelledby="titulo-analisis-agente">
    <h2 id="titulo-analisis-agente" class="card-heading">Analizar con texto libre</h2>
    <p class="rec-aviso">
      El agente decide primero si la solicitud es un análisis (triaje). Orientativo: no registra
      una decisión ni modifica la apelación.
    </p>
    <label class="apelacion-label" for="texto-analisis-agente">Solicitud al agente</label>
    <textarea
      id="texto-analisis-agente"
      class="comment-textarea"
      rows="2"
      :maxlength="MAX_TEXTO_ANALISIS"
      :value="modelValue"
      :disabled="cargando || !puedeAnalizar"
      @input="$emit('update:modelValue', $event.target.value)"
    />
    <button
      v-if="puedeAnalizar"
      class="btn-choose-file"
      type="button"
      :disabled="cargando || !textoValido"
      @click="$emit('analizar')"
    >
      {{ cargando ? 'Analizando…' : 'Analizar con el agente' }}
    </button>

    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>

    <div v-if="analisis && !cargando" class="analisis-agente-resultado" role="status">
      <p>Acción del triaje: <strong>{{ analisis.accion }}</strong></p>
      <p v-if="analisis.mensaje" class="card-subheading">{{ analisis.mensaje }}</p>
      <template v-if="resultado">
        <p>
          Recomendación: <strong>{{ etiquetaSugerencia(resultado.recomendacion) }}</strong>
          <span v-if="analisis.desde_cache"> · resultado reutilizado (sin nueva consulta al modelo)</span>
        </p>
        <p v-if="ruta">
          Ruta: {{ ruta.accion }} · triaje con modelo: {{ ruta.triaje_con_modelo ? 'sí' : 'no' }}
        </p>
        <h3 class="policy-heading">
          Fundamentos <span class="rec-tipo inferencia">Inferencia del modelo · no verificada</span>
        </h3>
        <blockquote v-if="resultado.fundamentos" class="result-quote rec-inferencia">{{ resultado.fundamentos }}</blockquote>
        <h3 class="policy-heading">Traza de herramientas</h3>
        <ol v-if="traza.length" class="rec-evidencias" aria-label="Traza de herramientas">
          <li v-for="(paso, i) in traza" :key="i">
            <span class="font-mono">{{ paso.iteracion }} · {{ paso.herramienta }}</span>
            <span v-if="paso.error" class="rec-valor"> error{{ paso.codigo_error ? ` (${paso.codigo_error})` : '' }}</span>
          </li>
        </ol>
        <p v-else class="card-subheading">La respuesta no incluye traza de herramientas.</p>
      </template>
    </div>
  </section>
</template>
