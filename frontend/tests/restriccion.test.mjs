// Corrección C: el moderador distingue la sanción histórica del incidente, su
// decisión y la restricción ACTUAL de la sesión apelante (restriccion_actual).
// Sin red: fetch es un doble del backend del moderador.
//   node --test tests/restriccion.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import { describirRestriccionActual } from '../src/utils/moderador.js'
import { useModerador } from '../src/composables/useModerador.js'

const CSRF = 'csrf-restriccion-' + 'r'.repeat(24)
const FIN_APELADA = '2026-12-07T10:05:00+00:00'
const FIN_POSTERIOR = '2026-12-07T10:30:00+00:00'
const json = (status, cuerpo) => new Response(JSON.stringify(cuerpo), { status })

const pendiente = {
  id: 'pppppppp-0000-0000-0000-00000000000c',
  incidente_id: 'inc-c',
  motivo: 'Era una cita',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-07T09:00:00+00:00',
  fecha_resolucion: null,
  moderador_id: null,
  justificacion: null,
}

// restriccion: 'apelada' | 'ninguna' | 'posterior'. tras: qué hay después de aprobar.
function backend({ tras = 'ninguna', fallarDetalleTrasResolver = false } = {}) {
  const estado = { apelacion: { ...pendiente }, restriccion: 'apelada', resuelta: false }
  const llamadas = []
  const restriccionActual = () =>
    estado.restriccion === 'ninguna'
      ? { vigente: false, fecha_fin: null, es_la_apelada: false }
      : {
          vigente: true,
          fecha_fin: estado.restriccion === 'apelada' ? FIN_APELADA : FIN_POSTERIOR,
          es_la_apelada: estado.restriccion === 'apelada',
        }
  const rutas = [
    ['GET', /^\/moderador\/sesion$/, () =>
      json(200, { autenticado: true, moderador_id: 'mod-1', expira: '2026-12-07T14:00:00+00:00', csrf_token: CSRF })],
    ['GET', /^\/moderador\/apelaciones\?estado=historial$/, () => json(200, estado.resuelta ? [{ ...estado.apelacion }] : [])],
    ['GET', /^\/moderador\/apelaciones$/, () => json(200, estado.resuelta ? [] : [{ ...estado.apelacion }])],
    ['GET', /\/recomendacion$/, () => json(404, { detail: 'No hay recomendaciones para esta apelación.' })],
    ['GET', /\/auditoria$/, () => json(200, { recomendaciones_ia: [], decisiones_humanas: [] })],
    ['POST', /\/resolucion$/, (ruta, o) => {
      const cuerpo = JSON.parse(o.body)
      Object.assign(estado.apelacion, {
        estado: cuerpo.decision,
        moderador_id: 'mod-1',
        fecha_resolucion: '2026-12-07T09:10:00+00:00',
        justificacion: cuerpo.justificacion.trim(),
      })
      estado.resuelta = true
      // Aprobar levanta SOLO la sanción apelada; rechazar no toca nada.
      if (cuerpo.decision === 'APROBADA') estado.restriccion = tras
      return json(200, { apelacion: { ...estado.apelacion }, decision: { decision_id: 'dec-1', decision: cuerpo.decision } })
    }],
    ['GET', /^\/moderador\/apelaciones\/[^/?]+$/, () => {
      if (estado.resuelta && fallarDetalleTrasResolver) return json(500, { detail: 'Error interno.' })
      return json(200, {
        ...estado.apelacion,
        incidente: { disponible: true, comentario: 'c', categoria: 'OFG', probabilidades: { OFG: 0.9 }, margen: 0.8,
                     numero_infraccion: 3, tipo_infraccion: 'DIRECTA', fecha_fin_restriccion: FIN_APELADA,
                     fecha_incidente: '2026-12-07T10:00:00+00:00' },
        restriccion_actual: restriccionActual(),
      })
    }],
  ]
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url, opciones) => {
      const metodo = opciones.method || 'GET'
      const ruta = url.replace('http://api.test/api', '')
      llamadas.push({ metodo, ruta })
      const entrada = rutas.find(([m, patron]) => m === metodo && patron.test(ruta))
      if (!entrada) throw new Error(`ruta no simulada: ${metodo} ${ruta}`)
      return entrada[2](ruta, opciones)
    },
  })
  return { estado, llamadas, solicitarAPI }
}

const esperar = async () => {
  for (let i = 0; i < 10; i++) await new Promise((r) => setTimeout(r, 0))
}
async function montar(opciones) {
  const b = backend(opciones)
  const m = useModerador({ solicitarAPI: b.solicitarAPI })
  await m.verificarSesion()
  await m.cargarPendientes()
  await m.seleccionar(pendiente.id)
  await esperar()
  return { ...b, m, r: m.resolucion }
}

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

// ================================================================== lógica pura
test('describirRestriccionActual distingue los tres casos y no inventa datos', () => {
  assert.equal(describirRestriccionActual(null, 'APROBADA'), null)
  assert.equal(describirRestriccionActual(undefined, 'PENDIENTE'), null)
  assert.deepEqual(describirRestriccionActual({ vigente: false }, 'APROBADA'), {
    activa: false,
    texto: 'Sin restricción activa. La sanción apelada se levantó al aprobar la apelación.',
  })
  assert.equal(describirRestriccionActual({ vigente: false }, 'RECHAZADA').texto, 'Sin restricción activa en la sesión del usuario.')
  const apelada = describirRestriccionActual({ vigente: true, fecha_fin: 'F', es_la_apelada: true }, 'PENDIENTE')
  assert.deepEqual(apelada, { activa: true, texto: 'Restricción activa hasta F: es la sanción apelada.' })
  const posterior = describirRestriccionActual({ vigente: true, fecha_fin: 'F', es_la_apelada: false }, 'APROBADA')
  assert.equal(posterior.activa, true)
  assert.match(posterior.texto, /sanción posterior, no afectada por esta apelación/)
})

