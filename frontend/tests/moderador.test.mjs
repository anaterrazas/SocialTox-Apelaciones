// Pruebas del panel del moderador (Etapa 4E). Sin red: fetch es un doble
// que imita el backend de la Etapa 4D.
//   node --test tests/moderador.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import {
  formatearEspera,
  formatearPorcentaje,
  mensajeErrorLogin,
  probabilidadesOrdenadas,
} from '../src/utils/moderador.js'
import { useModerador } from '../src/composables/useModerador.js'

const PASSWORD = 'contraseña-de-prueba-segura'
const CSRF = 'csrf-token-de-prueba-' + 'a'.repeat(20)
const SESION = {
  autenticado: true,
  moderador_id: 'mod-1',
  expira: '2026-12-06T14:00:00+00:00',
  csrf_token: CSRF,
}
const APELACION = {
  id: 'aaaaaaaa-1111-2222-3333-444444444444',
  incidente_id: 'inc-1',
  motivo: 'Era una cita',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-06T10:00:00+00:00',
  fecha_resolucion: null,
  moderador_id: null,
}
const DETALLE = {
  ...APELACION,
  incidente: {
    disponible: true,
    comentario: 'comentario original',
    categoria: 'OFG',
    probabilidades: { NO: 0.05, OFG: 0.9, OFP: 0.05 },
    margen: 0.85,
    numero_infraccion: 2,
    tipo_infraccion: 'DIRECTA',
    fecha_fin_restriccion: '2026-12-06T10:05:00+00:00',
    fecha_incidente: '2026-12-06T09:59:00+00:00',
  },
}

const json = (status, cuerpo, cabeceras = {}) =>
  new Response(JSON.stringify(cuerpo), { status, headers: cabeceras })
const vacia = (status) => new Response(null, { status })

// Backend 4D simulado: cookie (invisible para JS) + token CSRF en memoria.
function backend({ sesionInicial = false, csrfActual = CSRF } = {}) {
  const estado = { sesion: sesionInicial, csrf: csrfActual, pendientes: [APELACION], fallos: 0 }
  const llamadas = []
  const exigirSesion = (opciones) => {
    if (!estado.sesion) return json(401, { detail: 'No autorizado.' })
    if (opciones.headers?.['X-CSRF-Token'] !== estado.csrf) {
      return json(403, { detail: 'Solicitud no permitida.' })
    }
    return null
  }
  const rutas = {
    'GET /moderador/sesion': () =>
      estado.sesion
        ? json(200, { ...SESION, csrf_token: estado.csrf })
        : json(401, { detail: { autenticado: false, mensaje: 'No hay sesión de moderador.' } }),
    'POST /moderador/sesion': (o) => {
      const { password } = JSON.parse(o.body)
      if (password !== PASSWORD) return json(401, { detail: 'Credenciales no válidas.' })
      estado.sesion = true
      return json(200, { ...SESION, csrf_token: estado.csrf })
    },
    'DELETE /moderador/sesion': (o) => {
      const fallo = exigirSesion(o)
      if (fallo) return fallo
      estado.sesion = false
      return vacia(204)
    },
    'GET /moderador/apelaciones': (o) => exigirSesion(o) || json(200, estado.pendientes),
    [`GET /moderador/apelaciones/${APELACION.id}`]: (o) => exigirSesion(o) || json(200, DETALLE),
  }
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    alRestriccion: () => estado.restriccionesMarcadas++,
    fetchImpl: async (url, opciones) => {
      const clave = `${opciones.method || 'GET'} ${url.replace('http://api.test/api', '')}`
      llamadas.push({ clave, opciones })
      const manejador = estado.sobrescribir?.[clave] || rutas[clave]
      if (!manejador) throw new Error(`ruta no simulada: ${clave}`)
      return manejador(opciones)
    },
  })
  estado.restriccionesMarcadas = 0
  return { estado, llamadas, solicitarAPI }
}

function montar(opciones) {
  const b = backend(opciones)
  let ahora = 1_000_000
  const reloj = () => ahora
  const m = useModerador({ solicitarAPI: b.solicitarAPI, reloj })
  return { ...b, m, avanzar: (ms) => (ahora += ms) }
}
const esperar = () => new Promise((r) => setTimeout(r, 0))

