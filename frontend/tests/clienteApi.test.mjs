// Pruebas del cliente HTTP (sin dependencias): node --test tests/
// No hay red: fetch se sustituye por un doble de prueba.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  ErrorApi,
  MENSAJE_RESTRICCION,
  MENSAJE_SIN_CONEXION,
  MENSAJE_TIMEOUT,
  TIMEOUT_PREDETERMINADO_MS,
  crearSolicitarAPI,
} from '../src/utils/clienteApi.js'

function respuesta(status, cuerpo, cabeceras = {}) {
  const texto = cuerpo === undefined ? 'no es json' : JSON.stringify(cuerpo)
  return new Response(texto, { status, headers: cabeceras })
}

function montar(fetchImpl) {
  const conexion = []
  const restricciones = []
  const llamadas = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    alCambiarConexion: (v) => conexion.push(v),
    alRestriccion: (d) => restricciones.push(d),
    fetchImpl: async (url, opciones) => {
      llamadas.push({ url, opciones })
      return fetchImpl(url, opciones)
    },
  })
  return { solicitarAPI, conexion, restricciones, llamadas }
}

const RESTRICCION = {
  estado: 'RESTRINGIDO',
  tiempo_restante_segundos: 60,
  fecha_fin: '2030-01-01T00:00:00+00:00',
  mensaje: 'Tienes una restricción activa.',
}

// ---------------------------------------------------------------- compatibilidad
test('éxito: devuelve el JSON, envía cookies y marca conectado', async () => {
  const c = montar(async () => respuesta(200, { estado: 'ACTIVO' }))
  const datos = await c.solicitarAPI('/sesion')
  assert.deepEqual(datos, { estado: 'ACTIVO' })
  assert.equal(c.llamadas[0].url, 'http://api.test/api/sesion')
  assert.equal(c.llamadas[0].opciones.credentials, 'include')
  assert.deepEqual(c.conexion, [true])
})

test('las opciones de fetch se conservan y las propias no llegan a fetch', async () => {
  const c = montar(async () => respuesta(200, { ok: 1 }))
  await c.solicitarAPI('/analizar', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{"comentario":"x"}',
    tratar429ComoRestriccion: false,
    devolverDetalle: true,
    timeoutMs: 5000,
  })
  const o = c.llamadas[0].opciones
  assert.equal(o.method, 'POST')
  assert.equal(o.body, '{"comentario":"x"}')
  assert.deepEqual(o.headers, { 'Content-Type': 'application/json' })
  for (const clave of ['tratar429ComoRestriccion', 'devolverDetalle', 'timeoutMs']) {
    assert.equal(clave in o, false, clave)
  }
  assert.ok(o.signal instanceof AbortSignal)
})

// ---------------------------------------------------------------- 429
test('429 por defecto: igual que antes (restricción + mensaje del backend)', async () => {
  const c = montar(async () => respuesta(429, { detail: RESTRICCION }))
  await assert.rejects(c.solicitarAPI('/analizar', { method: 'POST' }), (err) => {
    assert.equal(err.constructor, Error) // sin devolverDetalle: Error simple, como antes
    assert.equal(err.message, RESTRICCION.mensaje)
    return true
  })
  assert.deepEqual(c.restricciones, [{ ...RESTRICCION, estado: 'RESTRINGIDO' }])
  assert.deepEqual(c.conexion, [true])
})

test('429 por defecto con detalle de texto: mensaje genérico y sin actualizar restricción', async () => {
  const c = montar(async () => respuesta(429, { detail: 'Se alcanzó el máximo.' }))
  await assert.rejects(c.solicitarAPI('/x'), { message: MENSAJE_RESTRICCION })
  assert.deepEqual(c.restricciones, [])
})

test('tratar429ComoRestriccion: false no provoca un falso bloqueo', async () => {
  const cuota = { limite: 'POR_HORA', mensaje: 'Se alcanzó el límite de análisis.' }
  const c = montar(async () => respuesta(429, { detail: cuota }, { 'Retry-After': '120' }))
  await assert.rejects(
    c.solicitarAPI('/moderador/apelaciones/a/analisis', {
      method: 'POST',
      tratar429ComoRestriccion: false,
      devolverDetalle: true,
    }),
    (err) => {
      assert.ok(err instanceof ErrorApi)
      assert.equal(err.message, cuota.mensaje)
      assert.equal(err.status, 429)
      assert.deepEqual(err.detalle, cuota)
      assert.equal(err.reintentarDespuesSegundos, 120)
      return true
    },
  )
  assert.deepEqual(c.restricciones, []) // nunca se marca la sesión como restringida
})

test('429 de apelaciones con detalle de texto y sin restricción', async () => {
  const c = montar(async () => respuesta(429, { detail: 'Se alcanzó el máximo de apelaciones de la sesión.' }))
  await assert.rejects(c.solicitarAPI('/apelaciones', { tratar429ComoRestriccion: false }), {
    message: 'Se alcanzó el máximo de apelaciones de la sesión.',
  })
  assert.deepEqual(c.restricciones, [])
})

