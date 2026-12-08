// Etapa 4G: recomendación del agente, justificación humana, resolución y
// auditoría. Sin red ni Anthropic: fetch es un doble que imita los contratos
// de api/rutas_resolucion.py (4F); los componentes se renderizan con SSR.
//   node --test tests/resolucion.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { compileStyle } from 'vue/compiler-sfc'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import {
  MAX_JUSTIFICACION,
  MENSAJE_BACKEND_DESACTUALIZADO,
  TEXTO_ANALISIS_INICIAL,
  esRutaInexistente,
  mensajeErrorAuditoria,
  mensajeErrorRecomendacion,
  mensajeErrorResolucion,
  validarJustificacion,
} from '../src/utils/moderador.js'
import { useModerador } from '../src/composables/useModerador.js'

const CSRF = 'csrf-token-4g-' + 'b'.repeat(24)
const ID = 'aaaaaaaa-1111-2222-3333-444444444444'
const BASE = '/moderador/apelaciones'
const SUGERENCIA = 'La reevaluación coincide con la categoría original.'

const APELACION = {
  id: ID,
  incidente_id: 'inc-1',
  motivo: 'Era una cita',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-06T10:00:00+00:00',
  fecha_resolucion: null,
  moderador_id: null,
}

// Respuesta real de POST .../recomendacion (dto_recomendacion + extras de la ruta).
function recomendacion(extra = {}) {
  return {
    recomendacion_id: 'rec-1111',
    apelacion_id: ID,
    decision_sugerida: 'RECHAZAR',
    suficiencia: 'SUFICIENTE',
    criterio_suficiencia: 'Calculado por el servidor, sin puntuaciones…',
    justificacion_sugerida: SUGERENCIA,
    evidencias: [
      { observacion: 'obs_2', herramienta: 'obtener_incidente', campo: 'categoria', valor: 'OFG' },
      { observacion: 'obs_3', herramienta: 'reevaluar_comentario', campo: 'probabilidades.OFG', valor: 0.91 },
    ],
    evidencias_no_verificables: 0,
    limitaciones: [],
    naturaleza: {},
    fecha: '2026-12-06T10:10:00+00:00',
    proveedor: 'anthropic',
    modelo: 'modelo-de-prueba',
    requiere_decision_humana: true,
    aviso: 'Recomendación orientativa.',
    desde_cache: false,
    apelacion_modificada: false,
    ...extra,
  }
}

// Respuesta real de POST .../analisis con texto y triaje ANALIZAR
// (api/rutas_apelaciones.py: accion, desde_cache y _dto_analisis).
function analisisConTriaje() {
  return {
    accion: 'ANALIZAR',
    desde_cache: false,
    analisis: {
      estado: 'COMPLETADO', intento: 1, es_reanalisis: false,
      fecha_inicio: '2026-12-06T10:10:00+00:00', fecha_fin: '2026-12-06T10:10:05+00:00',
      duracion_segundos: 5, codigo_error: null,
      resultado: {
        recomendacion: 'RECHAZAR',
        fundamentos: 'El motivo sostiene que no es un insulto; el comentario contiene un calificativo despectivo.',
        evidencias: [], evidencias_omitidas: 0, limitaciones: [],
        metadatos: {
          ruta: { accion: 'ANALIZAR', triaje_con_modelo: true },
          traza_herramientas: [
            { iteracion: 1, herramienta: 'obtener_apelacion', error: false, observacion: 'obs_1', codigo_error: null },
            { iteracion: 1, herramienta: 'reevaluar_comentario', error: false, observacion: 'obs_2', codigo_error: null },
          ],
        },
      },
    },
  }
}

const json = (status, cuerpo, cabeceras = {}) =>
  new Response(JSON.stringify(cuerpo), { status, headers: cabeceras })

