// Historial de apelaciones (moderador) y justificación visible
// (moderador y usuario). Sin red: fetch es un doble que imita los contratos
// de GET /api/moderador/apelaciones[?estado=resueltas|historial], el detalle, la
// auditoría y POST .../resolucion. Los componentes se renderizan con SSR.
//   node --test tests/historial.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import { RUTA_HISTORIAL, RUTA_RESUELTAS, crearServicioModerador } from '../src/utils/moderador.js'
import { useModerador } from '../src/composables/useModerador.js'
import { useApelaciones } from '../src/composables/useApelaciones.js'

const CSRF = 'csrf-historial-' + 'c'.repeat(24)
const BASE = '/moderador/apelaciones'
const JUST_AP = 'Era una cita textual <b>sin</b> intención ofensiva.'
const JUST_RE = 'Insulto directo a otra persona.'

const pendiente = {
  id: 'pppppppp-0000-0000-0000-000000000001',
  incidente_id: 'inc-p',
  motivo: 'Fue un malentendido',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-07T09:00:00+00:00',
  fecha_resolucion: null,
  moderador_id: null,
  justificacion: null,
}
const aprobada = {
  id: 'aaaaaaaa-0000-0000-0000-000000000002',
  incidente_id: 'inc-a',
  motivo: 'Era una cita',
  estado: 'APROBADA',
  fecha_creacion: '2026-12-06T08:00:00+00:00',
  fecha_resolucion: '2026-12-06T12:30:00+00:00',
  moderador_id: 'mod-1',
  justificacion: JUST_AP,
}
const rechazada = {
  ...aprobada,
  id: 'rrrrrrrr-0000-0000-0000-000000000003',
  estado: 'RECHAZADA',
  fecha_resolucion: '2026-12-06T11:00:00+00:00',
  justificacion: JUST_RE,
}

const json = (status, cuerpo) => new Response(JSON.stringify(cuerpo), { status })

// Backend del moderador simulado: cookie invisible + CSRF en memoria.
function backend() {
  const estado = { apelaciones: [{ ...pendiente }, { ...aprobada }, { ...rechazada }] }
  const llamadas = []
  const porId = (id) => estado.apelaciones.find((a) => a.id === id)
  const resueltas = () =>
    estado.apelaciones
      .filter((a) => a.estado === 'APROBADA' || a.estado === 'RECHAZADA')
      .sort((x, y) => y.fecha_resolucion.localeCompare(x.fecha_resolucion))
  // ?estado=historial: todo lo que no está pendiente (incluidas EXPIRADAS).
  const historial = () =>
    estado.apelaciones
      .filter((a) => a.estado !== 'PENDIENTE')
      .sort((x, y) => y.fecha_resolucion.localeCompare(x.fecha_resolucion))
  const rutas = [
    ['GET', /^\/moderador\/sesion$/, () =>
      json(200, { autenticado: true, moderador_id: 'mod-1', expira: '2026-12-07T14:00:00+00:00', csrf_token: CSRF })],
    ['GET', /^\/moderador\/apelaciones\?estado=resueltas$/, () => json(200, resueltas())],
    ['GET', /^\/moderador\/apelaciones\?estado=historial$/, () => json(200, historial())],
    ['GET', /^\/moderador\/apelaciones$/, () => json(200, estado.apelaciones.filter((a) => a.estado === 'PENDIENTE'))],
    ['GET', /\/recomendacion$/, () => json(404, { detail: 'No hay recomendaciones para esta apelación.' })],
    ['GET', /\/auditoria$/, (ruta) => {
      const a = porId(ruta.split('/')[3])
      const decisiones = a?.justificacion
        ? [{ decision_id: `dec-${a.id}`, apelacion_id: a.id, decision: a.estado, justificacion: a.justificacion,
             moderador_id: a.moderador_id, fecha: a.fecha_resolucion, coincide_con_ia: null }]
        : []
      return json(200, { recomendaciones_ia: [], decisiones_humanas: decisiones })
    }],
    ['POST', /\/resolucion$/, (ruta, o) => {
      const a = porId(ruta.split('/')[3])
      const cuerpo = JSON.parse(o.body)
      if (a.estado !== 'PENDIENTE') return json(409, { detail: 'La apelación ya fue resuelta.' })
      Object.assign(a, {
        estado: cuerpo.decision,
        moderador_id: 'mod-1',
        fecha_resolucion: '2026-12-07T10:00:00+00:00',
        justificacion: cuerpo.justificacion.trim(),
      })
      return json(200, { apelacion: { ...a }, decision: { decision_id: 'dec-n', decision: a.estado, moderador_id: 'mod-1' } })
    }],
    ['GET', /^\/moderador\/apelaciones\/[^/?]+$/, (ruta) => {
      const a = porId(ruta.split('/')[3])
      return a ? json(200, { ...a, incidente: { disponible: false, mensaje: 'n/d' } }) : json(404, { detail: 'Apelación no encontrada.' })
    }],
  ]
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url, opciones) => {
      const metodo = opciones.method || 'GET'
      const ruta = url.replace('http://api.test/api', '')
      llamadas.push({ metodo, ruta, opciones })
      const entrada = rutas.find(([m, patron]) => m === metodo && patron.test(ruta))
      if (!entrada) throw new Error(`ruta no simulada: ${metodo} ${ruta}`)
      if (ruta !== '/moderador/sesion' && opciones.headers?.['X-CSRF-Token'] !== CSRF) return json(403, { detail: 'CSRF' })
      return entrada[2](ruta, opciones)
    },
  })
  return { estado, llamadas, solicitarAPI }
}

