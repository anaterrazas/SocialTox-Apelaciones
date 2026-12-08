// Cliente HTTP de SocialTOX (lógica pura, sin Vue) para poder probarlo con
// `node --test`. useSocialTox.js lo usa a través de solicitarAPI.
//
// Opciones propias (además de las de fetch):
//   tratar429ComoRestriccion (true por defecto): un 429 se interpreta como
//     restricción de la sesión, igual que antes. Las llamadas de apelaciones o
//     del agente deben pasar false: sus 429 son cuotas, no restricciones.
//   devolverDetalle (false por defecto): el error lanzado es un ErrorApi con
//     status, detalle, codigoError, reintentarDespuesSegundos y tipo.
//   timeoutMs (30000 por defecto): tiempo máximo de la solicitud.

export const TIMEOUT_PREDETERMINADO_MS = 30000

export const MENSAJE_SIN_CONEXION =
  'No se pudo conectar con FastAPI. Comprueba que funcione en http://localhost:8001.'
export const MENSAJE_TIMEOUT =
  'El servidor tardó demasiado. Comprueba el estado de sesión antes de reintentar.'
export const MENSAJE_RESTRICCION = 'Tienes una restricción activa.'

export class ErrorApi extends Error {
  constructor(mensaje, { tipo, status = null, detalle = null, reintentarDespuesSegundos = null } = {}) {
    super(mensaje)
    this.name = 'ErrorApi'
    this.tipo = tipo // 'CONEXION' | 'TIMEOUT' | 'HTTP' | 'RESPUESTA_INVALIDA'
    this.status = status
    this.detalle = detalle
    this.codigoError =
      detalle && typeof detalle === 'object' && typeof detalle.codigo_error === 'string'
        ? detalle.codigo_error
        : null
    this.reintentarDespuesSegundos = reintentarDespuesSegundos
  }
}

function segundosDeReintento(respuesta) {
  const valor = Number.parseInt(respuesta.headers?.get?.('Retry-After') ?? '', 10)
  return Number.isFinite(valor) && valor >= 0 ? valor : null
}

// ¿La respuesta viene realmente del backend? FastAPI siempre responde JSON;
// un 5xx sin JSON (p. ej. el proxy de Vite sin backend) es un fallo de conexión.
function backendRespondio(status, datos) {
  return status < 500 || datos !== null
}

export function crearSolicitarAPI({
  apiUrl,
  alCambiarConexion = () => {},
  alRestriccion = () => {},
  fetchImpl = (...args) => fetch(...args),
}) {
  return async function solicitarAPI(ruta, opciones = {}) {
    const {
      tratar429ComoRestriccion = true,
      devolverDetalle = false,
      timeoutMs = TIMEOUT_PREDETERMINADO_MS,
      ...opcionesFetch
    } = opciones
    const fallar = (mensaje, extra) => {
      throw devolverDetalle ? new ErrorApi(mensaje, extra) : new Error(mensaje)
    }

    let respuesta
    try {
      respuesta = await fetchImpl(`${apiUrl}${ruta}`, {
        ...opcionesFetch,
        credentials: 'include',
        signal: AbortSignal.timeout(timeoutMs),
      })
    } catch (err) {
      alCambiarConexion(false)
      const esTimeout = err?.name === 'TimeoutError'
      fallar(esTimeout ? MENSAJE_TIMEOUT : MENSAJE_SIN_CONEXION, {
        tipo: esTimeout ? 'TIMEOUT' : 'CONEXION',
      })
    }

    const datos = await respuesta.json().catch(() => null)
    const conectado = backendRespondio(respuesta.status, datos)
    alCambiarConexion(conectado)
    const detalle = datos?.detail ?? null
    const extra = {
      tipo: conectado ? 'HTTP' : 'CONEXION',
      status: respuesta.status,
      detalle,
      reintentarDespuesSegundos: segundosDeReintento(respuesta),
    }

    if (respuesta.status === 429 && tratar429ComoRestriccion) {
      if (detalle && typeof detalle === 'object') alRestriccion({ ...detalle, estado: 'RESTRINGIDO' })
      fallar(detalle?.mensaje || MENSAJE_RESTRICCION, extra)
    }
    if (!respuesta.ok) {
      fallar(
        typeof detalle === 'string'
          ? detalle
          : detalle?.mensaje || `El backend respondió con error ${respuesta.status}.`,
        extra,
      )
    }
    if (!datos) {
      fallar('La API no devolvió una respuesta JSON válida.', { ...extra, tipo: 'RESPUESTA_INVALIDA' })
    }
    return datos
  }
}