// ------------------------------------------------------------- 1, 2: login
test('1. login correcto: sesión activa, lista cargada y CSRF solo en cabecera', async () => {
  const { m, llamadas } = montar()
  assert.equal(await m.iniciarSesion(PASSWORD), true)
  await esperar()
  assert.equal(m.autenticado.value, true)
  assert.deepEqual(m.sesion.value, { moderador_id: 'mod-1', expira: SESION.expira })
  assert.equal('csrf_token' in m.sesion.value, false) // el token no es estado visible
  const login = llamadas.find((l) => l.clave === 'POST /moderador/sesion')
  assert.equal(login.opciones.headers['Content-Type'], 'application/json')
  assert.equal('X-CSRF-Token' in login.opciones.headers, false)
  assert.deepEqual(m.pendientes.value, [APELACION])
})

test('2. contraseña incorrecta: mensaje genérico, sin sesión ni datos', async () => {
  const { m, llamadas } = montar()
  assert.equal(await m.iniciarSesion('otra-cualquiera'), false)
  assert.equal(m.autenticado.value, false)
  assert.equal(m.errorLogin.value, 'Contraseña incorrecta.')
  assert.equal(llamadas.some((l) => l.clave.includes('apelaciones')), false)
})

test('2. contraseña vacía: no se envía', async () => {
  const { m, llamadas } = montar()
  assert.equal(await m.iniciarSesion(''), false)
  assert.deepEqual(llamadas, [])
})

// ------------------------------------------------------------- 3, 4: recarga y expiración
test('3. sesión existente al recargar: GET /sesion recupera el token', async () => {
  const { m, llamadas } = montar({ sesionInicial: true })
  assert.equal(m.sesionVerificada.value, false)
  assert.equal(await m.verificarSesion(), true)
  assert.equal(m.sesionVerificada.value, true)
  await m.cargarPendientes()
  const lista = llamadas.find((l) => l.clave === 'GET /moderador/apelaciones')
  assert.equal(lista.opciones.headers['X-CSRF-Token'], CSRF)
})

test('3. sin sesión al recargar: formulario, sin error visible', async () => {
  const { m } = montar()
  assert.equal(await m.verificarSesion(), false)
  assert.equal(m.autenticado.value, false)
  assert.equal(m.errorSesion.value, '')
})

test('4. sesión expirada (401): se limpia todo y se pide acceso', async () => {
  const { m, estado } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  await m.seleccionar(APELACION.id)
  assert.ok(m.detalle.value)
  estado.sesion = false // expira en el servidor
  await m.cargarPendientes()
  assert.equal(m.autenticado.value, false)
  assert.deepEqual(m.pendientes.value, [])
  assert.equal(m.detalle.value, null)
  assert.equal(m.seleccionadaId.value, null)
  assert.match(m.errorSesion.value, /sesión de moderador terminó/)
})

// ------------------------------------------------------------- 5: logout
test('5. cierre de sesión: DELETE con CSRF y estado limpio', async () => {
  const { m, estado, llamadas } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  await m.cerrarSesion()
  const del = llamadas.find((l) => l.clave === 'DELETE /moderador/sesion')
  assert.equal(del.opciones.headers['X-CSRF-Token'], CSRF)
  assert.equal(estado.sesion, false) // revocada en el servidor
  assert.equal(m.autenticado.value, false)
  assert.deepEqual(m.pendientes.value, [])
  assert.equal(m.errorSesion.value, '')
})

test('5. si el servidor falla al cerrar, el estado local se limpia igual y se avisa', async () => {
  const { m, estado } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  estado.sobrescribir = { 'DELETE /moderador/sesion': () => json(503, { detail: 'x' }) }
  await m.cerrarSesion()
  assert.equal(m.autenticado.value, false)
  assert.match(m.errorSesion.value, /no está disponible/)
})

// ------------------------------------------------------------- 6, 7: CSRF
test('6. todas las operaciones protegidas envían X-CSRF-Token y la cookie', async () => {
  const { m, llamadas } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  await m.seleccionar(APELACION.id)
  await m.cerrarSesion()
  for (const l of llamadas) {
    assert.equal(l.opciones.credentials, 'include', l.clave)
    if (l.clave !== 'POST /moderador/sesion' && l.clave !== 'GET /moderador/sesion') {
      assert.equal(l.opciones.headers['X-CSRF-Token'], CSRF, l.clave)
    }
  }
})

test('7. token CSRF inválido (403): se renueva con GET /sesion y se reintenta una vez', async () => {
  const { m, estado, llamadas } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  estado.csrf = 'token-rotado-en-el-servidor' // el que tiene el cliente ya no vale
  await m.cargarPendientes()
  assert.equal(m.errorPendientes.value, '')
  assert.deepEqual(m.pendientes.value, [APELACION])
  const listas = llamadas.filter((l) => l.clave === 'GET /moderador/apelaciones')
  assert.equal(listas.at(-1).opciones.headers['X-CSRF-Token'], 'token-rotado-en-el-servidor')
})