const esperar = async () => {
  for (let i = 0; i < 10; i++) await new Promise((r) => setTimeout(r, 0))
}
const gets = (llamadas, ruta) => llamadas.filter((l) => l.metodo === 'GET' && l.ruta === ruta).length

async function montar() {
  const b = backend()
  const m = useModerador({ solicitarAPI: b.solicitarAPI })
  await m.verificarSesion()
  await m.cargarPendientes()
  return { ...b, m, r: m.resolucion }
}

// ------------------------------------------------------------------ SSR
const raiz = fileURLToPath(new URL('..', import.meta.url))
let vite
before(async () => {
  vite = await createServer({
    root: raiz,
    configFile: false,
    plugins: [vue()],
    logLevel: 'silent',
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  })
})
after(async () => {
  await vite?.close()
})
async function renderizar(componente, props) {
  const { default: C } = await vite.ssrLoadModule(`/src/components/${componente}.vue`)
  return renderToString(createSSRApp({ render: () => h(C, props) }))
}
const leer = (f) => readFileSync(fileURLToPath(new URL(`../src/components/${f}`, import.meta.url)), 'utf8')

// ================================================================== servicio
test('listarResueltas usa la ruta existente con ?estado=resueltas, con CSRF', async () => {
  const b = backend()
  const servicio = crearServicioModerador(b.solicitarAPI)
  const datos = await servicio.listarResueltas(CSRF)
  assert.equal(RUTA_RESUELTAS, `${BASE}?estado=resueltas`)
  assert.deepEqual(datos.map((a) => a.id), [aprobada.id, rechazada.id]) // más reciente primero
  const llamada = b.llamadas.at(-1)
  assert.equal(llamada.ruta, RUTA_RESUELTAS)
  assert.equal(llamada.metodo, 'GET')
  assert.equal(llamada.opciones.headers['X-CSRF-Token'], CSRF)
  // La lista de pendientes no cambia de ruta.
  await servicio.listarPendientes(CSRF)
  assert.equal(b.llamadas.at(-1).ruta, BASE)
})

test('listarResueltas rechaza un formato inesperado', async () => {
  const servicio = crearServicioModerador(async () => ({ no: 'lista' }))
  await assert.rejects(() => servicio.listarResueltas(CSRF), /formato de apelaciones inesperado/)
})

// ================================================================== pestañas
test('cambio entre pestañas: carga cada lista y conserva la selección', async () => {
  const { m, llamadas } = await montar()
  assert.equal(m.pestana.value, 'pendientes')
  assert.deepEqual(m.pendientes.value.map((a) => a.id), [pendiente.id])
  assert.equal(gets(llamadas, RUTA_HISTORIAL), 0) // el historial no se pide hasta abrirlo

  await m.cambiarPestana('resueltas')
  assert.equal(m.pestana.value, 'resueltas')
  assert.equal(m.resueltasCargadas.value, true)
  assert.deepEqual(m.resueltas.value.map((a) => a.estado), ['APROBADA', 'RECHAZADA'])
  assert.equal(gets(llamadas, RUTA_HISTORIAL), 1)

  await m.seleccionar(aprobada.id)
  await m.cambiarPestana('pendientes')
  assert.equal(m.pestana.value, 'pendientes')
  assert.equal(gets(llamadas, BASE), 2) // se recarga al volver
  assert.equal(m.seleccionadaId.value, aprobada.id) // la resuelta sigue a la vista
  assert.equal(m.detalle.value.estado, 'APROBADA')

  await m.cambiarPestana('expiradas') // pestaña inexistente: se ignora
  assert.equal(m.pestana.value, 'pendientes')
})