// ================================================================== detalle (SSR)
test('el detalle separa la sanción original de la restricción actual', async () => {
  const base = { ...pendiente, incidente: { disponible: true, comentario: 'c', categoria: 'OFG', margen: 0.8,
    probabilidades: { OFG: 0.9 }, numero_infraccion: 3, tipo_infraccion: 'DIRECTA',
    fecha_fin_restriccion: FIN_APELADA, fecha_incidente: '2026-12-07T10:00:00+00:00' } }
  const apelada = await renderizar('DetalleApelacionModerador', {
    detalle: { ...base, restriccion_actual: { vigente: true, fecha_fin: FIN_APELADA, es_la_apelada: true } },
  })
  assert.ok(apelada.includes('Restricción actual de la sesión del usuario'))
  assert.ok(apelada.includes('es la sanción apelada'))
  assert.ok(apelada.includes('Fin de la sanción original'))
  assert.equal(apelada.includes('Fin de la restricción<'), false)

  const levantada = await renderizar('DetalleApelacionModerador', {
    detalle: { ...base, estado: 'APROBADA', justificacion: 'correcto', moderador_id: 'mod-1',
      fecha_resolucion: '2026-12-07T09:10:00+00:00', restriccion_actual: { vigente: false, fecha_fin: null, es_la_apelada: false } },
  })
  assert.ok(levantada.includes('La sanción apelada se levantó al aprobar la apelación.'))
  assert.equal(levantada.includes('Restricción activa hasta'), false)
  assert.ok(levantada.includes('Fin de la sanción original')) // el histórico se conserva

  const posterior = await renderizar('DetalleApelacionModerador', {
    detalle: { ...base, estado: 'APROBADA', justificacion: 'correcto', moderador_id: 'mod-1',
      fecha_resolucion: '2026-12-07T09:10:00+00:00',
      restriccion_actual: { vigente: true, fecha_fin: FIN_POSTERIOR, es_la_apelada: false } },
  })
  assert.ok(posterior.includes('sanción posterior, no afectada por esta apelación'))

  const sinDato = await renderizar('DetalleApelacionModerador', { detalle: base })
  assert.equal(sinDato.includes('Restricción actual de la sesión del usuario'), false)
})

// ================================================================== tras resolver
test('aprobar: el detalle pasa a «sin restricción» sin perder el resultado de la resolución', async () => {
  const { m, r } = await montar({ tras: 'ninguna' })
  assert.equal(m.detalle.value.restriccion_actual.es_la_apelada, true)
  r.justificacion.value = 'correcto'
  assert.equal(await r.resolver('APROBADA'), true)
  await esperar()
  assert.equal(m.detalle.value.estado, 'APROBADA')
  assert.deepEqual(m.detalle.value.restriccion_actual, { vigente: false, fecha_fin: null, es_la_apelada: false })
  assert.equal(m.detalle.value.incidente.fecha_fin_restriccion, FIN_APELADA) // historial intacto
  assert.ok(r.resultado.value) // la resolución mostrada no se reinicia
  assert.equal(m.errorDetalle.value, '')
})

test('aprobar con una sanción posterior vigente: se muestra activa y como NO apelada', async () => {
  const { m, r } = await montar({ tras: 'posterior' })
  r.justificacion.value = 'correcto'
  assert.equal(await r.resolver('APROBADA'), true)
  await esperar()
  const actual = m.detalle.value.restriccion_actual
  assert.equal(actual.vigente, true)
  assert.equal(actual.es_la_apelada, false)
  assert.equal(actual.fecha_fin, FIN_POSTERIOR)
})

test('rechazar: la sanción apelada sigue activa', async () => {
  const { m, r } = await montar()
  r.justificacion.value = 'Insulto directo.'
  assert.equal(await r.resolver('RECHAZADA'), true)
  await esperar()
  assert.equal(m.detalle.value.restriccion_actual.vigente, true)
  assert.equal(m.detalle.value.restriccion_actual.es_la_apelada, true)
})

test('si falla el refresco del estado actual, la resolución se muestra igual y sin error', async () => {
  const { m, r } = await montar({ fallarDetalleTrasResolver: true })
  r.justificacion.value = 'correcto'
  assert.equal(await r.resolver('APROBADA'), true)
  await esperar()
  assert.equal(m.detalle.value.estado, 'APROBADA')
  assert.equal(m.errorDetalle.value, '')
  assert.ok(r.resultado.value)
})

// ================================================================== sesión del navegador
test('tras registrar una decisión, App.vue reconsulta la sesión de este navegador', () => {
  const panel = fuente('components/PanelModerador.vue')
  assert.match(panel, /defineEmits\(\['resolucion-registrada'\]\)/)
  assert.match(panel, /const registrada = await r\.resolver\(\.\.\.args\)\s*\n\s*if \(registrada\) emit\('resolucion-registrada'\)/)
  assert.match(panel, /@resolver="resolver"/)
  const app = fuente('App.vue')
  assert.match(app, /<PanelModerador[\s\S]*?@resolucion-registrada="verificarFinRestriccion"/)
  assert.match(app, /Restricción activa en esta sesión del navegador/)
})
