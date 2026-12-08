// Etapa 4G: recomendación del agente, justificación humana, resolución y
// auditoría de UNA apelación (la seleccionada en el panel del moderador).
//
// Lo crea useModerador, que aporta el servicio HTTP y `protegida` (CSRF y
// renovación del token). Aquí no hay lógica de autenticación propia.
//
// Human-in-the-Loop:
//   * La recomendación es orientativa: nunca se envía sola como decisión.
//   * La justificación sugerida solo se copia al campo si el moderador lo pide,
//     y siempre se puede editar antes de decidir.
//   * La decisión se envía solo a POST .../resolucion (las rutas antiguas
//     /aprobar y /rechazar responden 410 y no se usan).
import { computed, ref } from 'vue'
import {
  DECISIONES,
  TEXTO_ANALISIS_INICIAL,
  esRutaInexistente,
  esSesionInvalida,
  estadoNoPendiente,
  mensajeErrorAuditoria,
  mensajeErrorRecomendacion,
  mensajeErrorResolucion,
  validarJustificacion,
} from '../utils/moderador.js'

export function useResolucion({
  servicio,
  protegida,
  alSesionInvalida = () => {},
  alResuelta = async () => {},
  alNoPendiente = async () => {},
}) {
  const apelacionId = ref(null)

  // Recomendación del agente
  const recomendacion = ref(null)
  const cargandoRecomendacion = ref(false)
  const errorRecomendacion = ref('')
  const sinRecomendacion = ref(false) // consultada: aún no hay ninguna

  // Análisis con texto libre (POST .../analisis)
  const textoAnalisis = ref(TEXTO_ANALISIS_INICIAL)
  const analisisAgente = ref(null) // respuesta tal cual de la API
  const cargandoAnalisis = ref(false)
  const errorAnalisis = ref('')

  // Justificación y decisión humana
  const justificacion = ref('')
  const validacion = computed(() => validarJustificacion(justificacion.value))
  const enviando = ref(false)
  const decisionEnCurso = ref(null)
  const resultado = ref(null) // { apelacion, decision } devuelto por /resolucion
  const errorResolucion = ref('')

  // Auditoría
  const auditoria = ref(null) // { recomendaciones_ia, decisiones_humanas }
  const cargandoAuditoria = ref(false)
  const errorAuditoria = ref('')

  // Cada cambio de apelación invalida las respuestas que lleguen tarde.
  let generacion = 0
  const vigente = (g, id) => g === generacion && apelacionId.value === id

  function reiniciar(id = null) {
    generacion++
    apelacionId.value = id
    recomendacion.value = null
    cargandoRecomendacion.value = false
    errorRecomendacion.value = ''
    sinRecomendacion.value = false
    textoAnalisis.value = TEXTO_ANALISIS_INICIAL
    analisisAgente.value = null
    cargandoAnalisis.value = false
    errorAnalisis.value = ''
    justificacion.value = ''
    enviando.value = false
    decisionEnCurso.value = null
    resultado.value = null
    errorResolucion.value = ''
    auditoria.value = null
    cargandoAuditoria.value = false
    errorAuditoria.value = ''
  }

  // ¿Error de sesión? Lo gestiona useModerador (vuelve al login).
  function sesionPerdida(err) {
    if (!esSesionInvalida(err)) return false
    alSesionInvalida(err)
    return true
  }

  // Recomendación ya registrada (no ejecuta el agente ni consume cupo).
  async function cargarRecomendacionExistente() {
    const id = apelacionId.value
    if (!id) return
    const g = generacion
    try {
      const datos = await protegida((t) => servicio.consultarRecomendacion(id, t))
      if (vigente(g, id)) recomendacion.value = datos
    } catch (err) {
      if (!vigente(g, id) || sesionPerdida(err)) return
      // 404 de la ruta (backend desactualizado) NO significa "sin recomendación".
      if (err?.status === 404 && !esRutaInexistente(err)) sinRecomendacion.value = true
      else errorRecomendacion.value = mensajeErrorRecomendacion(err)
    }
  }

  // Ejecuta el agente (o sirve el análisis en caché). Nunca modifica la apelación.
  async function solicitarRecomendacion({ reanalizar = false } = {}) {
    const id = apelacionId.value
    if (!id || cargandoRecomendacion.value) return false
    const g = generacion
    cargandoRecomendacion.value = true
    errorRecomendacion.value = ''
    try {
      const datos = await protegida((t) => servicio.solicitarRecomendacion(id, t, { reanalizar }))
      if (!vigente(g, id)) return false
      recomendacion.value = datos
      sinRecomendacion.value = false
      return true
    } catch (err) {
      if (!vigente(g, id) || sesionPerdida(err)) return false
      errorRecomendacion.value = mensajeErrorRecomendacion(err)
      if (estadoNoPendiente(err)) await alNoPendiente(id)
      return false
    } finally {
      if (g === generacion) cargandoRecomendacion.value = false
    }
  }

  // Caso de uso 2: análisis con texto libre (triaje y, si procede, ReAct).
  // Independiente de la recomendación: no la registra ni la reemplaza.
  async function analizarConAgente() {
    const id = apelacionId.value
    if (!id || cargandoAnalisis.value) return false
    const g = generacion
    cargandoAnalisis.value = true
    errorAnalisis.value = ''
    analisisAgente.value = null
    try {
      const datos = await protegida((t) => servicio.analizarConAgente(id, t, textoAnalisis.value))
      if (!vigente(g, id)) return false
      analisisAgente.value = datos
      return true
    } catch (err) {
      if (!vigente(g, id) || sesionPerdida(err)) return false
      errorAnalisis.value = mensajeErrorRecomendacion(err)
      if (estadoNoPendiente(err)) await alNoPendiente(id)
      return false
    } finally {
      if (g === generacion) cargandoAnalisis.value = false
    }
  }

  // Copia la justificación sugerida al campo editable (no decide nada).
  function usarSugerencia() {
    const texto = recomendacion.value?.justificacion_sugerida
    if (typeof texto !== 'string' || !texto.trim()) return false
    justificacion.value = texto
    errorResolucion.value = ''
    return true
  }

  async function resolver(decision) {
    const id = apelacionId.value
    if (!id || enviando.value || resultado.value) return false // sin dobles envíos
    errorResolucion.value = ''
    if (decision !== DECISIONES.APROBADA && decision !== DECISIONES.RECHAZADA) {
      errorResolucion.value = 'Decisión no válida.'
      return false
    }
    const { valida, normalizada, mensaje } = validacion.value
    if (!valida) {
      errorResolucion.value = mensaje
      return false
    }
    // Solo se cita una recomendación que el backend emitió para ESTA apelación.
    const rec = recomendacion.value
    const recomendacionId = rec && rec.apelacion_id === id ? rec.recomendacion_id : null

    const g = generacion
    enviando.value = true
    decisionEnCurso.value = decision
    try {
      const datos = await protegida((t) =>
        servicio.resolver(id, { decision, justificacion: normalizada, recomendacionId }, t),
      )
      if (!vigente(g, id)) return false
      resultado.value = datos
      justificacion.value = datos?.apelacion?.justificacion ?? normalizada
      await alResuelta(datos?.apelacion)
      void cargarAuditoria()
      return true
    } catch (err) {
      if (!vigente(g, id) || sesionPerdida(err)) return false
      errorResolucion.value = mensajeErrorResolucion(err)
      if (err?.status === 409) {
        // Ya resuelta o expirada: se muestra el estado real.
        await alNoPendiente(id)
        void cargarAuditoria()
      }
      return false
    } finally {
      if (g === generacion) {
        enviando.value = false
        decisionEnCurso.value = null
      }
    }
  }

  async function cargarAuditoria() {
    const id = apelacionId.value
    if (!id || cargandoAuditoria.value) return
    const g = generacion
    cargandoAuditoria.value = true
    errorAuditoria.value = ''
    try {
      const datos = await protegida((t) => servicio.auditoria(id, t))
      if (vigente(g, id)) auditoria.value = datos
    } catch (err) {
      if (!vigente(g, id) || sesionPerdida(err)) return
      errorAuditoria.value = mensajeErrorAuditoria(err)
    } finally {
      if (g === generacion) cargandoAuditoria.value = false
    }
  }

  return {
    apelacionId,
    recomendacion,
    cargandoRecomendacion,
    errorRecomendacion,
    sinRecomendacion,
    textoAnalisis,
    analisisAgente,
    cargandoAnalisis,
    errorAnalisis,
    analizarConAgente,
    justificacion,
    validacion,
    enviando,
    decisionEnCurso,
    resultado,
    errorResolucion,
    auditoria,
    cargandoAuditoria,
    errorAuditoria,
    reiniciar,
    cargarRecomendacionExistente,
    solicitarRecomendacion,
    usarSugerencia,
    resolver,
    cargarAuditoria,
  }
}
