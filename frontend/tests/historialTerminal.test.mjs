// Historial terminal de apelaciones (APROBADA, RECHAZADA, EXPIRADA) y
// relación entre el «Historial de análisis» y las apelaciones de la sesión.
// Sin red: fetch es un doble de la API.
//   node --test tests/historialTerminal.test.mjs
// Orden: primero lógica pura y composables; al final, los renderizados SSR.
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import {
  MOTIVOS_EXPIRACION,
  describirExpiracion,
  indexarApelacionesPorIncidente,
} from '../src/utils/apelaciones.js'
import { RUTA_HISTORIAL, RUTA_RESUELTAS, crearServicioModerador } from '../src/utils/moderador.js'
import { useModerador } from '../src/composables/useModerador.js'
import { useAsociacionApelaciones } from '../src/composables/useAsociacionApelaciones.js'

const CSRF = 'csrf-terminal-' + 't'.repeat(24)
const json = (status, cuerpo) => new Response(JSON.stringify(cuerpo), { status })
const base = {
  motivo: 'Era una cita', fecha_creacion: '2026-12-07T09:00:00+00:00',
  justificacion: null, moderador_id: null, motivo_expiracion: null, fecha_expiracion: null,
}
const pendiente = { ...base, id: 'pppppppp-0000-0000-0000-000000000001', incidente_id: 'inc-p', estado: 'PENDIENTE', fecha_resolucion: null }
const aprobada = { ...base, id: 'aaaaaaaa-0000-0000-0000-000000000002', incidente_id: 'inc-a', estado: 'APROBADA',
  fecha_resolucion: '2026-12-07T10:00:00+00:00', moderador_id: 'mod-1', justificacion: 'Era una cita textual.' }
const rechazada = { ...base, id: 'rrrrrrrr-0000-0000-0000-000000000003', incidente_id: 'inc-r', estado: 'RECHAZADA',
  fecha_resolucion: '2026-12-07T09:50:00+00:00', moderador_id: 'mod-1', justificacion: 'Insulto directo.' }
const expirada = { ...base, id: 'eeeeeeee-0000-0000-0000-000000000004', incidente_id: 'inc-e', estado: 'EXPIRADA',
  fecha_resolucion: '2026-12-07T09:40:00+00:00', motivo_expiracion: 'RESTRICCION_VENCIDA',
  fecha_expiracion: '2026-12-07T09:35:00+00:00' }
const expiradaSinFecha = { ...expirada, id: 'ffffffff-0000-0000-0000-000000000005', incidente_id: 'inc-f',
  motivo_expiracion: 'RESTRICCION_NO_VIGENTE', fecha_expiracion: null }

// ================================================================== lógica pura
test('describirExpiracion: solo para EXPIRADA, con motivo y sin inventar la fecha', () => {
  for (const a of [pendiente, aprobada, rechazada, null, undefined]) assert.equal(describirExpiracion(a), null)
  const fmt = (iso) => `F(${iso})`
  assert.deepEqual(describirExpiracion(expirada, fmt), {
    motivo: MOTIVOS_EXPIRACION.RESTRICCION_VENCIDA,
    fechaExpiracion: `F(${expirada.fecha_expiracion})`,
    fechaRegistro: `F(${expirada.fecha_resolucion})`,
  })
  const sinFecha = describirExpiracion(expiradaSinFecha, fmt)
  assert.equal(sinFecha.fechaExpiracion, null) // nunca se sustituye por fecha_resolucion
  assert.equal(sinFecha.motivo, MOTIVOS_EXPIRACION.RESTRICCION_NO_VIGENTE)
  assert.match(describirExpiracion({ estado: 'EXPIRADA', motivo_expiracion: 'OTRO' }, fmt).motivo, /sin decisión humana/)
  assert.match(MOTIVOS_EXPIRACION.RESTRICCION_REEMPLAZADA, /sanción posterior/)
})