test('7. 403 persistente: no hay bucle, un solo reintento y error visible', async () => {
  const { m, estado, llamadas } = montar()
  await m.iniciarSesion(PASSWORD)
  await esperar()
  const antes = llamadas.length
  estado.sobrescribir = { 'GET /moderador/apelaciones': () => json(403, { detail: 'Solicitud no permitida.' }) }
  await m.cargarPendientes()
  const nuevas = llamadas.slice(antes).map((l) => l.clave)
  assert.deepEqual(nuevas, ['GET /moderador/apelaciones', 'GET /moderador/sesion', 'GET /moderador/apelaciones'])
  assert.match(m.errorPendientes.value, /rechazada por seguridad/)
})

test('7. sin token en memoria no se hace ninguna operación protegida', async () => {
  const { m, llamadas } = montar()
  await m.cargarPendientes()
  await m.seleccionar(APELACION.id)
  assert.deepEqual(llamadas, [])
})

// ------------------------------------------------------------- 8: 401, 429, 503
test('8. login 429: respeta Retry-After y bloquea el formulario mientras dura', async () => {
  const { m, estado, llamadas, avanzar } = montar()
  estado.sobrescribir = {
    'POST /moderador/sesion': () =>
      json(429, { detail: 'Demasiados intentos. Inténtalo más tarde.' }, { 'Retry-After': '90' }),
  }
  assert.equal(await m.iniciarSesion(PASSWORD), false)
  assert.equal(m.segundosEspera.value, 90)
  assert.match(m.errorLogin.value, /Espera 1 min 30 s/)
  assert.equal(estado.restriccionesMarcadas, 0) // no es una restricción del usuario
  const enviados = llamadas.length
  avanzar(30_000)
  m.tic()
  assert.equal(m.segundosEspera.value, 60)
  assert.equal(await m.iniciarSesion(PASSWORD), false) // sigue bloqueado: no se envía
  assert.equal(llamadas.length, enviados)
  delete estado.sobrescribir
  avanzar(60_000)
  m.tic()
  assert.equal(m.segundosEspera.value, 0)
  assert.equal(await m.iniciarSesion(PASSWORD), true)
})

test('8. login 503: configuración ausente, sin parecer un fallo de conexión', async () => {
  const { m, estado } = montar()
  estado.sobrescribir = { 'POST /moderador/sesion': () => json(503, { detail: 'Servicio no disponible.' }) }
  await m.iniciarSesion(PASSWORD)
  assert.match(m.errorLogin.value, /no está configurado en el servidor/)
  assert.doesNotMatch(m.errorLogin.value, /conectar/)
})

test('8. error real de conexión en el login', async () => {
  const { m, estado } = montar()
  estado.sobrescribir = {
    'POST /moderador/sesion': () => {
      throw new TypeError('fetch failed')
    },
  }
  await m.iniciarSesion(PASSWORD)
  assert.match(m.errorLogin.value, /No se pudo conectar con FastAPI/)
})

test('8. 503 al comprobar la sesión se muestra (no es "sin sesión")', async () => {
  const { m, estado } = montar()
  estado.sobrescribir = { 'GET /moderador/sesion': () => json(503, { detail: 'Servicio no disponible.' }) }
  assert.equal(await m.verificarSesion(), false)
  assert.match(m.errorSesion.value, /no está disponible en el servidor/)
})

test('mensajes de login para cada código', () => {
  assert.equal(mensajeErrorLogin({ status: 401 }), 'Contraseña incorrecta.')
  assert.match(mensajeErrorLogin({ status: 429 }), /Inténtalo más tarde/)
  assert.match(mensajeErrorLogin({ status: 403 }), /origen/)
  assert.equal(formatearEspera(5), '5 s')
  assert.equal(formatearEspera(125), '2 min 05 s')
})

// ------------------------------------------------------------- 9, 10, 11: panel
test('9. lista de pendientes', async () => {
  const { m } = montar({ sesionInicial: true })
  await m.verificarSesion()
  const promesa = m.cargarPendientes()
  assert.equal(m.cargandoPendientes.value, true)
  await promesa
  assert.equal(m.cargandoPendientes.value, false)
  assert.equal(m.pendientesCargadas.value, true)
  assert.deepEqual(m.pendientes.value, [APELACION])
})