test('ListaPendientes: pestañas accesibles y la lista de resueltas con sus fechas', async () => {
  const html = await renderizar('ListaPendientes', {
    pestana: 'resueltas',
    apelaciones: [aprobada, rechazada],
    cargadas: true,
    seleccionadaId: rechazada.id,
  })
  assert.match(html, /role="tablist"/)
  assert.match(html, /id="pestana-resueltas"[^>]*aria-selected="true"|aria-selected="true"[^>]*id="pestana-resueltas"/)
  assert.match(html, /id="pestana-pendientes"[^>]*aria-selected="false"|aria-selected="false"[^>]*id="pestana-pendientes"/)
  assert.ok(html.includes('Historial de apelaciones'))
  assert.ok(html.includes('>Aprobada<') && html.includes('badge-permitido'))
  assert.ok(html.includes('>Rechazada<') && html.includes('badge-restringido'))
  assert.equal((html.match(/Presentada: /g) || []).length, 2)
  assert.equal((html.match(/Resuelta: /g) || []).length, 2)
  assert.match(html, /aria-current="true"/)
  // La lista no expone justificaciones: se consultan en el detalle.
  assert.equal(html.includes('Insulto directo'), false)

  const vacia = await renderizar('ListaPendientes', { pestana: 'resueltas', apelaciones: [], cargadas: true })
  assert.ok(vacia.includes('No hay apelaciones en el historial.'))
  const pend = await renderizar('ListaPendientes', { apelaciones: [pendiente], cargadas: true })
  assert.ok(pend.includes('Apelaciones pendientes'))
  assert.equal(pend.includes('Resuelta: '), false)
})

test('PanelModerador conecta las pestañas con el composable', () => {
  const fuente = leer('PanelModerador.vue')
  assert.match(fuente, /:pestana="m\.pestana\.value"/)
  assert.match(fuente, /@cambiar-pestana="m\.cambiarPestana"/)
  assert.match(fuente, /m\.resueltas\.value/)
  assert.match(fuente, /actualizar: m\.cargarResueltas/)
})

// ================================================================== detalle de una resuelta
test('al seleccionar una resuelta se reutiliza el detalle y se carga la auditoría (sin agente ni decisiones)', async () => {
  const { m, r, llamadas } = await montar()
  await m.cambiarPestana('resueltas')
  await m.seleccionar(rechazada.id)
  await esperar()
  assert.equal(m.detalle.value.estado, 'RECHAZADA')
  assert.equal(m.detalle.value.justificacion, JUST_RE)
  assert.equal(r.auditoria.value.decisiones_humanas[0].justificacion, JUST_RE)
  assert.equal(llamadas.some((l) => l.ruta.endsWith('/recomendacion')), false)
  assert.equal(llamadas.some((l) => l.metodo === 'POST'), false)
})

test('DetalleApelacionModerador: sección «Resolución» con decisión, moderador, fecha y justificación', async () => {
  const html = await renderizar('DetalleApelacionModerador', {
    detalle: { ...aprobada, incidente: { disponible: false, mensaje: 'n/d' } },
  })
  for (const texto of ['Resolución', 'Decisión', 'Apelación aprobada', 'Moderador', 'mod-1',
    'Fecha de resolución', 'Justificación registrada',
    'Era una cita textual &lt;b&gt;sin&lt;/b&gt; intención ofensiva.']) {
    assert.ok(html.includes(texto), texto)
  }
  assert.doesNotMatch(html, /<b>sin<\/b>/) // texto escapado, nunca HTML
  const re = await renderizar('DetalleApelacionModerador', { detalle: { ...rechazada, incidente: { disponible: false } } })
  assert.ok(re.includes('Apelación rechazada') && re.includes(JUST_RE))
})