test('indexarApelacionesPorIncidente: relación por incidente_id, numerada como «Mis apelaciones»', () => {
  const indice = indexarApelacionesPorIncidente([aprobada, expirada, { id: 'x' }, null])
  assert.equal(indice.size, 2)
  assert.deepEqual(indice.get('inc-a'), { id: aprobada.id, estado: 'APROBADA', numero: 1 })
  assert.deepEqual(indice.get('inc-e'), { id: expirada.id, estado: 'EXPIRADA', numero: 2 })
  assert.equal(indice.get('inc-inexistente'), undefined)
  assert.equal(indexarApelacionesPorIncidente({ no: 'lista' }).size, 0)
})

// ================================================================== asociación (problema B)
function apiUsuario(respuesta) {
  const llamadas = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url, o) => {
      llamadas.push({ url: url.replace('http://api.test/api', ''), metodo: o.method || 'GET' })
      return respuesta()
    },
  })
  return { llamadas, solicitarAPI }
}
const registro = (extra) => ({ id: crypto.randomUUID(), comentario: 'c', categoria: 'OFG', estadoMod: 'RESTRINGIDO', ...extra })

test('asociación: cada análisis sancionado muestra su apelación; sin apelación, null', async () => {
  const { llamadas, solicitarAPI } = apiUsuario(() => json(200, [pendiente, aprobada, rechazada, expirada]))
  const historial = ref([
    registro({ incidenteId: 'inc-e' }),
    registro({ incidenteId: 'inc-sin-apelar' }),
    registro({ incidenteId: null, categoria: 'NO', estadoMod: 'PERMITIDO' }),
    registro({ incidenteId: 'inc-a' }),
  ])
  const copia = JSON.stringify(historial.value)
  const a = useAsociacionApelaciones({ solicitarAPI, historial })
  await a.actualizar()
  assert.deepEqual(llamadas, [{ url: '/apelaciones', metodo: 'GET' }]) // solo la lista propia, solo lectura
  assert.equal(a.apelacionDe(historial.value[0]).estado, 'EXPIRADA')
  assert.equal(a.apelacionDe(historial.value[0]).id, expirada.id)
  assert.equal(a.apelacionDe(historial.value[1]), null) // 8: sanción sin apelación
  assert.equal(a.apelacionDe(historial.value[2]), null) // sin sanción
  assert.equal(a.apelacionDe(historial.value[3]).estado, 'APROBADA')
  // 10: no crea análisis ni duplica comentarios.
  assert.equal(historial.value.length, 4)
  assert.equal(JSON.stringify(historial.value), copia)
  // El estado de la apelación no sustituye a la categoría del comentario.
  assert.equal(historial.value[0].categoria, 'OFG')
})

test('asociación: los cuatro estados de apelación se relacionan tal cual', async () => {
  const { solicitarAPI } = apiUsuario(() => json(200, [pendiente, aprobada, rechazada, expirada]))
  const historial = ref(['inc-p', 'inc-a', 'inc-r', 'inc-e'].map((incidenteId) => registro({ incidenteId })))
  const a = useAsociacionApelaciones({ solicitarAPI, historial })
  await a.actualizar()
  assert.deepEqual(historial.value.map((h) => a.apelacionDe(h).estado), ['PENDIENTE', 'APROBADA', 'RECHAZADA', 'EXPIRADA'])
})

test('asociación: sin análisis sancionados no consulta; sin consultas simultáneas', async () => {
  let liberar
  const { llamadas, solicitarAPI } = apiUsuario(() => new Promise((r) => (liberar = () => r(json(200, [aprobada])))))
  const historial = ref([registro({ incidenteId: null })])
  const a = useAsociacionApelaciones({ solicitarAPI, historial })
  await a.actualizar()
  assert.equal(llamadas.length, 0)
  historial.value = [registro({ incidenteId: 'inc-a' })]
  const p1 = a.actualizar()
  await a.actualizar() // en curso: no se repite
  assert.equal(llamadas.length, 1)
  liberar()
  await p1
  assert.equal(a.apelacionDe(historial.value[0]).estado, 'APROBADA')
})

