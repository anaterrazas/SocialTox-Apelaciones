// Lógica pura de las apelaciones del USUARIO (sin Vue): validación, estados,
// mensajes de error y llamadas a la API. Se prueba con `node --test`.
//
// El backend es la autoridad: decide qué incidente se apela (desde la cookie
// de sesión) y si la restricción puede apelarse. Aquí solo se valida el motivo
// para evitar envíos inútiles y se traducen sus respuestas.

export const MAX_MOTIVO = 1000

// Insignias: reutilizan las clases existentes (decision-badge + badge-*).
export const ESTADOS_APELACION = {
  PENDIENTE: {
    etiqueta: 'Pendiente',
    clase: 'badge-advertencia',
    descripcion: 'Un moderador revisará tu apelación.',
  },
  APROBADA: {
    etiqueta: 'Aprobada',
    clase: 'badge-permitido',
    descripcion: 'Un moderador aceptó tu apelación y levantó la restricción.',
  },
  RECHAZADA: {
    etiqueta: 'Rechazada',
    clase: 'badge-restringido',
    descripcion: 'Un moderador revisó tu apelación y mantuvo la restricción.',
  },
  EXPIRADA: {
    etiqueta: 'Expirada',
    clase: '',
    descripcion: 'La restricción terminó antes de que se resolviera la apelación.',
  },
}

export function infoEstado(estado) {
  return (
    ESTADOS_APELACION[estado] || {
      etiqueta: String(estado || 'Desconocido'),
      clase: '',
      descripcion: 'Estado no reconocido.',
    }
  )
}

// Devuelve el mensaje de error del motivo, o '' si es válido.
export function validarMotivo(motivo) {
  const texto = typeof motivo === 'string' ? motivo.trim() : ''
  if (!texto) return 'Escribe el motivo de tu apelación.'
  if (texto.length > MAX_MOTIVO) {
    return `El motivo no puede superar ${MAX_MOTIVO} caracteres (tiene ${texto.length}).`
  }
  return ''
}

// Mensaje comprensible a partir de un ErrorApi (devolverDetalle: true).
export function mensajeErrorApelacion(err) {
  const status = err?.status
  const detalle = typeof err?.detalle === 'string' ? err.detalle : ''
  if (status === 409) {
    return `No se puede presentar la apelación: ${detalle || 'la restricción no puede apelarse.'}`
  }
  if (status === 429) {
    return `Has alcanzado el límite de apelaciones de esta sesión. ${detalle}`.trim()
  }
  if (status === 422) {
    // Puede ser el mensaje del servidor o la lista de validación de FastAPI.
    return detalle || 'El motivo no es válido. Revisa el texto e inténtalo de nuevo.'
  }
  if (status === 404) return 'La apelación no existe o no pertenece a tu sesión.'
  return err?.message || 'No se pudo completar la operación.'
}

export function formatearFecha(iso) {
  const fecha = Date.parse(iso || '')
  return Number.isFinite(fecha) ? new Date(fecha).toLocaleString('es-BO') : '—'
}

// Causa de una apelación EXPIRADA (código motivo_expiracion del backend).
// Una EXPIRADA nunca es una decisión humana: no tiene moderador ni justificación.
export const MOTIVOS_EXPIRACION = Object.freeze({
  RESTRICCION_VENCIDA:
    'La sanción apelada cumplió su duración antes de que un moderador resolviera la apelación.',
  RESTRICCION_REEMPLAZADA:
    'Una sanción posterior reemplazó a la apelada antes de que un moderador resolviera la apelación.',
  RESTRICCION_NO_VIGENTE:
    'La sanción apelada dejó de estar vigente antes de que un moderador resolviera la apelación.',
})
const MOTIVO_EXPIRACION_GENERICO = 'Venció sin decisión humana.'

// Datos de expiración listos para mostrar, o null si no es EXPIRADA.
//   * motivo: explicación (genérica si el backend no aportó un código conocido);
//   * fechaExpiracion: momento real de la expiración, o null si no se conoce
//     (nunca se sustituye por otra fecha);
//   * fechaRegistro: cuándo el sistema registró la expiración (fecha_resolucion).
export function describirExpiracion(apelacion, formatear = formatearFecha) {
  if (apelacion?.estado !== 'EXPIRADA') return null
  return {
    motivo: MOTIVOS_EXPIRACION[apelacion.motivo_expiracion] || MOTIVO_EXPIRACION_GENERICO,
    fechaExpiracion: apelacion.fecha_expiracion ? formatear(apelacion.fecha_expiracion) : null,
    fechaRegistro: apelacion.fecha_resolucion ? formatear(apelacion.fecha_resolucion) : null,
  }
}

// Relaciona los análisis de esta página con las apelaciones de la sesión
// (GET /api/apelaciones, ya aislado por cookie) mediante incidente_id. No
// crea análisis ni duplica comentarios: devuelve un Map incidente_id ->
// { id, estado, numero }, donde numero es el mismo orden que ve el usuario
// en «Mis apelaciones» (1 = la más antigua). Sin incidente_id no hay relación.
export function indexarApelacionesPorIncidente(apelaciones) {
  const indice = new Map()
  if (!Array.isArray(apelaciones)) return indice
  apelaciones.forEach((a, i) => {
    if (a && typeof a.incidente_id === 'string' && a.incidente_id && typeof a.id === 'string') {
      indice.set(a.incidente_id, { id: a.id, estado: a.estado, numero: i + 1 })
    }
  })
  return indice
}

// Opciones comunes: los 429 de apelaciones son límites, no restricciones.
const OPCIONES = { tratar429ComoRestriccion: false, devolverDetalle: true }

export function crearServicioApelaciones(solicitarAPI) {
  return {
    crear(motivo) {
      return solicitarAPI('/apelaciones', {
        ...OPCIONES,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ motivo: motivo.trim() }),
      })
    },
    async listar() {
      const datos = await solicitarAPI('/apelaciones', OPCIONES)
      if (!Array.isArray(datos)) throw new Error('La API devolvió un formato de apelaciones inesperado.')
      return datos
    },
    detalle(id) {
      return solicitarAPI(`/apelaciones/${encodeURIComponent(id)}`, OPCIONES)
    },
  }
}