// Backend 4F simulado (cookie invisible + CSRF en memoria).
function backend() {
  const estado = {
    apelacion: { ...APELACION },
    recomendacion: null, // la registrada (GET); null -> 404
    respuestaRecomendacion: () => json(200, recomendacion()),
    respuestaAnalisis: () => json(200, analisisConTriaje()), // POST .../analisis
    respuestaResolucion: null, // sobrescribe POST .../resolucion
    decisiones: [],
    retenerResolucion: null, // promesa para simular una solicitud lenta
    respuestaGetRecomendacion: null, // sobrescribe GET .../recomendacion
    respuestaAuditoria: null, // sobrescribe GET .../auditoria
  }
  const llamadas = []
  const sinCsrf = (o) => o.headers?.['X-CSRF-Token'] !== CSRF
  const rutas = [
    ['GET', /^\/moderador\/sesion$/, () =>
      json(200, { autenticado: true, moderador_id: 'mod-1', expira: '2026-12-06T14:00:00+00:00', csrf_token: CSRF })],
    ['GET', /^\/moderador\/apelaciones$/, () =>
      json(200, estado.apelacion.estado === 'PENDIENTE' ? [estado.apelacion] : [])],
    ['GET', /\/recomendacion$/, () =>
      estado.respuestaGetRecomendacion ? estado.respuestaGetRecomendacion() : estado.recomendacion ? json(200, estado.recomendacion) : json(404, { detail: 'No hay recomendaciones para esta apelación.' })],
    ['POST', /\/recomendacion$/, (o) => {
      const r = estado.respuestaRecomendacion(o)
      return r
    }],
    ['POST', /\/analisis$/, (o) => estado.respuestaAnalisis(o)],
    ['POST', /\/resolucion$/, async (o) => {
      if (estado.retenerResolucion) await estado.retenerResolucion
      if (estado.respuestaResolucion) return estado.respuestaResolucion(o)
      const cuerpo = JSON.parse(o.body)
      if (estado.apelacion.estado !== 'PENDIENTE') return json(409, { detail: 'La apelación ya fue resuelta.' })
      const just = typeof cuerpo.justificacion === 'string' ? cuerpo.justificacion.trim() : ''
      if (!just || just.length > 1000) return json(422, { detail: 'La justificación debe tener entre 1 y 1000 caracteres.' })
      estado.apelacion = {
        ...estado.apelacion,
        estado: cuerpo.decision,
        moderador_id: 'mod-1',
        fecha_resolucion: '2026-12-06T10:20:00+00:00',
      }
      const sugerida = cuerpo.recomendacion_id ? 'RECHAZAR' : null
      const decision = {
        decision_id: 'dec-1',
        apelacion_id: ID,
        decision: cuerpo.decision,
        justificacion: just,
        moderador_id: 'mod-1',
        fecha: '2026-12-06T10:20:00+00:00',
        origen: 'RESOLUCION',
        recomendacion_id: cuerpo.recomendacion_id ?? null,
        decision_sugerida: sugerida,
        coincide_con_ia: sugerida ? (sugerida === 'RECHAZAR') === (cuerpo.decision === 'RECHAZADA') : null,
      }
      estado.decisiones.push(decision)
      return json(200, { apelacion: { ...estado.apelacion, justificacion: just }, decision })
    }],
    ['GET', /\/auditoria$/, () =>
      estado.respuestaAuditoria ? estado.respuestaAuditoria() : json(200, {
        recomendaciones_ia: estado.recomendacion ? [estado.recomendacion] : [],
        decisiones_humanas: estado.decisiones,
      })],
    ['POST', /\/(aprobar|rechazar)$/, () => json(410, { detail: { mensaje: 'Ruta retirada.' } })],
    ['GET', /^\/moderador\/apelaciones\/[^/]+$/, () =>
      json(200, { ...estado.apelacion, incidente: { disponible: false, mensaje: 'n/d' } })],
  ]
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url, opciones) => {
      const metodo = opciones.method || 'GET'
      const ruta = url.replace('http://api.test/api', '')
      llamadas.push({ metodo, ruta, opciones })
      const entrada = rutas.find(([m, patron]) => m === metodo && patron.test(ruta))
      if (!entrada) throw new Error(`ruta no simulada: ${metodo} ${ruta}`)
      if (ruta !== '/moderador/sesion' && sinCsrf(opciones)) return json(403, { detail: 'CSRF' })
      return entrada[2](opciones)
    },
  })
  return { estado, llamadas, solicitarAPI }
}

const esperar = async () => {
  for (let i = 0; i < 10; i++) await new Promise((r) => setTimeout(r, 0))
}

async function montar() {
  const b = backend()
  const m = useModerador({ solicitarAPI: b.solicitarAPI })
  await m.verificarSesion()
  await m.cargarPendientes()
  await m.seleccionar(ID)
  await esperar()
  return { ...b, m, r: m.resolucion }
}

const resoluciones = (llamadas) => llamadas.filter((l) => l.metodo === 'POST' && l.ruta.endsWith('/resolucion'))
const cuerpoDe = (llamada) => JSON.parse(llamada.opciones.body)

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

// ================================================================== 1
test('1. recomendación completa: se obtiene y se muestra separando verificado de inferido', async () => {
  const { m, r, llamadas } = await montar()
  assert.equal(r.sinRecomendacion.value, true) // sin recomendación previa: GET 404 silencioso
  assert.equal(r.errorRecomendacion.value, '')
  assert.equal(await r.solicitarRecomendacion(), true)
  assert.equal(r.recomendacion.value.recomendacion_id, 'rec-1111')
  const post = llamadas.find((l) => l.metodo === 'POST' && l.ruta.endsWith('/recomendacion'))
  assert.equal(post.opciones.headers['X-CSRF-Token'], CSRF)
  assert.deepEqual(JSON.parse(post.opciones.body), { reanalizar: false })
  assert.equal(m.detalle.value.estado, 'PENDIENTE') // la recomendación no decide nada
  assert.equal(resoluciones(llamadas).length, 0)

  const html = await renderizar('RecomendacionAgente', {
    recomendacion: recomendacion({ evidencias_no_verificables: 2, limitaciones: ['Mismo clasificador.'] }),
  })
  assert.match(html, /no verificables: <strong[^>]*>2<\/strong>/)
  for (const texto of [
    'Evidencia suficiente', 'Rechazar la apelación', SUGERENCIA, 'Inferencia del modelo · no verificada',
    'Evidencias verificadas', 'Comprobadas por el servidor', 'obtener_incidente · categoria', '>OFG<',
    'reevaluar_comentario · probabilidades.OFG', '0.91', 'Citas descartadas por no verificables',
    'Mismo clasificador.', 'anthropic · modelo-de-prueba', 'Orientativa',
  ]) {
    assert.ok(html.includes(texto), texto)
  }
  // La inferencia nunca aparece dentro de la lista de evidencias verificadas.
  const lista = html.slice(html.indexOf('rec-evidencias'), html.indexOf('Citas descartadas'))
  assert.equal(lista.includes(SUGERENCIA), false)
})