// ---------------------------------------------------------------- devolverDetalle
test('devolverDetalle conserva codigo_error, detail y mensaje', async () => {
  const detail = {
    estado: 'FALLIDO',
    codigo_error: 'LIMITE_ITERACIONES',
    mensaje: 'El análisis no pudo completarse. La apelación sigue PENDIENTE.',
    analisis: { estado: 'FALLIDO', intento: 1 },
  }
  const c = montar(async () => respuesta(502, { detail }))
  await assert.rejects(c.solicitarAPI('/x', { devolverDetalle: true }), (err) => {
    assert.ok(err instanceof ErrorApi)
    assert.ok(err instanceof Error)
    assert.equal(err.tipo, 'HTTP')
    assert.equal(err.status, 502)
    assert.equal(err.codigoError, 'LIMITE_ITERACIONES')
    assert.deepEqual(err.detalle, detail)
    assert.equal(err.message, detail.mensaje)
    return true
  })
})

test('sin devolverDetalle el error es el mismo Error simple de antes', async () => {
  const c = montar(async () => respuesta(404, { detail: 'Apelación no encontrada.' }))
  await assert.rejects(c.solicitarAPI('/x'), (err) => {
    assert.equal(err.constructor, Error)
    assert.equal(err.message, 'Apelación no encontrada.')
    assert.equal(err.status, undefined)
    return true
  })
})

test('error HTTP sin detail usa el mensaje genérico de siempre', async () => {
  const c = montar(async () => respuesta(400, {}))
  await assert.rejects(c.solicitarAPI('/x'), { message: 'El backend respondió con error 400.' })
})

test('200 sin JSON sigue siendo un error de respuesta inválida', async () => {
  const c = montar(async () => respuesta(200, undefined))
  await assert.rejects(c.solicitarAPI('/x', { devolverDetalle: true }), (err) => {
    assert.equal(err.message, 'La API no devolvió una respuesta JSON válida.')
    assert.equal(err.tipo, 'RESPUESTA_INVALIDA')
    return true
  })
})

// ---------------------------------------------------------------- 503 / conexión
test('un 503 del agente NO marca el backend como desconectado', async () => {
  const c = montar(async () => respuesta(503, { detail: 'El agente no está disponible.' }))
  await assert.rejects(c.solicitarAPI('/x', { devolverDetalle: true }), (err) => {
    assert.equal(err.tipo, 'HTTP')
    assert.equal(err.status, 503)
    assert.equal(err.message, 'El agente no está disponible.')
    return true
  })
  assert.deepEqual(c.conexion, [true])
})

test('un 500 con JSON del backend tampoco se trata como desconexión', async () => {
  const c = montar(async () => respuesta(500, { detail: 'Error interno.' }))
  await assert.rejects(c.solicitarAPI('/x'))
  assert.deepEqual(c.conexion, [true])
})

test('un 5xx sin JSON (proxy sin backend) sí cuenta como desconexión', async () => {
  const c = montar(async () => respuesta(502, undefined))
  await assert.rejects(c.solicitarAPI('/x', { devolverDetalle: true }), (err) => {
    assert.equal(err.tipo, 'CONEXION')
    return true
  })
  assert.deepEqual(c.conexion, [false])
})

test('un error real de conexión se sigue detectando', async () => {
  const c = montar(async () => {
    throw new TypeError('fetch failed')
  })
  await assert.rejects(c.solicitarAPI('/sesion'), (err) => {
    assert.equal(err.constructor, Error)
    assert.equal(err.message, MENSAJE_SIN_CONEXION)
    return true
  })
  assert.deepEqual(c.conexion, [false])
})

test('error de conexión con devolverDetalle indica el tipo', async () => {
  const c = montar(async () => {
    throw new TypeError('fetch failed')
  })
  await assert.rejects(c.solicitarAPI('/x', { devolverDetalle: true }), (err) => {
    assert.ok(err instanceof ErrorApi)
    assert.equal(err.tipo, 'CONEXION')
    assert.equal(err.status, null)
    return true
  })
})

// ---------------------------------------------------------------- timeout
function fetchQueRespetaAbort(_url, { signal }) {
  return new Promise((_, rechazar) => {
    signal.addEventListener('abort', () => rechazar(signal.reason))
  })
}

test('timeoutMs corta la solicitud con el mensaje de siempre', async () => {
  const c = montar(fetchQueRespetaAbort)
  await assert.rejects(c.solicitarAPI('/x', { timeoutMs: 20, devolverDetalle: true }), (err) => {
    assert.equal(err.message, MENSAJE_TIMEOUT)
    assert.equal(err.tipo, 'TIMEOUT')
    return true
  })
  assert.deepEqual(c.conexion, [false]) // como antes
})

test('timeoutMs mayor permite respuestas lentas', async () => {
  const c = montar(
    () => new Promise((resolver) => setTimeout(() => resolver(respuesta(200, { ok: true })), 50)),
  )
  assert.deepEqual(await c.solicitarAPI('/x', { timeoutMs: 1000 }), { ok: true })
})

test('el timeout predeterminado sigue siendo 30 s', async () => {
  assert.equal(TIMEOUT_PREDETERMINADO_MS, 30000)
  const original = AbortSignal.timeout
  const pedidos = []
  AbortSignal.timeout = (ms) => {
    pedidos.push(ms)
    return original.call(AbortSignal, ms)
  }
  try {
    const c = montar(async () => respuesta(200, { ok: true }))
    await c.solicitarAPI('/x')
    await c.solicitarAPI('/x', { timeoutMs: 180000 })
  } finally {
    AbortSignal.timeout = original
  }
  assert.deepEqual(pedidos, [30000, 180000])
})