test('asociación: un fallo conserva la última relación conocida y avisa sin romper el historial', async () => {
  let fallar = false
  const { solicitarAPI } = apiUsuario(() => (fallar ? json(500, { detail: 'x' }) : json(200, [rechazada])))
  const historial = ref([registro({ incidenteId: 'inc-r' })])
  const a = useAsociacionApelaciones({ solicitarAPI, historial })
  await a.actualizar()
  fallar = true
  await a.actualizar()
  assert.equal(a.apelacionDe(historial.value[0]).estado, 'RECHAZADA')
  assert.match(a.error.value, /No se pudo consultar/)
  assert.equal(historial.value.length, 1)
})

// ================================================================== moderador: historial terminal
function backendModerador() {
  const llamadas = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url, o) => {
      const ruta = url.replace('http://api.test/api', '')
      llamadas.push(ruta)
      if (ruta === '/moderador/sesion') return json(200, { autenticado: true, moderador_id: 'mod-1', expira: 'x', csrf_token: CSRF })
      if (o.headers?.['X-CSRF-Token'] !== CSRF) return json(403, { detail: 'CSRF' })
      if (ruta === RUTA_HISTORIAL) return json(200, [aprobada, rechazada, expirada])
      if (ruta === RUTA_RESUELTAS) return json(200, [aprobada, rechazada])
      if (ruta === '/moderador/apelaciones') return json(200, [pendiente])
      throw new Error(`ruta no simulada: ${ruta}`)
    },
  })
  return { llamadas, solicitarAPI }
}

test('servicio: historial (?estado=historial) separado de las decisiones humanas (?estado=resueltas)', async () => {
  const { llamadas, solicitarAPI } = backendModerador()
  const s = crearServicioModerador(solicitarAPI)
  assert.equal(RUTA_HISTORIAL, '/moderador/apelaciones?estado=historial')
  assert.deepEqual((await s.listarHistorial(CSRF)).map((a) => a.estado), ['APROBADA', 'RECHAZADA', 'EXPIRADA'])
  assert.deepEqual((await s.listarResueltas(CSRF)).map((a) => a.estado), ['APROBADA', 'RECHAZADA'])
  assert.deepEqual(llamadas, [RUTA_HISTORIAL, RUTA_RESUELTAS])
  await assert.rejects(() => crearServicioModerador(async () => ({})).listarHistorial(CSRF), /formato/)
})

test('la pestaña «Historial» del moderador carga los tres estados terminales y ninguna PENDIENTE', async () => {
  const { llamadas, solicitarAPI } = backendModerador()
  const m = useModerador({ solicitarAPI })
  await m.verificarSesion()
  await m.cargarPendientes()
  await m.cambiarPestana('resueltas')
  assert.deepEqual(m.resueltas.value.map((a) => a.estado), ['APROBADA', 'RECHAZADA', 'EXPIRADA'])
  assert.ok(llamadas.includes(RUTA_HISTORIAL))
  assert.equal(llamadas.includes(RUTA_RESUELTAS), false)
  assert.deepEqual(m.pendientes.value.map((a) => a.estado), ['PENDIENTE'])
})

// ================================================================== presentación (SSR)
const raiz = fileURLToPath(new URL('..', import.meta.url))
let vite
before(async () => {
  vite = await createServer({
    root: raiz, configFile: false, plugins: [vue()], logLevel: 'silent',
    server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom',
  })
})
after(async () => {
  await vite?.close()
})
async function renderizar(componente, props) {
  const { default: C } = await vite.ssrLoadModule(`/src/components/${componente}.vue`)
  return renderToString(createSSRApp({ render: () => h(C, props) }))
}
const fuente = (f) => readFileSync(fileURLToPath(new URL(`../src/${f}`, import.meta.url)), 'utf8')