// ================================================================== 2
test('2. recomendación insuficiente o limitada', async () => {
  const ins = await renderizar('RecomendacionAgente', {
    recomendacion: recomendacion({
      decision_sugerida: null, suficiencia: 'INSUFICIENTE', evidencias: [],
      limitaciones: ['Falta el incidente.'], justificacion_sugerida: 'No hay datos suficientes.',
    }),
  })
  for (const texto of ['Evidencia insuficiente', 'badge-restringido', 'Sin decisión sugerida', 'no respalda ninguna decisión',
    'No hay evidencias verificadas.', 'Falta el incidente.']) {
    assert.ok(ins.includes(texto), texto)
  }
  assert.doesNotMatch(ins, /Aprobar la apelación|Rechazar la apelación/)
  const lim = await renderizar('RecomendacionAgente', {
    recomendacion: recomendacion({ suficiencia: 'LIMITADA', evidencias_no_verificables: 1, limitaciones: ['Se omitieron 1 cita(s).'] }),
  })
  assert.ok(lim.includes('Evidencia limitada') && lim.includes('badge-advertencia'))
  assert.match(lim, /no verificables: <strong[^>]*>1<\/strong>/)
})

// ================================================================== 3
test('3. sin recomendación o con el agente caído: mensaje claro y resolución manual posible', async () => {
  const { r, estado, llamadas } = await montar()
  const vacia = await renderizar('RecomendacionAgente', { sinRecomendacion: true })
  assert.ok(vacia.includes('Todavía no hay recomendación') && vacia.includes('resolver manualmente'))

  estado.respuestaRecomendacion = () =>
    json(503, { detail: { mensaje: 'No disponible.', resolucion_manual_disponible: true } })
  assert.equal(await r.solicitarRecomendacion(), false)
  assert.match(r.errorRecomendacion.value, /no está disponible\. Puedes resolver la apelación manualmente/)
  assert.equal(r.recomendacion.value, null)
  assert.equal(r.cargandoRecomendacion.value, false)

  estado.respuestaRecomendacion = () =>
    json(502, { detail: { estado: 'FALLIDO', codigo_error: 'RESPUESTA_INVALIDA', mensaje: 'x' } })
  await r.solicitarRecomendacion()
  assert.match(r.errorRecomendacion.value, /código RESPUESTA_INVALIDA.*sigue pendiente/)

  estado.respuestaRecomendacion = () => json(429, { detail: { limite: 'POR_HORA', mensaje: 'x' } }, { 'Retry-After': '90' })
  await r.solicitarRecomendacion()
  assert.match(r.errorRecomendacion.value, /límite horario de análisis del agente. .*1 min 30 s. Puedes resolver la apelación manualmente/)

  // Sin recomendación, la resolución manual funciona (sin recomendacion_id).
  r.justificacion.value = 'Decisión manual tras revisar el caso.'
  assert.equal(await r.resolver('RECHAZADA'), true)
  assert.equal('recomendacion_id' in cuerpoDe(resoluciones(llamadas)[0]), false)
  assert.equal(r.resultado.value.decision.coincide_con_ia, null)
})

// ================================================================== 4
test('4. la justificación sugerida es solo un borrador editable', async () => {
  const { r, llamadas } = await montar()
  await r.solicitarRecomendacion()
  assert.equal(r.justificacion.value, '') // nunca se copia sola
  assert.equal(resoluciones(llamadas).length, 0) // ni se envía sola
  assert.equal(r.usarSugerencia(), true)
  assert.equal(r.justificacion.value, SUGERENCIA)
  r.justificacion.value = `${SUGERENCIA} Además, el comentario se dirige a una persona concreta.`
  assert.equal(await r.resolver('RECHAZADA'), true)
  const cuerpo = cuerpoDe(resoluciones(llamadas)[0])
  assert.equal(cuerpo.justificacion, `${SUGERENCIA} Además, el comentario se dirige a una persona concreta.`)

  const html = await renderizar('FormularioResolucion', { modelValue: '', haySugerencia: true })
  assert.ok(html.includes('Usar la justificación sugerida como borrador'))
  assert.doesNotMatch(html, /<textarea[^>]*(readonly|disabled)/)
})

// ================================================================== 5
test('5. justificación vacía o con solo espacios: no se envía', async () => {
  const { r, llamadas } = await montar()
  for (const texto of ['', '   ', '\n\t  ']) {
    r.justificacion.value = texto
    assert.equal(await r.resolver('APROBADA'), false, JSON.stringify(texto))
    assert.match(r.errorResolucion.value, /obligatoria/)
  }
  assert.equal(resoluciones(llamadas).length, 0)
  assert.equal(validarJustificacion(null).valida, false)
  const html = await renderizar('FormularioResolucion', { modelValue: '    ' })
  assert.equal((html.match(/<button[^>]*disabled[^>]*>\s*(Aprobar|Rechazar) apelación/g) || []).length, 2)
  assert.ok(html.includes('0 / 1000'))
  assert.ok(html.includes('no puede estar vacía'))
})