test('DetalleApelacionModerador: PENDIENTE sin resolución y EXPIRADA sin justificación inventada', async () => {
  const pend = await renderizar('DetalleApelacionModerador', { detalle: { ...pendiente, incidente: { disponible: false } } })
  assert.equal(pend.includes('Resolución'), false)
  assert.equal(pend.includes('Justificación registrada'), false)
  const exp = await renderizar('DetalleApelacionModerador', {
    detalle: { ...pendiente, estado: 'EXPIRADA', fecha_resolucion: '2026-12-07T09:30:00+00:00', incidente: { disponible: false } },
  })
  assert.ok(exp.includes('Venció sin decisión humana'))
  assert.equal(exp.includes('Justificación registrada'), false)
})

// ================================================================== actualización tras resolver
test('después de resolver: la pendiente sale de la lista y aparece en Resueltas con su justificación', async () => {
  const { m, r, llamadas } = await montar()
  await m.cambiarPestana('resueltas') // historial ya consultado
  await m.cambiarPestana('pendientes')
  await m.seleccionar(pendiente.id)
  await esperar()
  const antes = { p: gets(llamadas, BASE), r: gets(llamadas, RUTA_HISTORIAL) }

  r.justificacion.value = '  Revisado: no hubo insulto.  '
  assert.equal(await r.resolver('APROBADA'), true)
  await esperar()
  assert.equal(gets(llamadas, BASE), antes.p + 1)
  assert.equal(gets(llamadas, RUTA_HISTORIAL), antes.r + 1)
  assert.deepEqual(m.pendientes.value, [])
  const nueva = m.resueltas.value.find((a) => a.id === pendiente.id)
  assert.equal(nueva.estado, 'APROBADA')
  assert.equal(nueva.justificacion, 'Revisado: no hubo insulto.')
  assert.equal(m.resueltas.value[0].id, pendiente.id) // la más reciente primero
  // El detalle visible pasa a mostrar la resolución.
  assert.equal(m.detalle.value.estado, 'APROBADA')
  assert.equal(m.detalle.value.justificacion, 'Revisado: no hubo insulto.')
})

test('después de resolver, la justificación aparece una sola vez (en «Resolución» del detalle)', async () => {
  const { m, r } = await montar()
  await m.seleccionar(pendiente.id)
  await esperar()
  const texto = 'Revisado: era una cita, sin intención ofensiva.'
  r.justificacion.value = texto
  assert.equal(await r.resolver('APROBADA'), true)
  await esperar()
  // Lo que el panel muestra tras resolver: detalle + formulario con su resultado.
  const detalle = await renderizar('DetalleApelacionModerador', { detalle: m.detalle.value })
  const formulario = await renderizar('FormularioResolucion', {
    modelValue: r.justificacion.value,
    resultado: r.resultado.value,
    estadoActual: m.detalle.value.estado,
  })
  const veces = (html) => html.split(texto).length - 1
  assert.equal(veces(detalle), 1)
  assert.equal(veces(formulario), 0)
  // La confirmación de la operación se conserva y no hay error.
  assert.ok(formulario.includes('Apelación aprobada') && formulario.includes('role="status"'))
  assert.equal(formulario.includes('role="alert"'), false)
  // El mensaje de error sigue mostrándose cuando existe.
  const conError = await renderizar('FormularioResolucion', { modelValue: '', error: 'La apelación ya fue resuelta.' })
  assert.ok(conError.includes('La apelación ya fue resuelta.') && conError.includes('role="alert"'))
})

test('después de resolver sin haber abierto «Resueltas»: se carga completa al abrirla', async () => {
  const { m, r, llamadas } = await montar()
  await m.seleccionar(pendiente.id)
  await esperar()
  r.justificacion.value = 'Insulto directo.'
  await r.resolver('RECHAZADA')
  await esperar()
  assert.equal(gets(llamadas, RUTA_HISTORIAL), 0)
  await m.cambiarPestana('resueltas')
  assert.deepEqual(new Set(m.resueltas.value.map((a) => a.id)), new Set([pendiente.id, aprobada.id, rechazada.id]))
})