test('10. detalle de una apelación con incidente y clasificación', async () => {
  const { m } = montar({ sesionInicial: true })
  await m.verificarSesion()
  const promesa = m.seleccionar(APELACION.id)
  assert.equal(m.cargandoDetalle.value, true)
  await promesa
  assert.equal(m.seleccionadaId.value, APELACION.id)
  assert.deepEqual(m.detalle.value, DETALLE)
  assert.deepEqual(
    probabilidadesOrdenadas(DETALLE.incidente.probabilidades).map((p) => p.categoria),
    ['OFG', 'NO', 'OFP'],
  )
  assert.equal(formatearPorcentaje(0.85), '85.00 %')
  assert.equal(formatearPorcentaje(null), '—')
})

test('10. detalle inexistente: 404 comprensible sin cerrar la sesión', async () => {
  const { m, estado } = montar({ sesionInicial: true })
  await m.verificarSesion()
  estado.sobrescribir = { 'GET /moderador/apelaciones/otra': () => json(404, { detail: 'Apelación no encontrada.' }) }
  await m.seleccionar('otra')
  assert.equal(m.errorDetalle.value, 'La apelación ya no existe.')
  assert.equal(m.autenticado.value, true)
})

test('10. si la seleccionada ya no está pendiente, se deselecciona al actualizar', async () => {
  const { m, estado } = montar({ sesionInicial: true })
  await m.verificarSesion()
  await m.seleccionar(APELACION.id)
  estado.pendientes = []
  await m.cargarPendientes()
  assert.equal(m.seleccionadaId.value, null)
  assert.equal(m.detalle.value, null)
})

test('11. estado sin apelaciones', async () => {
  const { m, estado } = montar({ sesionInicial: true })
  estado.pendientes = []
  await m.verificarSesion()
  await m.cargarPendientes()
  assert.deepEqual(m.pendientes.value, [])
  assert.equal(m.pendientesCargadas.value, true)
  assert.equal(m.errorPendientes.value, '')
})

// ------------------------------------------------------------- 12: protección
test('12. sin sesión no se solicita ningún dato del área del moderador', async () => {
  const { m, llamadas } = montar()
  await m.verificarSesion()
  await m.cargarPendientes()
  await m.seleccionar(APELACION.id)
  assert.deepEqual(
    llamadas.map((l) => l.clave),
    ['GET /moderador/sesion'],
  )
})

// ------------------------------------------------------------- 13: almacenamiento
test('13. nada se guarda en almacenamiento persistente durante el flujo', async () => {
  const escrituras = []
  const espia = { setItem: (k, v) => escrituras.push([k, v]), getItem: () => null, removeItem() {}, clear() {} }
  globalThis.localStorage = espia
  globalThis.sessionStorage = espia
  let cookieJs = ''
  globalThis.document = {
    get cookie() {
      return cookieJs
    },
    set cookie(v) {
      cookieJs += v
    },
  }
  try {
    const { m } = montar()
    await m.iniciarSesion(PASSWORD)
    await esperar()
    await m.seleccionar(APELACION.id)
    await m.cerrarSesion()
    assert.deepEqual(escrituras, [])
    assert.equal(cookieJs, '')
    // El estado expuesto nunca contiene la contraseña ni el token.
    const expuesto = JSON.stringify({ sesion: m.sesion.value, error: m.errorLogin.value })
    assert.equal(expuesto.includes(PASSWORD), false)
    assert.equal(expuesto.includes(CSRF), false)
  } finally {
    delete globalThis.localStorage
    delete globalThis.sessionStorage
    delete globalThis.document
  }
})

test('13. el código del frontend no usa almacenamiento persistente ni el token Bearer', () => {
  const raiz = fileURLToPath(new URL('../src', import.meta.url))
  const archivos = []
  const recorrer = (dir) => {
    for (const nombre of readdirSync(dir)) {
      const ruta = join(dir, nombre)
      if (statSync(ruta).isDirectory()) recorrer(ruta)
      else if (/\.(js|vue)$/.test(nombre)) archivos.push(ruta)
    }
  }
  recorrer(raiz)
  assert.ok(archivos.length > 10)
  for (const archivo of archivos) {
    const texto = readFileSync(archivo, 'utf8')
    // Usos reales (no menciones en comentarios que explican que no se usan).
    for (const prohibido of [
      /localStorage\s*[.[]/,
      /sessionStorage\s*[.[]/,
      /document\.cookie/,
      /['"`]Bearer\s/,
      /['"`]?Authorization['"`]?\s*:/,
      /v-html/,
    ]) {
      assert.doesNotMatch(texto, prohibido, `${archivo}: ${prohibido}`)
    }
  }
})
