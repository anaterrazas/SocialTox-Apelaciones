// Pruebas de las apelaciones del usuario (Etapa 4C), sin dependencias nuevas
// y sin red: fetch siempre es un doble de prueba.
//   node --test tests/apelaciones.test.mjs
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ref } from 'vue'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import {
  ESTADOS_APELACION,
  MAX_MOTIVO,
  crearServicioApelaciones,
  infoEstado,
  mensajeErrorApelacion,
  validarMotivo,
} from '../src/utils/apelaciones.js'
import { useApelaciones } from '../src/composables/useApelaciones.js'

// ------------------------------------------------------------------ dobles
const APELACION = {
  id: '11111111-2222-3333-4444-555555555555',
  incidente_id: 'inc-1',
  motivo: 'Era una cita textual, no un insulto.',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-06T10:00:00+00:00',
  fecha_resolucion: null,
}

function json(status, cuerpo, cabeceras = {}) {
  return new Response(JSON.stringify(cuerpo), { status, headers: cabeceras })
}

// Backend simulado: rutas -> función (opciones) => Response.
function montar(rutas, { bloqueado = true, sesionLista = true } = {}) {
  const llamadas = []
  const restricciones = []
  const conexion = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    alCambiarConexion: (v) => conexion.push(v),
    alRestriccion: (d) => restricciones.push(d),
    fetchImpl: async (url, opciones) => {
      const ruta = url.replace('http://api.test/api', '')
      const clave = `${opciones.method || 'GET'} ${ruta}`
      llamadas.push({ clave, opciones })
      const manejador = rutas[clave]
      if (!manejador) throw new Error(`ruta no simulada: ${clave}`)
      return manejador(opciones)
    },
  })
  const estado = {
    bloqueado: ref(bloqueado),
    sesionLista: ref(sesionLista),
  }
  const ap = useApelaciones({ solicitarAPI, ...estado })
  return { ap, llamadas, restricciones, conexion, ...estado }
}

const esperar = () => new Promise((r) => setTimeout(r, 0))

// ------------------------------------------------------------------ 2. validación
test('2. motivo vacío o de solo espacios no es válido', () => {
  assert.equal(validarMotivo(''), 'Escribe el motivo de tu apelación.')
  assert.equal(validarMotivo('   \n '), 'Escribe el motivo de tu apelación.')
  assert.equal(validarMotivo(undefined), 'Escribe el motivo de tu apelación.')
})

test('2. motivo de más de 1000 caracteres no es válido; 1000 exactos sí', () => {
  assert.equal(MAX_MOTIVO, 1000)
  assert.equal(validarMotivo('a'.repeat(1000)), '')
  assert.match(validarMotivo('a'.repeat(1001)), /no puede superar 1000 caracteres \(tiene 1001\)/)
})

test('2. con motivo inválido no se envía nada al backend', async () => {
  const m = montar({})
  for (const motivo of ['', '   ', 'x'.repeat(1001)]) {
    m.ap.motivo.value = motivo
    assert.equal(m.ap.puedeEnviar.value, false)
    assert.equal(await m.ap.presentarApelacion(), false)
    assert.ok(m.ap.errorEnvio.value)
  }
  assert.deepEqual(m.llamadas, [])
})

// ------------------------------------------------------------------ 1. presentación
test('1. presentación correcta: POST {motivo}, mensaje de éxito y lista actualizada', async () => {
  const m = montar({
    'POST /apelaciones': () => json(201, APELACION),
    'GET /apelaciones': () => json(200, [APELACION]),
  })
  m.ap.motivo.value = `  ${APELACION.motivo}  `
  assert.equal(m.ap.puedeEnviar.value, true)
  const promesa = m.ap.presentarApelacion()
  assert.equal(m.ap.enviando.value, true) // 8. estado de carga
  assert.equal(await promesa, true)
  assert.equal(m.ap.enviando.value, false)
  await esperar()

  const post = m.llamadas.find((l) => l.clave === 'POST /apelaciones')
  assert.deepEqual(JSON.parse(post.opciones.body), { motivo: APELACION.motivo }) // solo el motivo
  assert.equal(post.opciones.headers['Content-Type'], 'application/json')
  assert.match(m.ap.exitoEnvio.value, /PENDIENTE/)
  assert.equal(m.ap.errorEnvio.value, '')
  assert.equal(m.ap.motivo.value, '') // se limpia el formulario
  assert.deepEqual(m.ap.apelaciones.value, [APELACION])
  assert.equal(m.ap.hayPendiente.value, true)
  assert.equal(m.ap.puedeApelar.value, false) // ya hay una pendiente
})

test('el cuerpo nunca incluye identificadores de sesión ni de incidente', async () => {
  const m = montar({
    'POST /apelaciones': () => json(201, APELACION),
    'GET /apelaciones': () => json(200, [APELACION]),
  })
  m.ap.motivo.value = 'motivo suficiente'
  await m.ap.presentarApelacion()
  const cuerpo = JSON.parse(m.llamadas[0].opciones.body)
  assert.deepEqual(Object.keys(cuerpo), ['motivo'])
})

