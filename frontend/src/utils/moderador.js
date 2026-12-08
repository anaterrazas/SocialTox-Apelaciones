// Lógica pura del panel del moderador (sin Vue), probada con `node --test`.
//
// Autenticación (Etapa 4D del backend):
//   * La sesión es una cookie HttpOnly que el navegador envía solo
//     (credentials: 'include' en solicitarAPI). JavaScript no la ve.
//   * El token CSRF se recibe en el login o en GET /moderador/sesion y se
//     envía en la cabecera X-CSRF-Token en TODAS las operaciones con cookie.
//     Solo vive en memoria: nunca se guarda en localStorage, sessionStorage
//     ni cookies.
//   * La contraseña solo se envía en el login; aquí no se guarda.
//   * Nunca se usa ni se pide el token Bearer.

export const RUTA_SESION = '/moderador/sesion'
export const RUTA_PENDIENTES = '/moderador/apelaciones'
// Misma ruta con ?estado=resueltas: solo decisiones humanas, APROBADAS y
// RECHAZADAS (100 más recientes, sin EXPIRADAS).
export const RUTA_RESUELTAS = `${RUTA_PENDIENTES}?estado=resueltas`
// ?estado=historial: todo lo que ya no está pendiente (APROBADAS, RECHAZADAS
// y EXPIRADAS; 100 más recientes). Es la que usa la pestaña «Historial».
export const RUTA_HISTORIAL = `${RUTA_PENDIENTES}?estado=historial`
export const CABECERA_CSRF = 'X-CSRF-Token'
export const MAX_JUSTIFICACION = 1000 // igual que MAX_LONGITUD_JUSTIFICACION del backend
export const DECISIONES = Object.freeze({ APROBADA: 'APROBADA', RECHAZADA: 'RECHAZADA' })
// El agente puede necesitar varias llamadas al modelo; el resto usa 30 s.
export const TIMEOUT_RECOMENDACION_MS = 120000
// Texto inicial del análisis con texto libre (POST .../analisis, máx. 1000).
export const TEXTO_ANALISIS_INICIAL = 'Revisa esta apelación y dame una recomendación, por favor'
export const MAX_TEXTO_ANALISIS = 1000

// Los 429 del moderador son límites (intentos, cuotas), nunca restricciones
// de la sesión del usuario.
const OPCIONES = { tratar429ComoRestriccion: false, devolverDetalle: true }

export function crearServicioModerador(solicitarAPI) {
  const conCsrf = (csrf, extra = {}) => ({
    ...OPCIONES,
    ...extra,
    headers: { ...(extra.headers || {}), [CABECERA_CSRF]: csrf || '' },
  })
  return {
    consultarSesion() {
      return solicitarAPI(RUTA_SESION, OPCIONES)
    },
    iniciarSesion(password) {
      return solicitarAPI(RUTA_SESION, {
        ...OPCIONES,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password }),
      })
    },
    async cerrarSesion(csrf) {
      // 204 sin cuerpo: solicitarAPI exige JSON, así que se trata aparte.
      try {
        await solicitarAPI(RUTA_SESION, conCsrf(csrf, { method: 'DELETE' }))
      } catch (err) {
        if (err?.tipo === 'RESPUESTA_INVALIDA' && err?.status === 204) return
        throw err
      }
    },
    async listarPendientes(csrf) {
      const datos = await solicitarAPI(RUTA_PENDIENTES, conCsrf(csrf))
      if (!Array.isArray(datos)) throw new Error('La API devolvió un formato de apelaciones inesperado.')
      return datos
    },
    async listarResueltas(csrf) {
      const datos = await solicitarAPI(RUTA_RESUELTAS, conCsrf(csrf))
      if (!Array.isArray(datos)) throw new Error('La API devolvió un formato de apelaciones inesperado.')
      return datos
    },
    async listarHistorial(csrf) {
      const datos = await solicitarAPI(RUTA_HISTORIAL, conCsrf(csrf))
      if (!Array.isArray(datos)) throw new Error('La API devolvió un formato de apelaciones inesperado.')
      return datos
    },
    detalle(id, csrf) {
      return solicitarAPI(`${RUTA_PENDIENTES}/${encodeURIComponent(id)}`, conCsrf(csrf))
    },
    // --- Etapa 4G (contratos de api/rutas_resolucion.py) ---
    // Ejecuta (o sirve desde caché) el análisis del agente. Puede tardar.
    solicitarRecomendacion(id, csrf, { reanalizar = false } = {}) {
      return solicitarAPI(
        ruta(id, 'recomendacion'),
        conCsrf(csrf, {
          method: 'POST',
          timeoutMs: TIMEOUT_RECOMENDACION_MS,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ reanalizar: reanalizar === true }),
        }),
      )
    },
    // Análisis con texto libre (caso de uso 2): POST .../analisis. Con texto,
    // el backend hace primero el triaje y solo analiza si decide ANALIZAR.
    // No registra una recomendación ni modifica la apelación.
    analizarConAgente(id, csrf, texto) {
      return solicitarAPI(
        ruta(id, 'analisis'),
        conCsrf(csrf, {
          method: 'POST',
          timeoutMs: TIMEOUT_RECOMENDACION_MS,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ texto: String(texto ?? ''), reanalizar: false }),
        }),
      )
    },
    // Última recomendación ya registrada (no ejecuta el agente; 404 = ninguna).
    consultarRecomendacion(id, csrf) {
      return solicitarAPI(ruta(id, 'recomendacion'), conCsrf(csrf))
    },
    // ÚNICA vía para decidir. /aprobar y /rechazar están retiradas (410).
    resolver(id, { decision, justificacion, recomendacionId = null }, csrf) {
      const cuerpo = { decision, justificacion }
      if (recomendacionId) cuerpo.recomendacion_id = recomendacionId
      return solicitarAPI(
        ruta(id, 'resolucion'),
        conCsrf(csrf, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(cuerpo),
        }),
      )
    },
    auditoria(id, csrf) {
      return solicitarAPI(ruta(id, 'auditoria'), conCsrf(csrf))
    },
  }
}