// ================================================================== 6
test('6. más de 1000 caracteres (tras recortar espacios): no se envía', async () => {
  const { r, llamadas } = await montar()
  r.justificacion.value = 'x'.repeat(MAX_JUSTIFICACION + 1)
  assert.equal(await r.resolver('RECHAZADA'), false)
  assert.match(r.errorResolucion.value, /máximo de 1000/)
  assert.equal(resoluciones(llamadas).length, 0)
  const largo = await renderizar('FormularioResolucion', { modelValue: 'y'.repeat(1001) })
  assert.ok(largo.includes('1001 / 1000') && largo.includes('contador-excedido'))
  assert.equal((largo.match(/<button[^>]*disabled[^>]*>\s*(Aprobar|Rechazar) apelación/g) || []).length, 2)
  // Exactamente 1000 tras recortar sí es válido, y se envía recortada.
  r.justificacion.value = `   ${'z'.repeat(1000)}   `
  assert.equal(await r.resolver('RECHAZADA'), true)
  assert.equal(cuerpoDe(resoluciones(llamadas)[0]).justificacion, 'z'.repeat(1000))
})

// ================================================================== 7
test('7. aprobar con justificación válida: solo /resolucion, con CSRF y recomendación citada', async () => {
  const { m, r, llamadas, estado } = await montar()
  await r.solicitarRecomendacion()
  estado.recomendacion = recomendacion()
  r.justificacion.value = '  Era una cita textual, no un insulto dirigido.  '
  assert.equal(await r.resolver('APROBADA'), true)
  const [llamada] = resoluciones(llamadas)
  assert.equal(llamada.ruta, `${BASE}/${ID}/resolucion`)
  assert.equal(llamada.opciones.headers['X-CSRF-Token'], CSRF)
  assert.equal(llamada.opciones.credentials, 'include')
  assert.deepEqual(cuerpoDe(llamada), {
    decision: 'APROBADA',
    justificacion: 'Era una cita textual, no un insulto dirigido.',
    recomendacion_id: 'rec-1111',
  })
  assert.equal(r.resultado.value.apelacion.estado, 'APROBADA')
  assert.equal(m.detalle.value.estado, 'APROBADA')
  assert.equal(llamadas.some((l) => /\/(aprobar|rechazar)$/.test(l.ruta)), false)
  const html = await renderizar('FormularioResolucion', { modelValue: '', resultado: r.resultado.value })
  assert.ok(html.includes('Apelación aprobada')) // confirmación de la operación
  // La justificación ya no se repite aquí: se muestra en «Resolución» del detalle.
  assert.equal(html.includes('Era una cita textual, no un insulto dirigido.'), false)
  assert.doesNotMatch(html, /<textarea/)
})

// ================================================================== 8
test('8. rechazar con justificación válida', async () => {
  const { m, r, llamadas } = await montar()
  r.justificacion.value = 'Insulto directo a otra persona.'
  assert.equal(await r.resolver('RECHAZADA'), true)
  assert.deepEqual(cuerpoDe(resoluciones(llamadas)[0]), {
    decision: 'RECHAZADA',
    justificacion: 'Insulto directo a otra persona.',
  })
  assert.equal(m.detalle.value.estado, 'RECHAZADA')
  assert.equal(await r.resolver('PENDIENTE'), false) // decisiones inválidas nunca se envían
})

// ================================================================== 9
test('9. sin doble envío: mientras está en curso ni después de resolver', async () => {
  const { r, llamadas, estado } = await montar()
  let soltar
  estado.retenerResolucion = new Promise((res) => (soltar = res))
  r.justificacion.value = 'Revisado.'
  const primera = r.resolver('APROBADA')
  await esperar()
  assert.equal(r.enviando.value, true)
  assert.equal(r.decisionEnCurso.value, 'APROBADA')
  assert.equal(await r.resolver('APROBADA'), false)
  assert.equal(await r.resolver('RECHAZADA'), false)
  const html = await renderizar('FormularioResolucion', { modelValue: 'Revisado.', enviando: true, decisionEnCurso: 'APROBADA' })
  assert.ok(html.includes('Aprobando…'))
  assert.match(html, /<textarea[^>]*disabled/)
  soltar()
  assert.equal(await primera, true)
  assert.equal(r.enviando.value, false)
  assert.equal(await r.resolver('RECHAZADA'), false) // ya resuelta en este panel
  assert.equal(resoluciones(llamadas).length, 1)
})