test('9: EstadoApelacion distingue visualmente los cuatro estados', async () => {
  const clases = {}
  for (const estado of ['PENDIENTE', 'APROBADA', 'RECHAZADA', 'EXPIRADA']) {
    const html = await renderizar('EstadoApelacion', { estado })
    clases[estado] = html.match(/class="([^"]*)"/)[1]
  }
  assert.match(clases.PENDIENTE, /badge-advertencia/)
  assert.match(clases.APROBADA, /badge-permitido/)
  assert.match(clases.RECHAZADA, /badge-restringido/)
  assert.doesNotMatch(clases.EXPIRADA, /badge-(advertencia|permitido|restringido)/) // gris neutro
  assert.equal(new Set(Object.values(clases)).size, 4)
})

test('lista «Historial de apelaciones»: EXPIRADA sin «Resuelta» ni moderador; fecha solo si existe', async () => {
  const html = await renderizar('ListaPendientes', {
    pestana: 'resueltas', apelaciones: [aprobada, rechazada, expirada, expiradaSinFecha], cargadas: true,
  })
  assert.ok(html.includes('Historial de apelaciones'))
  assert.ok(html.includes('>Historial<'))
  assert.equal((html.match(/Resuelta: /g) || []).length, 2) // solo APROBADA y RECHAZADA
  assert.equal((html.match(/Expiró: /g) || []).length, 1) // la que tiene fecha real
  assert.ok(html.includes('fecha exacta no disponible')) // la otra no inventa fecha
  assert.ok(html.includes('>Expirada<'))
  assert.equal(html.includes('mod-1'), false)
  const vacia = await renderizar('ListaPendientes', { pestana: 'resueltas', apelaciones: [], cargadas: true })
  assert.ok(vacia.includes('No hay apelaciones en el historial.'))
})

test('detalle del moderador: EXPIRADA con motivo y fechas, sin moderador ni justificación', async () => {
  const html = await renderizar('DetalleApelacionModerador', { detalle: { ...expirada, incidente: { disponible: false } } })
  assert.ok(html.includes('Venció sin decisión humana'))
  assert.ok(html.includes(MOTIVOS_EXPIRACION.RESTRICCION_VENCIDA))
  assert.ok(html.includes('Fecha de expiración'))
  assert.ok(html.includes('Registrada como expirada'))
  assert.equal(html.includes('Justificación registrada'), false)
  assert.equal(html.includes('>Moderador<'), false)
  const sinFecha = await renderizar('DetalleApelacionModerador', { detalle: { ...expiradaSinFecha, incidente: { disponible: false } } })
  assert.ok(sinFecha.includes('No disponible'))
  const resuelta = await renderizar('DetalleApelacionModerador', { detalle: { ...aprobada, incidente: { disponible: false } } })
  assert.equal(resuelta.includes('Fecha de expiración'), false)
})

test('usuario y App: la EXPIRADA no se presenta como «Resuelta» y el historial de análisis enlaza la apelación', () => {
  const usuario = fuente('components/ApelacionesUsuario.vue')
  assert.match(usuario, /v-if="describirExpiracion\(detalle\)"[\s\S]*?v-else-if="detalle\.fecha_resolucion"/)
  assert.match(usuario, /defineExpose\(\{ enfocarFormulario, abrirApelacion \}\)/)
  const social = fuente('composables/useSocialTox.js')
  assert.match(social, /incidenteId: typeof pred\.incidente_id === 'string'/)
  const app = fuente('App.vue')
  assert.match(app, /useAsociacionApelaciones\(\{ solicitarAPI, historial: historialAnalisis \}\)/)
  assert.match(app, /Apelación: <EstadoApelacion :estado="asociacion\.apelacionDe\(h\)\.estado" \/>/)
  assert.match(app, /@click="verApelacion\(asociacion\.apelacionDe\(h\)\.id\)"/)
  assert.match(app, /apelacionesRef\.value\?\.abrirApelacion\(id\)/)
  assert.match(app, /Se borra al recargar/) // el historial sigue siendo temporal
  // El identificador interno no se muestra en la tabla del historial.
  assert.equal(/\{\{\s*h\.incidenteId\s*\}\}/.test(app), false)
})