const ruta = (id, accion) => `${RUTA_PENDIENTES}/${encodeURIComponent(id)}/${accion}`

// ¿El error significa que ya no hay sesión válida?
export function esSesionInvalida(err) {
  return err?.status === 401
}

// ¿Rechazo por Origin o CSRF? (se renueva el token y se reintenta una vez)
export function esRechazoCsrf(err) {
  return err?.status === 403
}

export function mensajeErrorLogin(err) {
  if (err?.status === 401) return 'Contraseña incorrecta.'
  if (err?.status === 429) {
    const s = err.reintentarDespuesSegundos
    return s
      ? `Demasiados intentos fallidos. Espera ${formatearEspera(s)} antes de volver a intentarlo.`
      : 'Demasiados intentos fallidos. Inténtalo más tarde.'
  }
  if (err?.status === 503) {
    return 'El acceso de moderador no está configurado en el servidor. Contacta con el administrador.'
  }
  if (err?.status === 403) return 'El servidor rechazó la solicitud desde este origen.'
  if (err?.status === 415) return 'Solicitud de acceso no válida.'
  return err?.message || 'No se pudo iniciar sesión.'
}

export function mensajeErrorPanel(err) {
  if (err?.status === 401) return 'Tu sesión de moderador terminó. Vuelve a iniciar sesión.'
  if (err?.status === 403) return 'La solicitud fue rechazada por seguridad. Vuelve a intentarlo.'
  if (err?.status === 404) return 'La apelación ya no existe.'
  if (err?.status === 503) return 'El área del moderador no está disponible en el servidor.'
  return err?.message || 'No se pudo completar la operación.'
}

export function mensajeErrorAuditoria(err) {
  return esRutaInexistente(err) ? MENSAJE_BACKEND_DESACTUALIZADO : mensajeErrorPanel(err)
}

export function formatearEspera(segundos) {
  const s = Math.max(0, Math.ceil(Number(segundos) || 0))
  const m = Math.floor(s / 60)
  return m ? `${m} min ${String(s % 60).padStart(2, '0')} s` : `${s} s`
}

export function formatearPorcentaje(valor) {
  if (valor === null || valor === undefined || valor === '') return '—'
  const n = Number(valor)
  return Number.isFinite(n) ? `${(n * 100).toFixed(2)} %` : '—'
}

// Probabilidades ordenadas de mayor a menor, para mostrarlas como barras.
export function probabilidadesOrdenadas(probabilidades) {
  if (!probabilidades || typeof probabilidades !== 'object') return []
  return Object.entries(probabilidades)
    .map(([categoria, valor]) => ({ categoria, valor: Number(valor) }))
    .filter((p) => Number.isFinite(p.valor))
    .sort((a, b) => b.valor - a.valor)
}