// ================================================================== 10
test('10. errores HTTP de la resolución', async () => {
  // 422 y 429 y 503: mensaje y la apelación sigue pendiente y editable.
  for (const [status, detalle, cabeceras, patron] of [
    [422, [{ type: 'string_too_short', loc: ['body', 'justificacion'] }], {}, /entre 1 y 1000/],
    [422, 'La recomendación indicada no existe para esta apelación.', {}, /no existe para esta apelación/],
    [429, { mensaje: 'x' }, { 'Retry-After': '30' }, /Demasiadas solicitudes.*30 s/],
    [503, 'No configurado.', {}, /No se registró ninguna decisión/],
  ]) {
    const { m, r, estado } = await montar()
    estado.respuestaResolucion = () => json(status, { detail: detalle }, cabeceras)
    r.justificacion.value = 'Revisado.'
    assert.equal(await r.resolver('APROBADA'), false)
    assert.match(r.errorResolucion.value, patron, String(status))
    assert.equal(m.detalle.value.estado, 'PENDIENTE')
    assert.equal(r.justificacion.value, 'Revisado.') // no se pierde lo escrito
    assert.equal(m.autenticado.value, true)
  }

  // 409 EXPIRADA: se recarga el estado real y el formulario se cierra.
  {
    const { m, r, estado } = await montar()
    estado.apelacion = { ...estado.apelacion, estado: 'EXPIRADA' }
    estado.respuestaResolucion = () => json(409, { detail: { estado: 'EXPIRADA', mensaje: 'Expiró.' } })
    r.justificacion.value = 'Revisado.'
    assert.equal(await r.resolver('APROBADA'), false)
    await esperar()
    assert.match(r.errorResolucion.value, /expiró/)
    assert.equal(m.detalle.value.estado, 'EXPIRADA')
    assert.equal(m.seleccionadaId.value, ID) // sigue visible con su estado real
    assert.deepEqual(m.pendientes.value, [])
    assert.ok(r.auditoria.value)
    const html = await renderizar('FormularioResolucion', { modelValue: 'Revisado.', estadoActual: 'EXPIRADA', error: r.errorResolucion.value })
    assert.ok(html.includes('ya no está pendiente') && html.includes('EXPIRADA'))
    assert.doesNotMatch(html, /<textarea|Aprobar apelación/)
  }

  // 409 ya resuelta por otro moderador.
  {
    const { m, r, estado } = await montar()
    estado.apelacion = { ...estado.apelacion, estado: 'RECHAZADA' }
    r.justificacion.value = 'Revisado.'
    assert.equal(await r.resolver('APROBADA'), false)
    await esperar()
    assert.match(r.errorResolucion.value, /ya fue resuelta/)
    assert.equal(m.detalle.value.estado, 'RECHAZADA')
  }

  // 403: se renueva el CSRF y se reintenta UNA vez (mismo mecanismo que 4E).
  {
    const { r, estado, llamadas } = await montar()
    let veces = 0
    estado.respuestaResolucion = () => (veces++ === 0 ? json(403, { detail: 'CSRF' }) : json(409, { detail: 'La apelación ya fue resuelta.' }))
    r.justificacion.value = 'Revisado.'
    await r.resolver('APROBADA')
    assert.equal(resoluciones(llamadas).length, 2)
    assert.equal(llamadas.filter((l) => l.ruta === '/moderador/sesion').length, 2)
  }

  // 401: la sesión terminó -> se limpia todo y se vuelve al login.
  {
    const { m, r, estado } = await montar()
    estado.respuestaResolucion = () => json(401, { detail: 'No autorizado.' })
    r.justificacion.value = 'Revisado.'
    assert.equal(await r.resolver('APROBADA'), false)
    assert.equal(m.autenticado.value, false)
    assert.equal(m.detalle.value, null)
    assert.equal(r.justificacion.value, '')
    assert.match(m.errorSesion.value, /sesión de moderador terminó/)
  }

  // Mensajes de la recomendación por código.
  assert.match(mensajeErrorRecomendacion({ status: 409, detalle: { mensaje: 'x' } }), /análisis en curso/)
  assert.match(mensajeErrorRecomendacion({ status: 409, detalle: { estado: 'APROBADA' } }), /estado: APROBADA/)
  assert.match(mensajeErrorRecomendacion({ status: 503, codigoError: 'CLASIFICADOR_NO_DISPONIBLE' }), /CLASIFICADOR_NO_DISPONIBLE.*manualmente/)
  assert.match(mensajeErrorResolucion({ status: 404 }), /ya no existe/)
})

// ================================================================== 11
test('11. después de resolver se actualiza la lista y se muestra el estado final', async () => {
  const { m, r, llamadas } = await montar()
  assert.deepEqual(m.pendientes.value.map((a) => a.id), [ID])
  const listasAntes = llamadas.filter((l) => l.metodo === 'GET' && l.ruta === BASE).length
  r.justificacion.value = 'Revisado.'
  await r.resolver('RECHAZADA')
  await esperar()
  assert.equal(llamadas.filter((l) => l.metodo === 'GET' && l.ruta === BASE).length, listasAntes + 1)
  assert.deepEqual(m.pendientes.value, [])
  assert.equal(m.seleccionadaId.value, ID) // se mantiene para ver resultado y auditoría
  assert.equal(m.detalle.value.estado, 'RECHAZADA')
  // Al elegir otra apelación se limpia todo lo de la anterior.
  await m.seleccionar('otra-apelacion')
  assert.equal(r.resultado.value, null)
  assert.equal(r.justificacion.value, '')
})