// ------------------------------------------------------------------ 3. 409
test('3. un 409 muestra el motivo del backend y refresca la lista', async () => {
  const m = montar({
    'POST /apelaciones': () => json(409, { detail: 'Esta restricción ya tiene una apelación.' }),
    'GET /apelaciones': () => json(200, []),
  })
  m.ap.motivo.value = 'motivo suficiente'
  assert.equal(await m.ap.presentarApelacion(), false)
  assert.equal(
    m.ap.errorEnvio.value,
    'No se puede presentar la apelación: Esta restricción ya tiene una apelación.',
  )
  assert.equal(m.ap.motivo.value, 'motivo suficiente') // no se pierde el texto
  await esperar()
  assert.ok(m.llamadas.some((l) => l.clave === 'GET /apelaciones'))
})

// ------------------------------------------------------------------ 4. 429
test('4. un 429 muestra el límite sin marcar al usuario como restringido', async () => {
  const m = montar({
    'POST /apelaciones': () =>
      json(429, { detail: 'Se alcanzó el máximo de apelaciones de la sesión.' }),
  })
  m.ap.motivo.value = 'motivo suficiente'
  assert.equal(await m.ap.presentarApelacion(), false)
  assert.equal(
    m.ap.errorEnvio.value,
    'Has alcanzado el límite de apelaciones de esta sesión. Se alcanzó el máximo de apelaciones de la sesión.',
  )
  assert.deepEqual(m.restricciones, []) // sin falso bloqueo
  const post = m.llamadas[0]
  assert.equal('tratar429ComoRestriccion' in post.opciones, false) // no llega a fetch
})

test('4. aunque el 429 traiga un objeto, no se toca la restricción', async () => {
  const m = montar({
    'POST /apelaciones': () => json(429, { detail: { estado: 'X', mensaje: 'Límite.' } }),
  })
  m.ap.motivo.value = 'motivo suficiente'
  await m.ap.presentarApelacion()
  assert.deepEqual(m.restricciones, [])
})

// ------------------------------------------------------------------ 422
test('422 con mensaje del servidor o con la lista de validación de FastAPI', async () => {
  assert.equal(
    mensajeErrorApelacion({ status: 422, detalle: 'El motivo debe tener entre 1 y 1000 caracteres.' }),
    'El motivo debe tener entre 1 y 1000 caracteres.',
  )
  const m = montar({
    'POST /apelaciones': () =>
      json(422, { detail: [{ loc: ['body', 'motivo'], msg: 'Field required' }] }),
  })
  m.ap.motivo.value = 'motivo suficiente'
  await m.ap.presentarApelacion()
  assert.equal(m.ap.errorEnvio.value, 'El motivo no es válido. Revisa el texto e inténtalo de nuevo.')
})

// ------------------------------------------------------------------ disponibilidad
test('el formulario solo se habilita con sesión verificada, restringida y sin pendiente', async () => {
  const sinVerificar = montar({}, { sesionLista: false })
  assert.equal(sinVerificar.ap.puedeApelar.value, false)
  assert.match(sinVerificar.ap.motivoNoDisponible.value, /Verificando/)

  const activo = montar({}, { bloqueado: false })
  assert.equal(activo.ap.puedeApelar.value, false)
  assert.match(activo.ap.motivoNoDisponible.value, /restricción activa/)
  activo.ap.motivo.value = 'motivo suficiente'
  assert.equal(await activo.ap.presentarApelacion(), false)
  assert.deepEqual(activo.llamadas, [])

  const restringido = montar({})
  assert.equal(restringido.ap.puedeApelar.value, true)
  restringido.bloqueado.value = false // la restricción terminó
  assert.equal(restringido.ap.puedeApelar.value, false)
})

test('una apelación RECHAZADA previa no bloquea el formulario: decide el backend', async () => {
  const m = montar({
    'GET /apelaciones': () => json(200, [{ ...APELACION, estado: 'RECHAZADA' }]),
  })
  await m.ap.cargarApelaciones()
  assert.equal(m.ap.puedeApelar.value, true)
})

// ------------------------------------------------------------------ 5. lista
test('5. consulta de la lista: más reciente primero', async () => {
  const antigua = { ...APELACION, id: 'a-antigua', estado: 'EXPIRADA' }
  const reciente = { ...APELACION, id: 'b-reciente' }
  const m = montar({ 'GET /apelaciones': () => json(200, [antigua, reciente]) })
  const promesa = m.ap.cargarApelaciones()
  assert.equal(m.ap.cargandoLista.value, true) // 8. carga
  await promesa
  assert.equal(m.ap.cargandoLista.value, false)
  assert.equal(m.ap.listaCargada.value, true)
  assert.deepEqual(
    m.ap.apelacionesOrdenadas.value.map((a) => a.id),
    ['b-reciente', 'a-antigua'],
  )
})

