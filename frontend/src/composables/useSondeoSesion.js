// Sondeo de respaldo del estado de la sesión del usuario.
//
// Mientras `activo` sea verdadero (sesión bloqueada con una apelación
// PENDIENTE), llama a `verificar` cada `intervaloMs`. En ApelacionesUsuario,
// `verificar` refresca el estado de las apelaciones: si un moderador aprueba,
// se reconsulta /api/sesion y la restricción desaparece sin recargar; si
// aprueba o rechaza, deja de haber PENDIENTE y `activo` pasa a falso.
//
// Garantías:
//   * Un único intervalo a la vez (activar dos veces no lo duplica).
//   * Se detiene en cuanto `activo` pasa a falso y al desmontar el componente
//     (fin del ámbito de efectos): después no se vuelve a llamar a `verificar`.
//   * Sin solapes: si una verificación sigue en curso, el siguiente tic se omite.
//   * Los temporizadores se inyectan para poder probarlo sin esperar.
import { computed, getCurrentScope, onScopeDispose, unref, watch } from 'vue'

export const INTERVALO_SONDEO_SESION_MS = 20000

const TEMPORIZADOR_REAL = {
  setInterval: (fn, ms) => globalThis.setInterval(fn, ms),
  clearInterval: (id) => globalThis.clearInterval(id),
}

export function useSondeoSesion({
  activo,
  verificar,
  intervaloMs = INTERVALO_SONDEO_SESION_MS,
  temporizador = TEMPORIZADOR_REAL,
}) {
  let id = null
  let finalizado = false
  let enCurso = false

  function iniciar() {
    if (id !== null || finalizado) return
    id = temporizador.setInterval(tic, intervaloMs)
  }

  function detener() {
    if (id === null) return
    temporizador.clearInterval(id)
    id = null
  }

  async function tic() {
    if (finalizado || !unref(activo)) {
      detener()
      return
    }
    if (enCurso) return
    enCurso = true
    try {
      await verificar()
    } catch {
      // El error lo muestra quien verifica; el siguiente tic reintenta.
    } finally {
      enCurso = false
    }
  }

  const dejarDeObservar = watch(
    () => !!unref(activo),
    (valor) => (valor ? iniciar() : detener()),
    { immediate: true },
  )

  function finalizar() {
    finalizado = true
    dejarDeObservar()
    detener()
  }
  if (getCurrentScope()) onScopeDispose(finalizar)

  return { enMarcha: () => id !== null, finalizar }
}

// Cableado del sondeo en ApelacionesUsuario.vue (Etapas 4H.1 y 4H.2).
//
//   * Activo solo montado, con la sesión bloqueada y, o bien una apelación
//     PENDIENTE, o bien una APROBADA cuyo desbloqueo aún no se ha confirmado.
//   * Cada tic:
//       - con una aprobación sin confirmar → reintenta la consulta de sesión
//         (`verificarSesion`, que en App.vue es verificarFinRestriccion y ya
//         evita consultas simultáneas); no vuelve a pedir la lista;
//       - si no → refresca discretamente la lista (`refrescarEstado`), que es
//         como se conoce una APROBADA o una RECHAZADA.
//   * Al desbloquearse la sesión tras una aprobación, se da por confirmada y
//     NO se recarga la lista (ya muestra APROBADA). Cualquier otro cambio de
//     bloqueo (nueva restricción, vencimiento) recarga la lista como antes.
//   * Un rechazo nunca activa reintentos de sesión: no hay PENDIENTE ni
//     aprobación sin confirmar, así que el sondeo se detiene.
export function useSondeoApelaciones({
  montado,
  bloqueado,
  hayPendiente,
  aprobacionSinConfirmar,
  refrescarEstado,
  cargarApelaciones,
  verificarSesion,
  intervaloMs,
  temporizador,
}) {
  watch(
    () => !!unref(bloqueado),
    (estaBloqueado) => {
      if (!estaBloqueado && aprobacionSinConfirmar.value) {
        aprobacionSinConfirmar.value = false
        return
      }
      void cargarApelaciones()
    },
  )

  const activo = computed(
    () =>
      !!unref(montado) &&
      !!unref(bloqueado) &&
      (!!unref(hayPendiente) || aprobacionSinConfirmar.value),
  )
  const verificar = () => (aprobacionSinConfirmar.value ? verificarSesion() : refrescarEstado())

  return useSondeoSesion({
    activo,
    verificar,
    ...(intervaloMs ? { intervaloMs } : {}),
    ...(temporizador ? { temporizador } : {}),
  })
}