// ================================================================== 12
test('12. auditoría: sugerencia del agente y decisión humana nunca se confunden', async () => {
  const { r, estado } = await montar()
  await r.solicitarRecomendacion()
  estado.recomendacion = recomendacion() // sugiere RECHAZAR
  r.justificacion.value = 'Era una cita: apruebo pese a la sugerencia.'
  await r.resolver('APROBADA')
  await esperar()
  const { recomendaciones_ia, decisiones_humanas } = r.auditoria.value
  assert.equal(recomendaciones_ia[0].decision_sugerida, 'RECHAZAR')
  assert.equal(decisiones_humanas[0].decision, 'APROBADA')
  assert.equal(decisiones_humanas[0].coincide_con_ia, false)

  const html = await renderizar('AuditoriaApelacion', {
    auditoria: { ...r.auditoria.value, decisiones_humanas: [{ ...decisiones_humanas[0], session_id: 'sesion-secreta' }] },
  })
  const humano = html.slice(html.indexOf('Decisión final del moderador'), html.indexOf('Recomendaciones del agente'))
  const ia = html.slice(html.indexOf('Recomendaciones del agente'))
  assert.ok(humano.includes('Apelación aprobada') && humano.includes('Justificación humana'))
  assert.ok(humano.includes('Era una cita: apruebo pese a la sugerencia.'))
  assert.ok(humano.includes('Contradice la sugerencia del agente'))
  assert.ok(ia.includes('Rechazar la apelación') && ia.includes('No es una decisión'))
  assert.equal(ia.includes('Era una cita: apruebo'), false) // la justificación humana no se atribuye a la IA
  assert.equal(humano.includes(SUGERENCIA) || ia.includes(SUGERENCIA), false) // ni la sugerida como humana
  assert.equal(html.includes('sesion-secreta'), false)

  const coincide = await renderizar('AuditoriaApelacion', {
    auditoria: { recomendaciones_ia: [], decisiones_humanas: [{ ...decisiones_humanas[0], decision: 'RECHAZADA', coincide_con_ia: true }] },
  })
  assert.ok(coincide.includes('Coincide con la sugerencia del agente'))
  const manual = await renderizar('AuditoriaApelacion', {
    auditoria: { recomendaciones_ia: [], decisiones_humanas: [{ ...decisiones_humanas[0], coincide_con_ia: null, decision_sugerida: null }] },
  })
  assert.ok(manual.includes('Sin sugerencia de referencia') && manual.includes('El agente no emitió recomendaciones.'))
})