// ---------------------------------------------------------------- Etapa 4G
// Misma regla que el backend (ApelacionesStore): texto de 1 a 1000 caracteres
// tras eliminar los espacios del principio y del final.
export function validarJustificacion(texto) {
  if (typeof texto !== 'string') {
    return { valida: false, normalizada: '', longitud: 0, mensaje: 'Escribe una justificación.' }
  }
  const normalizada = texto.trim()
  const longitud = normalizada.length
  let mensaje = ''
  if (!longitud) mensaje = 'La justificación es obligatoria: no puede estar vacía ni tener solo espacios.'
  else if (longitud > MAX_JUSTIFICACION) {
    mensaje = `La justificación supera el máximo de ${MAX_JUSTIFICACION} caracteres (${longitud}).`
  }
  return { valida: !mensaje, normalizada, longitud, mensaje }
}

const detalleTexto = (err) => (typeof err?.detalle === 'string' ? err.detalle : '')
const detalleObjeto = (err) => (err?.detalle && typeof err.detalle === 'object' && !Array.isArray(err.detalle) ? err.detalle : null)

function sufijoEspera(err) {
  const s = err?.reintentarDespuesSegundos
  return s ? ` Podrás intentarlo de nuevo en ${formatearEspera(s)}.` : ''
}

// 404 de RUTA inexistente: FastAPI responde {"detail": "Not Found"} cuando el
// proceso en ejecución no tiene la ruta (backend anterior a esta versión). Es
// distinto del 404 de apelación inexistente ("Apelación no encontrada.").
const DETALLE_RUTA_INEXISTENTE = 'Not Found'
export const MENSAJE_BACKEND_DESACTUALIZADO =
  'El servidor en ejecución no ofrece esta operación (backend desactualizado). ' +
  'Reinícialo para cargar la versión actual.'

export function esRutaInexistente(err) {
  return err?.status === 404 && err?.detalle === DETALLE_RUTA_INEXISTENTE
}

// ¿El backend indica que la apelación ya no está pendiente?
export function estadoNoPendiente(err) {
  if (err?.status !== 409) return null
  const estado = detalleObjeto(err)?.estado
  return typeof estado === 'string' && estado !== 'PENDIENTE' ? estado : null
}

// Respuestas 429 de POST .../recomendacion (y .../analisis), según su origen real:
//   * detail.codigo_error = LIMITE_LLAMADAS_REALES | PRESUPUESTO_AGOTADO:
//     ControlProveedor (por proceso). Si detail.estado = FALLIDO, el análisis
//     se cortó a mitad; si no, se rechazó antes de contactar al proveedor.
//   * detail.limite = POR_APELACION | POR_HORA | POR_DIA: AnalisisStore.
//   * detail.limite = POR_MINUTO | GLOBAL_POR_HORA: limitador de frecuencia del
//     triaje (solo con texto libre; /recomendacion no hace triaje).
// Un 429 sin código reconocible recibe un mensaje genérico, sin atribuir causa.
export function mensajeLimite429(err) {
  const d = detalleObjeto(err)
  const espera = sufijoEspera(err)
  const codigo = d?.codigo_error ?? err?.codigoError
  if (codigo === 'LIMITE_LLAMADAS_REALES') {
    const corte = d?.estado === 'FALLIDO' ? 'El análisis se interrumpió: se' : 'Se'
    return (
      `${corte} alcanzó el límite de llamadas reales al proveedor de IA configurado para ` +
      'este proceso del servidor. Se restablece al reiniciar el backend; no es un límite de esta apelación.'
    )
  }
  if (codigo === 'PRESUPUESTO_AGOTADO') {
    return 'Se agotó el presupuesto estimado del proveedor de IA para este proceso del servidor.'
  }
  switch (d?.limite) {
    case 'POR_APELACION':
      return 'Esta apelación ya alcanzó el número máximo de análisis del agente (los intentos fallidos también cuentan).'
    case 'POR_HORA':
      return `Se alcanzó el límite horario de análisis del agente.${espera}`
    case 'POR_DIA':
      return `Se alcanzó el límite diario de análisis del agente.${espera}`
    case 'POR_MINUTO':
    case 'GLOBAL_POR_HORA':
      return `Demasiadas solicitudes al agente en poco tiempo.${espera}`
    default:
      return `El servidor rechazó la solicitud por un límite de uso.${espera}`
  }
}

