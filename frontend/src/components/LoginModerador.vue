<script setup>
// Formulario de acceso del moderador. La contraseña vive SOLO en este campo
// hasta el envío: se copia, se limpia el campo y se entrega al panel.
import { ref } from 'vue'
import { formatearEspera } from '../utils/moderador.js'

const props = defineProps({
  enviando: { type: Boolean, default: false },
  error: { type: String, default: '' },
  segundosEspera: { type: Number, default: 0 },
})
const emit = defineEmits(['entrar'])
const password = ref('')

function enviar() {
  if (props.enviando || props.segundosEspera > 0 || !password.value) return
  const valor = password.value
  password.value = '' // se limpia antes de que salga la solicitud
  emit('entrar', valor)
}
</script>

<template>
  <form class="content-card login-moderador" novalidate @submit.prevent="enviar">
    <h2 class="card-heading">Acceso de moderador</h2>
    <p class="card-subheading">
      Inicia sesión para revisar las apelaciones. La sesión dura 2 horas y se guarda en una cookie
      protegida del navegador.
    </p>
    <label class="login-label" for="password-moderador">Contraseña</label>
    <input
      id="password-moderador"
      v-model="password"
      class="login-input"
      type="password"
      name="password"
      autocomplete="current-password"
      maxlength="256"
      :disabled="enviando || segundosEspera > 0"
      required
    />
    <button
      class="btn-primary-analyze"
      type="submit"
      :disabled="enviando || segundosEspera > 0 || !password"
    >
      <span v-if="enviando" class="spinner" aria-hidden="true"></span>
      {{ enviando ? 'Entrando…' : 'Iniciar sesión' }}
    </button>
    <p v-if="segundosEspera > 0" class="login-espera" role="status">
      Podrás intentarlo de nuevo en {{ formatearEspera(segundosEspera) }}.
    </p>
    <p v-if="error" class="error-banner" role="alert">{{ error }}</p>
  </form>
</template>

<style scoped>
.login-moderador {
  display: grid;
  gap: 10px;
  max-width: 460px;
}
.login-label {
  font-weight: 700;
  font-size: 13px;
}
.login-input {
  padding: 10px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font: inherit;
}
.login-espera {
  font-size: 13px;
  color: #b45309;
}
</style>