test('al cerrar la sesión se vacían el historial y la pestaña', async () => {
  const b = backend()
  const m = useModerador({ solicitarAPI: async (ruta, o) => {
    if (o?.method === 'DELETE') throw Object.assign(new Error('sin cuerpo'), { tipo: 'RESPUESTA_INVALIDA', status: 204 })
    return b.solicitarAPI(ruta, o)
  } })
  await m.verificarSesion()
  await m.cambiarPestana('resueltas')
  assert.equal(m.resueltas.value.length, 2)
  await m.cerrarSesion()
  assert.equal(m.pestana.value, 'pendientes')
  assert.deepEqual(m.resueltas.value, [])
  assert.equal(m.resueltasCargadas.value, false)
})

// ================================================================== usuario
test('usuario: la justificación del moderador se muestra en APROBADA y RECHAZADA (texto exacto, escapado)', async () => {
  for (const a of [aprobada, rechazada]) {
    const html = await renderizar('ResolucionApelacionUsuario', { estado: a.estado, justificacion: a.justificacion })
    assert.ok(html.includes('Justificación del moderador'), a.estado)
  }
  const html = await renderizar('ResolucionApelacionUsuario', { estado: 'APROBADA', justificacion: JUST_AP })
  assert.ok(html.includes('Era una cita textual &lt;b&gt;sin&lt;/b&gt; intención ofensiva.'))
  assert.doesNotMatch(html, /<b>sin<\/b>/)
  assert.equal(html.includes('mod-1'), false) // nunca identifica al moderador
  // Sin texto registrado no se inventa uno.
  const sin = await renderizar('ResolucionApelacionUsuario', { estado: 'RECHAZADA', justificacion: null })
  assert.ok(sin.includes('No consta una justificación registrada'))
})

test('usuario: PENDIENTE no muestra justificación; EXPIRADA indica que venció sin decisión humana', async () => {
  const pend = await renderizar('ResolucionApelacionUsuario', { estado: 'PENDIENTE', justificacion: null })
  assert.equal(pend.includes('Justificación'), false)
  assert.equal(pend.replace(/<!--.*?-->/g, '').trim(), '')
  const exp = await renderizar('ResolucionApelacionUsuario', { estado: 'EXPIRADA', justificacion: null })
  assert.ok(exp.includes('venció sin decisión humana'))
  assert.equal(exp.includes('Justificación del moderador'), false)
})

test('usuario: el detalle recibe la justificación de la API y el diálogo la presenta tras el motivo', async () => {
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url) => {
      const ruta = url.replace('http://api.test/api', '')
      const { moderador_id, ...vistaUsuario } = rechazada // el DTO del usuario no lo trae
      if (ruta === '/apelaciones') return json(200, [vistaUsuario])
      if (ruta === `/apelaciones/${rechazada.id}`) return json(200, vistaUsuario)
      throw new Error(`ruta no simulada: ${ruta}`)
    },
  })
  const ap = useApelaciones({ solicitarAPI, bloqueado: ref(false), sesionLista: ref(true) })
  await ap.cargarApelaciones()
  await ap.verDetalle(rechazada.id)
  assert.equal(ap.detalle.value.justificacion, JUST_RE)
  assert.equal(ap.detalle.value.motivo, rechazada.motivo)

  const fuente = leer('ApelacionesUsuario.vue')
  const motivo = fuente.indexOf('{{ detalle.motivo }}')
  const seccion = fuente.indexOf('<ResolucionApelacionUsuario :estado="detalle.estado" :justificacion="detalle.justificacion" />')
  assert.ok(motivo > 0 && seccion > motivo, 'la justificación se muestra después del motivo original')
})

// ================================================================== formulario
test('el formulario avisa de que la justificación será visible para el usuario (validación intacta)', async () => {
  const html = await renderizar('FormularioResolucion', { modelValue: '' })
  // El aviso de privacidad (antes del campo) lo dice una sola vez; la ayuda
  // inferior solo indica la longitud.
  assert.equal(html.split('será visible para el usuario').length - 1, 1)
  assert.match(html, /id="ayuda-justificacion"[^>]*>\s*Entre 1 y 1000 caracteres\.\s*<\/p>/)
  assert.equal(html.includes('quedará registrada en la auditoría'), false)
  assert.ok(html.includes('0 / 1000'))
  assert.match(html, /<button[^>]*disabled[^>]*>\s*Aprobar apelación/)
})