export function mensajeErrorRecomendacion(err) {
  const d = detalleObjeto(err)
  const codigo = err?.codigoError ? ` (código ${err.codigoError})` : ''
  const manual = ' Puedes resolver la apelación manualmente.'
  if (esRutaInexistente(err)) return MENSAJE_BACKEND_DESACTUALIZADO
  switch (err?.status) {
    case 401:
    case 403:
    case 404:
      return mensajeErrorPanel(err)
    case 409: {
      const estado = estadoNoPendiente(err)
      if (estado) return `La apelación ya no está pendiente (estado: ${estado}).`
      return 'Ya hay un análisis en curso para esta apelación. Espera unos segundos y vuelve a intentarlo.'
    }
    case 429:
      return mensajeLimite429(err) + manual
    case 503:
      if (d?.resolucion_manual_disponible) return 'La recomendación asistida por IA no está disponible.' + manual
      return `El agente no está disponible en este momento${codigo}.${manual}`
    case 502:
      return `El análisis del agente no pudo completarse${codigo}. La apelación sigue pendiente.${manual}`
    default:
      if (err?.tipo === 'TIMEOUT') return 'El agente tardó demasiado en responder.' + manual
      return (err?.message || 'No se pudo obtener la recomendación.') + manual
  }
}

export function mensajeErrorResolucion(err) {
  if (esRutaInexistente(err)) return MENSAJE_BACKEND_DESACTUALIZADO
  switch (err?.status) {
    case 401:
    case 403:
    case 404:
      return mensajeErrorPanel(err)
    case 409: {
      const estado = estadoNoPendiente(err)
      if (estado === 'EXPIRADA') return 'La apelación expiró: la restricción ya no está vigente. No se registró ninguna decisión.'
      return detalleTexto(err) || 'La apelación ya fue resuelta por otra decisión. Se muestra su estado actual.'
    }
    case 422:
      return (
        detalleTexto(err) ||
        `Datos no válidos: la justificación debe tener entre 1 y ${MAX_JUSTIFICACION} caracteres y la decisión debe ser aprobar o rechazar.`
      )
    case 429:
      return `Demasiadas solicitudes.${sufijoEspera(err)}`
    case 503:
      return 'El área del moderador no está disponible en el servidor. No se registró ninguna decisión.'
    default:
      return err?.message || 'No se pudo registrar la decisión.'
  }
}

export const ETIQUETA_SUFICIENCIA = Object.freeze({
  SUFICIENTE: { texto: 'Evidencia suficiente', clase: 'badge-permitido' },
  LIMITADA: { texto: 'Evidencia limitada', clase: 'badge-advertencia' },
  INSUFICIENTE: { texto: 'Evidencia insuficiente', clase: 'badge-restringido' },
})

export function etiquetaSugerencia(decision) {
  if (decision === 'APROBAR') return 'Aprobar la apelación'
  if (decision === 'RECHAZAR') return 'Rechazar la apelación'
  return 'Sin decisión sugerida (evidencia insuficiente)'
}

// Estado ACTUAL de la restricción de la sesión apelante (campo
// `restriccion_actual` del detalle del moderador), distinto de la sanción
// histórica del incidente. Devuelve { activa, texto } o null si no hay datos.
//   * Sin restricción: tras una aprobación, la apelada se levantó.
//   * Vigente y es la apelada: sigue la misma sanción.
//   * Vigente y NO es la apelada: sanción posterior, no afectada.
export function describirRestriccionActual(restriccion, estadoApelacion, formatear = (f) => f) {
  if (!restriccion || typeof restriccion !== 'object') return null
  if (!restriccion.vigente) {
    return {
      activa: false,
      texto:
        estadoApelacion === 'APROBADA'
          ? 'Sin restricción activa. La sanción apelada se levantó al aprobar la apelación.'
          : 'Sin restricción activa en la sesión del usuario.',
    }
  }
  const hasta = formatear(restriccion.fecha_fin)
  return {
    activa: true,
    texto: restriccion.es_la_apelada
      ? `Restricción activa hasta ${hasta}: es la sanción apelada.`
      : `Restricción activa hasta ${hasta}: es una sanción posterior, no afectada por esta apelación.`,
  }
}

export function etiquetaDecision(decision) {
  if (decision === 'APROBADA') return 'Apelación aprobada'
  if (decision === 'RECHAZADA') return 'Apelación rechazada'
  return decision || '—'
}

// Valor de una evidencia verificada, siempre como texto (se muestra escapado).
export function formatearValorEvidencia(valor) {
  if (valor === null || valor === undefined) return 'null'
  if (typeof valor === 'string') return valor
  return JSON.stringify(valor)
}