// ================================================================== extra
test('el frontend nunca usa las rutas retiradas /aprobar ni /rechazar ni v-html', () => {
  const src = fileURLToPath(new URL('../src', import.meta.url))
  const archivos = []
  const recorrer = (d) => {
    for (const n of readdirSync(d)) {
      const p = join(d, n)
      if (statSync(p).isDirectory()) recorrer(p)
      else if (/\.(js|vue)$/.test(n)) archivos.push(p)
    }
  }
  recorrer(src)
  for (const archivo of archivos) {
    const codigo = readFileSync(archivo, 'utf8')
    assert.doesNotMatch(codigo, /['"`/]\/?(aprobar|rechazar)['"`]/, archivo)
    assert.doesNotMatch(codigo, /\$\{[^}]*\}\/(aprobar|rechazar)\b/, archivo)
    assert.doesNotMatch(codigo, /v-html/, archivo)
  }
})

test('PanelModerador sigue renderizando sin sesión (sin solicitudes en SSR)', async () => {
  const html = await renderizar('PanelModerador', {
    solicitarApi: async () => {
      throw new Error('sin red')
    },
  })
  assert.ok(html.includes('Comprobando la sesión de moderador'))
})

// ================================================ 404: ruta vs. apelación
// FastAPI responde {"detail":"Not Found"} si la RUTA no existe en el proceso
// (backend desactualizado) y "Apelación no encontrada." si no existe la apelación.
const RUTA_INEXISTENTE = () => json(404, { detail: 'Not Found' })
const APELACION_INEXISTENTE = () => json(404, { detail: 'Apelación no encontrada.' })

test('404 de ruta inexistente vs. apelación inexistente: mensajes distintos', () => {
  const ruta = { status: 404, detalle: 'Not Found' }
  const apelacion = { status: 404, detalle: 'Apelación no encontrada.' }
  assert.equal(esRutaInexistente(ruta), true)
  assert.equal(esRutaInexistente(apelacion), false)
  assert.equal(esRutaInexistente({ status: 404, detalle: { mensaje: 'Not Found' } }), false)
  assert.equal(esRutaInexistente({ status: 500, detalle: 'Not Found' }), false)
  assert.match(MENSAJE_BACKEND_DESACTUALIZADO, /backend desactualizado.*Reinícialo/)
  for (const mensaje of [mensajeErrorRecomendacion, mensajeErrorResolucion, mensajeErrorAuditoria]) {
    assert.equal(mensaje(ruta), MENSAJE_BACKEND_DESACTUALIZADO, mensaje.name)
    assert.equal(mensaje(apelacion), 'La apelación ya no existe.', mensaje.name)
  }
})

test('404 de ruta inexistente en el flujo: recomendación, carga inicial, resolución y auditoría', async () => {
  // Carga inicial: NO se interpreta como "todavía no hay recomendación".
  {
    const b = backend()
    b.estado.respuestaGetRecomendacion = RUTA_INEXISTENTE
    const m = useModerador({ solicitarAPI: b.solicitarAPI })
    await m.verificarSesion()
    await m.seleccionar(ID)
    await esperar()
    assert.equal(m.resolucion.sinRecomendacion.value, false)
    assert.equal(m.resolucion.errorRecomendacion.value, MENSAJE_BACKEND_DESACTUALIZADO)
    assert.equal(m.autenticado.value, true)
  }
  // Solicitar recomendación.
  {
    const { r, estado } = await montar()
    estado.respuestaRecomendacion = RUTA_INEXISTENTE
    assert.equal(await r.solicitarRecomendacion(), false)
    assert.equal(r.errorRecomendacion.value, MENSAJE_BACKEND_DESACTUALIZADO)
  }
  // Resolver: mensaje de backend desactualizado y la apelación sigue pendiente.
  {
    const { m, r, estado } = await montar()
    estado.respuestaResolucion = RUTA_INEXISTENTE
    r.justificacion.value = 'Revisado.'
    assert.equal(await r.resolver('APROBADA'), false)
    assert.equal(r.errorResolucion.value, MENSAJE_BACKEND_DESACTUALIZADO)
    assert.equal(m.detalle.value.estado, 'PENDIENTE')
    assert.equal(r.justificacion.value, 'Revisado.')
  }
  // Auditoría.
  {
    const { r, estado } = await montar()
    estado.respuestaAuditoria = RUTA_INEXISTENTE
    await r.cargarAuditoria()
    assert.equal(r.errorAuditoria.value, MENSAJE_BACKEND_DESACTUALIZADO)
  }
})

test('404 de apelación inexistente conserva su tratamiento', async () => {
  {
    // Carga inicial: 404 normal = aún no hay recomendación (sin error visible).
    const b = backend()
    b.estado.respuestaGetRecomendacion = () => json(404, { detail: 'No hay recomendaciones para esta apelación.' })
    const m = useModerador({ solicitarAPI: b.solicitarAPI })
    await m.verificarSesion()
    await m.seleccionar(ID)
    await esperar()
    assert.equal(m.resolucion.sinRecomendacion.value, true)
    assert.equal(m.resolucion.errorRecomendacion.value, '')
  }
  {
    const { r, estado } = await montar()
    estado.respuestaRecomendacion = APELACION_INEXISTENTE
    await r.solicitarRecomendacion()
    assert.equal(r.errorRecomendacion.value, 'La apelación ya no existe.')
    estado.respuestaResolucion = APELACION_INEXISTENTE
    r.justificacion.value = 'Revisado.'
    await r.resolver('RECHAZADA')
    assert.equal(r.errorResolucion.value, 'La apelación ya no existe.')
    estado.respuestaAuditoria = APELACION_INEXISTENTE
    await r.cargarAuditoria()
    assert.equal(r.errorAuditoria.value, 'La apelación ya no existe.')
  }
})

test('los demás códigos HTTP conservan su tratamiento (ninguno se confunde con "backend desactualizado")', () => {
  const casos = [
    [mensajeErrorRecomendacion, { status: 401 }, /sesión de moderador terminó/],
    [mensajeErrorRecomendacion, { status: 403 }, /rechazada por seguridad/],
    [mensajeErrorRecomendacion, { status: 409, detalle: { estado: 'RECHAZADA' } }, /ya no está pendiente/],
    [mensajeErrorRecomendacion, { status: 429, reintentarDespuesSegundos: 30 }, /^El servidor rechazó la solicitud por un límite de uso. .*30 s. Puedes resolver la apelación manualmente.$/],
    [mensajeErrorRecomendacion, { status: 502, codigoError: 'X_Y' }, /código X_Y/],
    [mensajeErrorRecomendacion, { status: 503, detalle: { resolucion_manual_disponible: true } }, /no está disponible/],
    [mensajeErrorResolucion, { status: 409, detalle: { estado: 'EXPIRADA' } }, /expiró/],
    [mensajeErrorResolucion, { status: 422, detalle: [{ loc: ['body'] }] }, /entre 1 y 1000/],
    [mensajeErrorResolucion, { status: 429 }, /Demasiadas solicitudes/],
    [mensajeErrorResolucion, { status: 503 }, /No se registró ninguna decisión/],
    [mensajeErrorAuditoria, { status: 401 }, /sesión de moderador terminó/],
    [mensajeErrorAuditoria, { status: 503 }, /no está disponible/],
  ]
  for (const [fn, err, patron] of casos) {
    const texto = fn(err)
    assert.match(texto, patron, `${fn.name} ${err.status}`)
    assert.notEqual(texto, MENSAJE_BACKEND_DESACTUALIZADO)
  }
})

// ===================================== CSS: la lista no invade el detalle
test('CSS: los elementos de la rejilla no desbordan su columna y la fila puede partirse', async () => {
  const leer = (f) => readFileSync(fileURLToPath(new URL(`../src/components/${f}`, import.meta.url)), 'utf8')
  const estilo = (f) => leer(f).slice(leer(f).indexOf('<style'))
  const regla = (css, selector) => {
    const i = css.indexOf(`${selector} {`)
    assert.ok(i >= 0, selector)
    return css.slice(i, css.indexOf('}', i))
  }
  const panel = estilo('PanelModerador.vue')
  assert.match(regla(panel, '.revision-grid'), /grid-template-columns: minmax\(260px, 1fr\) 2fr/) // dos columnas
  assert.match(regla(panel, '.revision-grid > *'), /min-width: 0/)
  const lista = estilo('ListaPendientes.vue')
  const fila = regla(lista, '.pendiente')
  assert.match(fila, /display: flex/)
  assert.match(fila, /flex-wrap: wrap/)
  assert.doesNotMatch(fila, /grid-template-columns/)
  assert.match(regla(lista, '.pendiente-fecha'), /min-width: 0/)
  const etiqueta = regla(lista, '.pendiente :deep(.decision-badge)')
  assert.match(etiqueta, /margin-bottom: 0/)
  assert.match(etiqueta, /margin-left: auto/)

  // Compilado con ámbito (como en Vite), el selector exige el atributo solo en
  // la fila, así que alcanza a la etiqueta (raíz del componente hijo
  // EstadoApelacion) aunque esta no lleve el atributo del padre.
  const fuente = lista.slice(lista.indexOf('>') + 1, lista.lastIndexOf('</style>'))
  const { code, errors } = compileStyle({ source: fuente, filename: 'ListaPendientes.vue', id: 'data-v-prueba', scoped: true })
  assert.deepEqual(errors, [])
  assert.match(code, /\.pendiente\[data-v-prueba\] \.decision-badge \{[^}]*margin-bottom: 0/)
  const html = await renderizar('ListaPendientes', { apelaciones: [{ ...APELACION }], cargadas: true })
  assert.match(html, /class="pendiente"[^>]*data-v-[a-z0-9]+[^>]*>[\s\S]*class="decision-badge/)
})

// ================================================================== Caso de uso 2
const analisisPosts = (llamadas) => llamadas.filter((l) => l.metodo === 'POST' && l.ruta.endsWith('/analisis'))

test('caso 2: «Analizar con el agente» llama a /analisis con el id completo, el texto y reanalizar=false', async () => {
  const { m, r, llamadas } = await montar()
  assert.equal(r.textoAnalisis.value, TEXTO_ANALISIS_INICIAL)
  assert.equal(await r.analizarConAgente(), true)
  const posts = analisisPosts(llamadas)
  assert.equal(posts.length, 1)
  assert.equal(posts[0].ruta, `${BASE}/${ID}/analisis`) // UUID completo, no el id corto
  assert.equal(posts[0].opciones.headers['X-CSRF-Token'], CSRF)
  assert.deepEqual(cuerpoDe(posts[0]), { texto: TEXTO_ANALISIS_INICIAL, reanalizar: false })
  assert.equal(r.analisisAgente.value.accion, 'ANALIZAR')
  assert.equal(r.errorAnalisis.value, '')
  assert.equal(r.cargandoAnalisis.value, false)
  // No toca la recomendación ni decide nada.
  assert.equal(r.recomendacion.value, null)
  assert.equal(llamadas.some((l) => l.metodo === 'POST' && l.ruta.endsWith('/recomendacion')), false)
  assert.equal(resoluciones(llamadas).length, 0)
  assert.equal(m.detalle.value.estado, 'PENDIENTE')
})

test('caso 2: se envía el texto editado y una respuesta sin análisis (triaje) se muestra tal cual', async () => {
  const { r, estado, llamadas } = await montar()
  estado.respuestaAnalisis = () => json(200, { accion: 'FUERA_DE_ALCANCE', mensaje: 'Fuera de alcance.' })
  r.textoAnalisis.value = 'Dame una receta'
  assert.equal(await r.analizarConAgente(), true)
  assert.equal(cuerpoDe(analisisPosts(llamadas)[0]).texto, 'Dame una receta')
  const html = await renderizar('AnalisisAgente', { analisis: r.analisisAgente.value, puedeAnalizar: true })
  assert.ok(html.includes('FUERA_DE_ALCANCE') && html.includes('Fuera de alcance.'))
  assert.equal(html.includes('Traza de herramientas'), false)
})

test('caso 2: un error (triaje real deshabilitado) se muestra y el botón de recomendación sigue funcionando', async () => {
  const { r, estado } = await montar()
  estado.respuestaAnalisis = () =>
    json(503, { detail: { codigo_error: 'TRIAJE_REAL_DESHABILITADO', mensaje: 'x' } })
  assert.equal(await r.analizarConAgente(), false)
  assert.match(r.errorAnalisis.value, /TRIAJE_REAL_DESHABILITADO/)
  assert.equal(r.analisisAgente.value, null)
  assert.equal(r.errorRecomendacion.value, '') // errores independientes
  assert.equal(await r.solicitarRecomendacion(), true)
  assert.equal(r.recomendacion.value.recomendacion_id, 'rec-1111')
})

test('caso 2: el componente muestra campo, botón, acción del triaje, ruta y traza de herramientas', async () => {
  const inicial = await renderizar('AnalisisAgente', { modelValue: TEXTO_ANALISIS_INICIAL, puedeAnalizar: true })
  assert.ok(inicial.includes('Analizar con el agente'))
  assert.ok(inicial.includes(TEXTO_ANALISIS_INICIAL))
  const html = await renderizar('AnalisisAgente', {
    modelValue: TEXTO_ANALISIS_INICIAL, analisis: analisisConTriaje(), puedeAnalizar: true,
  })
  for (const texto of [
    'Acción del triaje', 'ANALIZAR', 'Rechazar la apelación', 'triaje con modelo: sí',
    'Inferencia del modelo · no verificada', 'Traza de herramientas',
    '1 · obtener_apelacion', '1 · reevaluar_comentario',
  ]) {
    assert.ok(html.includes(texto), texto)
  }
  // Sin apelación pendiente no se ofrece el botón.
  const resuelta = await renderizar('AnalisisAgente', { modelValue: 'x', puedeAnalizar: false })
  assert.equal(resuelta.includes('Analizar con el agente'), false)
})