test('5. formato inesperado de la lista es un error controlado', async () => {
  const m = montar({ 'GET /apelaciones': () => json(200, { no: 'es una lista' }) })
  await m.ap.cargarApelaciones()
  assert.match(m.ap.errorLista.value, /formato de apelaciones inesperado/)
})

// ------------------------------------------------------------------ 6. detalle
test('6. consulta del detalle y actualización del estado en la lista', async () => {
  const expirada = { ...APELACION, estado: 'EXPIRADA', fecha_resolucion: '2026-12-06T10:05:00+00:00' }
  const m = montar({
    'GET /apelaciones': () => json(200, [APELACION]),
    [`GET /apelaciones/${APELACION.id}`]: () => json(200, expirada),
  })
  await m.ap.cargarApelaciones()
  await m.ap.verDetalle(APELACION.id)
  assert.deepEqual(m.ap.detalle.value, expirada)
  assert.equal(m.ap.apelaciones.value[0].estado, 'EXPIRADA')
  m.ap.cerrarDetalle()
  assert.equal(m.ap.detalle.value, null)
})

test('6. detalle inexistente o ajeno: 404 comprensible', async () => {
  const m = montar({ 'GET /apelaciones/otra': () => json(404, { detail: 'Apelación no encontrada.' }) })
  await m.ap.verDetalle('otra')
  assert.equal(m.ap.detalle.value, null)
  assert.equal(m.ap.errorDetalle.value, 'La apelación no existe o no pertenece a tu sesión.')
})

test('6. el identificador se codifica en la URL', () => {
  const rutas = []
  const servicio = crearServicioApelaciones(async (ruta) => {
    rutas.push(ruta)
    return {}
  })
  servicio.detalle('a/b?c')
  assert.deepEqual(rutas, ['/apelaciones/a%2Fb%3Fc'])
})

// ------------------------------------------------------------------ 7. estados
test('7. los cuatro estados tienen etiqueta, insignia y descripción', () => {
  assert.deepEqual(Object.keys(ESTADOS_APELACION), ['PENDIENTE', 'APROBADA', 'RECHAZADA', 'EXPIRADA'])
  assert.equal(infoEstado('PENDIENTE').clase, 'badge-advertencia')
  assert.equal(infoEstado('APROBADA').clase, 'badge-permitido')
  assert.equal(infoEstado('RECHAZADA').clase, 'badge-restringido')
  assert.equal(infoEstado('EXPIRADA').clase, '') // gris neutro de decision-badge
  for (const e of Object.values(ESTADOS_APELACION)) assert.ok(e.etiqueta && e.descripcion)
  assert.equal(infoEstado('OTRO').etiqueta, 'OTRO')
})

// ------------------------------------------------------------------ 8. errores
test('8. error de conexión en la lista y en el envío', async () => {
  const m = montar({
    'GET /apelaciones': () => {
      throw new TypeError('fetch failed')
    },
    'POST /apelaciones': () => {
      throw new TypeError('fetch failed')
    },
  })
  await m.ap.cargarApelaciones()
  assert.match(m.ap.errorLista.value, /No se pudo conectar con FastAPI/)
  m.ap.motivo.value = 'motivo suficiente'
  assert.equal(await m.ap.presentarApelacion(), false)
  assert.match(m.ap.errorEnvio.value, /No se pudo conectar con FastAPI/)
  assert.equal(m.ap.enviando.value, false)
  assert.deepEqual(m.conexion, [false, false])
})

test('8. no se envían dos apelaciones a la vez', async () => {
  let liberar
  const m = montar({
    'POST /apelaciones': () => new Promise((r) => (liberar = () => r(json(201, APELACION)))),
    'GET /apelaciones': () => json(200, [APELACION]),
  })
  m.ap.motivo.value = 'motivo suficiente'
  const primera = m.ap.presentarApelacion()
  assert.equal(await m.ap.presentarApelacion(), false)
  liberar()
  assert.equal(await primera, true)
  assert.equal(m.llamadas.filter((l) => l.clave === 'POST /apelaciones').length, 1)
})

// ------------------------------------------------------------------ 9. cookies
test('9. todas las operaciones envían la cookie de sesión', async () => {
  const m = montar({
    'POST /apelaciones': () => json(201, APELACION),
    'GET /apelaciones': () => json(200, [APELACION]),
    [`GET /apelaciones/${APELACION.id}`]: () => json(200, APELACION),
  })
  m.ap.motivo.value = 'motivo suficiente'
  await m.ap.presentarApelacion()
  await esperar()
  await m.ap.verDetalle(APELACION.id)
  assert.ok(m.llamadas.length >= 3)
  for (const l of m.llamadas) assert.equal(l.opciones.credentials, 'include', l.clave)
})
