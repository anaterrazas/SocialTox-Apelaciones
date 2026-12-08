// Etapa 4H: la sesión del usuario se actualiza sola tras una apelación
// aprobada (aviso inmediato + sondeo de respaldo cada 20 s) y los 429 del
// agente se distinguen por su origen. Sin red: fetch y temporizadores son dobles.
//   node --test tests/sesion.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { computed, createSSRApp, effectScope, h, nextTick, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

import { crearSolicitarAPI } from '../src/utils/clienteApi.js'
import { useApelaciones } from '../src/composables/useApelaciones.js'
import { INTERVALO_SONDEO_SESION_MS, useSondeoApelaciones, useSondeoSesion } from '../src/composables/useSondeoSesion.js'
import { mensajeErrorRecomendacion, mensajeLimite429 } from '../src/utils/moderador.js'

const json = (status, cuerpo, cabeceras = {}) => new Response(JSON.stringify(cuerpo), { status, headers: cabeceras })
const ap = (id, estado) => ({
  id, incidente_id: 'inc', motivo: 'm', estado,
  fecha_creacion: '2026-12-07T09:00:00+00:00', fecha_resolucion: null, justificacion: null,
})

// Temporizador simulado: registra intervalos y permite disparar sus funciones.
function temporizadorFalso() {
  const activos = new Map()
  const creados = []
  let siguiente = 1
  return {
    activos,
    creados,
    setInterval(fn, ms) {
      const id = siguiente++
      activos.set(id, fn)
      creados.push({ id, ms })
      return id
    },
    clearInterval(id) {
      activos.delete(id)
    },
    async disparar() {
      for (const fn of [...activos.values()]) await fn()
    },
  }
}

// ================================================================== A. aviso inmediato
function apelacionesCon(rutas, { bloqueado = true } = {}) {
  const avisos = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url) => {
      const ruta = url.replace('http://api.test/api', '')
      const r = rutas[ruta]
      if (!r) throw new Error(`ruta no simulada: ${ruta}`)
      return r()
    },
  })
  const b = ref(bloqueado)
  const a = useApelaciones({
    solicitarAPI, bloqueado: b, sesionLista: ref(true), alDetectarAprobada: () => avisos.push(Date.now()),
  })
  return { a, avisos, bloqueado: b }
}

test('A. la lista con una apelación APROBADA avisa (una vez por apelación) para reconsultar la sesión', async () => {
  let lista = [ap('ap-1', 'APROBADA')]
  const { a, avisos } = apelacionesCon({ '/apelaciones': () => json(200, lista) })
  await a.cargarApelaciones()
  assert.equal(avisos.length, 1)
  await a.cargarApelaciones() // la misma apelación: no se repite
  assert.equal(avisos.length, 1)
  lista = [ap('ap-1', 'APROBADA'), ap('ap-2', 'APROBADA')]
  await a.cargarApelaciones() // otra apelación aprobada: nuevo aviso
  assert.equal(avisos.length, 2)
})

test('A. el detalle que pasa de PENDIENTE a APROBADA también avisa', async () => {
  const { a, avisos } = apelacionesCon({
    '/apelaciones': () => json(200, [ap('ap-1', 'PENDIENTE')]),
    '/apelaciones/ap-1': () => json(200, { ...ap('ap-1', 'APROBADA'), justificacion: 'Era una cita.' }),
  })
  await a.cargarApelaciones()
  assert.equal(avisos.length, 0)
  assert.equal(a.hayPendiente.value, true)
  await a.verDetalle('ap-1')
  assert.equal(avisos.length, 1)
  assert.equal(a.hayPendiente.value, false)
})

test('A. sin sesión bloqueada, ni PENDIENTE ni RECHAZADA provocan avisos', async () => {
  const sinBloqueo = apelacionesCon({ '/apelaciones': () => json(200, [ap('ap-1', 'APROBADA')]) }, { bloqueado: false })
  await sinBloqueo.a.cargarApelaciones()
  assert.equal(sinBloqueo.avisos.length, 0)
  const otras = apelacionesCon({ '/apelaciones': () => json(200, [ap('a', 'PENDIENTE'), ap('b', 'RECHAZADA'), ap('c', 'EXPIRADA')]) })
  await otras.a.cargarApelaciones()
  assert.equal(otras.avisos.length, 0)
})

// ================================================================== A. sondeo
function sondeo(activoInicial = false) {
  const t = temporizadorFalso()
  const activo = ref(activoInicial)
  const llamadas = { n: 0 }
  let resolver = null
  const ambito = effectScope()
  const s = ambito.run(() =>
    useSondeoSesion({
      activo,
      verificar: () => {
        llamadas.n++
        return new Promise((r) => (resolver = r))
      },
      temporizador: t,
    }),
  )
  return { t, activo, llamadas, s, ambito, terminar: () => resolver?.() }
}

test('sondeo: arranca cada 20 s solo mientras está activo y consulta la sesión', async () => {
  assert.equal(INTERVALO_SONDEO_SESION_MS, 20000)
  const { t, activo, llamadas, s, terminar } = sondeo(false)
  assert.equal(t.activos.size, 0)
  activo.value = true
  await nextTick()
  assert.equal(t.activos.size, 1)
  assert.deepEqual(t.creados.map((c) => c.ms), [20000])
  assert.equal(s.enMarcha(), true)
  const tic = t.disparar()
  assert.equal(llamadas.n, 1)
  terminar()
  await tic
})

test('sondeo: sin intervalos duplicados ni verificaciones solapadas', async () => {
  const { t, activo, llamadas, terminar } = sondeo(true)
  assert.equal(t.activos.size, 1)
  activo.value = false
  await nextTick()
  activo.value = true
  await nextTick()
  assert.equal(t.activos.size, 1) // reactivado: sigue habiendo uno solo
  // Una verificación en curso: los tics siguientes no lanzan otra.
  const primero = t.disparar()
  await t.disparar()
  await t.disparar()
  assert.equal(llamadas.n, 1)
  terminar()
  await primero
  const siguiente = t.disparar()
  assert.equal(llamadas.n, 2)
  terminar()
  await siguiente
})

test('sondeo: se detiene al desbloquearse o al no quedar pendientes', async () => {
  const { t, activo, llamadas } = sondeo(true)
  const [{ id }] = t.creados
  const fn = t.activos.get(id)
  activo.value = false
  await nextTick()
  assert.equal(t.activos.size, 0)
  await fn() // un tic ya en cola no consulta nada
  assert.equal(llamadas.n, 0)
})

test('sondeo: se detiene al desmontar y no actualiza nada después', async () => {
  const { t, activo, llamadas, ambito } = sondeo(true)
  const fn = [...t.activos.values()][0]
  ambito.stop() // equivale al desmontaje del componente
  assert.equal(t.activos.size, 0)
  await fn()
  assert.equal(llamadas.n, 0)
  activo.value = false
  activo.value = true
  await nextTick()
  assert.equal(t.activos.size, 0) // no se reactiva tras desmontar
})

test('sondeo: un fallo de la verificación no lo detiene', async () => {
  const t = temporizadorFalso()
  let n = 0
  const ambito = effectScope()
  ambito.run(() => useSondeoSesion({ activo: ref(true), verificar: async () => { n++; throw new Error('red') }, temporizador: t }))
  await t.disparar()
  await t.disparar()
  assert.equal(n, 2)
  assert.equal(t.activos.size, 1)
  ambito.stop()
})

// ================================================================== A. integración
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
const fuente = (f) => readFileSync(fileURLToPath(new URL(`../src/${f}`, import.meta.url)), 'utf8')

test('A. App.vue reutiliza verificarFinRestriccion y el componente emite la petición', () => {
  assert.match(fuente('App.vue'), /<ApelacionesUsuario[\s\S]*?@verificar-sesion="verificarFinRestriccion"/)
  const comp = fuente('components/ApelacionesUsuario.vue')
  assert.match(comp, /defineEmits\(\['verificar-sesion'\]\)/)
  assert.match(comp, /alDetectarAprobada: pedirVerificacion/)
  assert.match(comp, /useSondeoApelaciones\(\{[\s\S]*?refrescarEstado,[\s\S]*?verificarSesion: pedirVerificacion,[\s\S]*?\}\)/)
  assert.match(comp, /onMounted\(\(\) => \{\s*montado\.value = true/)
})

test('A. verificarFinRestriccion desbloquea la sesión cuando /api/sesion ya no está restringida', async () => {
  const respuestas = [
    { estado: 'RESTRINGIDO', infracciones: 2, advertencias_vulgaridad: 0, tiempo_restante_segundos: 300,
      fecha_fin: new Date(Date.now() + 300000).toISOString() },
    { estado: 'ACTIVO', infracciones: 2, advertencias_vulgaridad: 0, tiempo_restante_segundos: 0 },
  ]
  const fetchOriginal = globalThis.fetch
  const rutas = []
  globalThis.fetch = async (url) => {
    rutas.push(String(url))
    return json(200, respuestas.shift())
  }
  const ambito = effectScope()
  try {
    const { useSocialTox } = await vite.ssrLoadModule('/src/composables/useSocialTox.js')
    const st = ambito.run(() => useSocialTox())
    await st.verificarFinRestriccion()
    assert.equal(st.bloqueado.value, true)
    await st.verificarFinRestriccion() // lo que dispara el aviso o el sondeo
    assert.equal(st.bloqueado.value, false)
    assert.equal(st.infraccionesSesion.value, 2) // los contadores no cambian
    assert.ok(rutas.every((u) => u.endsWith('/sesion')))
  } finally {
    ambito.stop()
    globalThis.fetch = fetchOriginal
  }
})

test('A. el renderizado en servidor no crea temporizadores de sondeo', async () => {
  const original = globalThis.setInterval
  let creados = 0
  globalThis.setInterval = (...a) => {
    creados++
    return original(...a)
  }
  try {
    const { default: C } = await vite.ssrLoadModule('/src/components/ApelacionesUsuario.vue')
    await renderToString(createSSRApp({
      render: () => h(C, { solicitarApi: async () => { throw new Error('sin red') }, bloqueado: true, sesionLista: true }),
    }))
    assert.equal(creados, 0)
  } finally {
    globalThis.setInterval = original
  }
})

// ================================================================== B. 429 por origen
async function error429(detail, cabeceras = {}) {
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async () => json(429, { detail }, cabeceras),
  })
  try {
    await solicitarAPI('/moderador/apelaciones/x/recomendacion', { method: 'POST', tratar429ComoRestriccion: false, devolverDetalle: true })
  } catch (err) {
    return err
  }
  throw new Error('se esperaba un 429')
}

test('B. LIMITE_LLAMADAS_REALES: límite del proveedor por proceso (rechazo previo y corte a mitad)', async () => {
  const previo = mensajeErrorRecomendacion(await error429({
    codigo_error: 'LIMITE_LLAMADAS_REALES',
    mensaje: 'La solicitud se rechazó antes de contactar al proveedor. No se registró ningún análisis.',
  }))
  assert.match(previo, /^Se alcanzó el límite de llamadas reales al proveedor de IA configurado para este proceso del servidor/)
  assert.match(previo, /Se restablece al reiniciar el backend; no es un límite de esta apelación\./)
  assert.match(previo, /Puedes resolver la apelación manualmente\.$/)
  const corte = mensajeErrorRecomendacion(await error429({ estado: 'FALLIDO', codigo_error: 'LIMITE_LLAMADAS_REALES', mensaje: 'x' }))
  assert.match(corte, /^El análisis se interrumpió: se alcanzó el límite de llamadas reales/)
})

test('B. POR_APELACION, POR_HORA y POR_DIA: límites de análisis del agente', async () => {
  const apel = mensajeLimite429(await error429({ limite: 'POR_APELACION', mensaje: 'Se alcanzó el límite de análisis.' }))
  assert.match(apel, /Esta apelación ya alcanzó el número máximo de análisis/)
  const hora = mensajeLimite429(await error429({ limite: 'POR_HORA', mensaje: 'Se alcanzó el límite de análisis.' }, { 'Retry-After': '120' }))
  assert.equal(hora, 'Se alcanzó el límite horario de análisis del agente. Podrás intentarlo de nuevo en 2 min 00 s.')
  const dia = mensajeLimite429(await error429({ limite: 'POR_DIA', mensaje: 'Se alcanzó el límite de análisis.' }, { 'Retry-After': '3600' }))
  assert.match(dia, /^Se alcanzó el límite diario de análisis del agente\. Podrás intentarlo de nuevo en/)
  // Ninguno se atribuye al proveedor, y el del proveedor no se atribuye a la apelación.
  for (const m of [apel, hora, dia]) assert.doesNotMatch(m, /proveedor|reiniciar/)
})

test('B. un 429 sin origen reconocible recibe un mensaje genérico sin atribuir causa', async () => {
  for (const detail of ['Too Many Requests', { mensaje: 'Límite.' }, { limite: 'OTRO' }, null]) {
    const m = mensajeLimite429(await error429(detail))
    assert.equal(m, 'El servidor rechazó la solicitud por un límite de uso.', JSON.stringify(detail))
  }
})

test('B. otros orígenes identificables: presupuesto y frecuencia', async () => {
  assert.match(mensajeLimite429(await error429({ codigo_error: 'PRESUPUESTO_AGOTADO' })), /presupuesto estimado del proveedor/)
  assert.match(mensajeLimite429(await error429({ limite: 'POR_MINUTO', mensaje: 'Demasiadas solicitudes al agente.' })), /Demasiadas solicitudes/)
})

// ============================================ 4H.1: fin del sondeo tras resolver
// Cableado real de ApelacionesUsuario.vue (useSondeoApelaciones); la sesión la
// reconsulta App.vue (aquí, `reintentos` cuenta esas peticiones).
async function escenarioResolucion(estadoFinal) {
  const t = temporizadorFalso()
  const peticiones = []
  let estadoServidor = 'PENDIENTE'
  let falla = false
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: async (url) => {
      peticiones.push(url.replace('http://api.test/api', ''))
      if (falla) throw new TypeError('Failed to fetch')
      return json(200, [ap('ap-1', estadoServidor)])
    },
  })
  const bloqueado = ref(true)
  const avisos = []
  const reintentos = []
  const ambito = effectScope()
  const a = ambito.run(() => {
    const ap_ = useApelaciones({
      solicitarAPI, bloqueado, sesionLista: ref(true), alDetectarAprobada: () => avisos.push(1),
    })
    useSondeoApelaciones({
      montado: ref(true), bloqueado, hayPendiente: ap_.hayPendiente,
      aprobacionSinConfirmar: ap_.aprobacionSinConfirmar, refrescarEstado: ap_.refrescarEstado,
      cargarApelaciones: ap_.cargarApelaciones, verificarSesion: () => reintentos.push(1), temporizador: t,
    })
    return ap_
  })
  await a.cargarApelaciones()
  await nextTick()
  return {
    t, a, avisos, reintentos, peticiones, bloqueado, ambito,
    resolver: () => (estadoServidor = estadoFinal),
    fallar: (v) => (falla = v),
  }
}

test('4H.1 aprobación: el sondeo detecta APROBADA y pide reconsultar la sesión hasta que se desbloquea', async () => {
  const e = await escenarioResolucion('APROBADA')
  assert.equal(e.t.activos.size, 1)
  await e.t.disparar() // sigue PENDIENTE: el sondeo continúa
  assert.equal(e.t.activos.size, 1)
  assert.equal(e.avisos.length, 0)
  e.resolver()
  await e.t.disparar()
  await nextTick()
  assert.equal(e.avisos.length, 1) // App.vue reconsultaría /api/sesion
  assert.equal(e.a.hayPendiente.value, false)
  // 4H.2: mientras la sesión siga bloqueada, el sondeo sigue para reintentar.
  assert.equal(e.t.activos.size, 1)
  e.bloqueado.value = false // App.vue confirmó el desbloqueo
  await nextTick()
  assert.equal(e.t.activos.size, 0)
  assert.equal(e.t.creados.length, 1) // nunca hubo un segundo intervalo
  e.ambito.stop()
})

test('4H.1 rechazo: el sondeo ve RECHAZADA y se detiene sin desbloquear la sesión', async () => {
  const e = await escenarioResolucion('RECHAZADA')
  e.resolver()
  await e.t.disparar()
  await nextTick()
  assert.equal(e.avisos.length, 0) // un rechazo no reconsulta la sesión
  assert.equal(e.reintentos.length, 0)
  assert.equal(e.a.hayPendiente.value, false)
  assert.equal(e.bloqueado.value, true)
  assert.equal(e.t.activos.size, 0)
  const antes = e.peticiones.length
  await e.t.disparar() // no queda ningún tic: no hay más consultas
  assert.equal(e.peticiones.length, antes)
  e.ambito.stop()
})

test('4H.1 cada tic hace una sola consulta discreta; un fallo no muestra error ni detiene el sondeo', async () => {
  const e = await escenarioResolucion('RECHAZADA')
  const antes = e.peticiones.length
  await e.t.disparar()
  assert.deepEqual(e.peticiones.slice(antes), ['/apelaciones'])
  assert.equal(e.a.cargandoLista.value, false)
  e.fallar(true)
  await e.t.disparar()
  assert.equal(e.a.errorLista.value, '') // sin banner por un fallo del sondeo
  assert.equal(e.t.activos.size, 1)
  e.fallar(false)
  e.resolver()
  await e.t.disparar()
  await nextTick()
  assert.equal(e.t.activos.size, 0)
  e.ambito.stop()
})

test('4H.1 desmontar con la apelación aún PENDIENTE limpia el intervalo', async () => {
  const e = await escenarioResolucion('APROBADA')
  const fn = [...e.t.activos.values()][0]
  e.ambito.stop()
  assert.equal(e.t.activos.size, 0)
  const antes = e.peticiones.length
  await fn()
  assert.equal(e.peticiones.length, antes)
})

test('4H.1 refrescarEstado no se solapa con una carga manual en curso', async () => {
  let liberar
  const peticiones = []
  const solicitarAPI = crearSolicitarAPI({
    apiUrl: 'http://api.test/api',
    fetchImpl: (url) => {
      peticiones.push(url)
      return new Promise((r) => (liberar = () => r(json(200, [ap('ap-1', 'PENDIENTE')]))))
    },
  })
  const a = useApelaciones({ solicitarAPI, bloqueado: ref(true), sesionLista: ref(true) })
  const manual = a.cargarApelaciones()
  await a.refrescarEstado()
  assert.equal(peticiones.length, 1)
  liberar()
  await manual
})

// ======================================== 4H.2: reintento seguro de la sesión
// Integración con el useSocialTox real (verificarFinRestriccion de App.vue):
// un único servidor simulado atiende /api/sesion y /api/apelaciones.
const vuelta = () => new Promise((r) => setTimeout(r, 0))
const enVueloGlobal = { n: 0 }
// Espera a que el servidor simulado no tenga peticiones en curso y deja varias
// vueltas del bucle de eventos para que terminen lecturas de cuerpo y watchers.
const vueltas = async (n = 10) => {
  for (let i = 0; i < n; i++) await vuelta()
}
let ocupado = () => false // lo fija cada escenario: consulta de sesión o carga de lista en curso
const asentar = async () => {
  for (let ronda = 0; ronda < 3; ronda++) {
    for (let i = 0; i < 500 && (enVueloGlobal.n > 0 || ocupado()); i++) await vuelta()
    for (let i = 0; i < 10; i++) await vuelta()
  }
}

async function escenarioAprobacion() {
  const t = temporizadorFalso()
  const srv = {
    restringida: true, apelacion: 'PENDIENTE', fallosSesion: 0, colgarSesion: null,
    sesion: 0, lista: 0, sesionEnVuelo: 0, maxSesionEnVuelo: 0,
  }
  const responder = async (url) => {
    enVueloGlobal.n++
    try {
      return await responderInterno(url)
    } finally {
      enVueloGlobal.n--
    }
  }
  const responderInterno = async (url) => {
    const u = String(url)
    if (u.endsWith('/apelaciones')) {
      srv.lista++
      return json(200, [ap('ap-1', srv.apelacion)])
    }
    if (!u.endsWith('/sesion')) throw new Error(`ruta no simulada: ${u}`)
    srv.sesion++
    srv.sesionEnVuelo++
    srv.maxSesionEnVuelo = Math.max(srv.maxSesionEnVuelo, srv.sesionEnVuelo)
    try {
      await new Promise((r) => setImmediate(r)) // deja hueco para detectar solapes
      if (srv.colgarSesion) await srv.colgarSesion
      if (srv.fallosSesion > 0) {
        srv.fallosSesion--
        throw new TypeError('Failed to fetch')
      }
      return srv.restringida
        ? json(200, { estado: 'RESTRINGIDO', infracciones: 2, advertencias_vulgaridad: 0,
            tiempo_restante_segundos: 600, fecha_fin: new Date(Date.now() + 600000).toISOString() })
        : json(200, { estado: 'ACTIVO', infracciones: 2, advertencias_vulgaridad: 0, tiempo_restante_segundos: 0 })
    } finally {
      srv.sesionEnVuelo--
    }
  }
  const fetchOriginal = globalThis.fetch
  globalThis.fetch = responder
  const { useSocialTox } = await vite.ssrLoadModule('/src/composables/useSocialTox.js')
  const solicitarAPI = crearSolicitarAPI({ apiUrl: 'http://api.test/api', fetchImpl: responder })
  const ambito = effectScope()
  const { st, a } = ambito.run(() => {
    const st = useSocialTox()
    const a = useApelaciones({
      solicitarAPI, bloqueado: st.bloqueado, sesionLista: st.sesionLista,
      alDetectarAprobada: () => void st.verificarFinRestriccion(), // @verificar-sesion
    })
    useSondeoApelaciones({
      montado: ref(true), bloqueado: st.bloqueado, hayPendiente: a.hayPendiente,
      aprobacionSinConfirmar: a.aprobacionSinConfirmar, refrescarEstado: a.refrescarEstado,
      cargarApelaciones: a.cargarApelaciones, verificarSesion: st.verificarFinRestriccion,
      temporizador: t,
    })
    return { st, a }
  })
  ocupado = () => st.comprobandoVencimiento.value || a.cargandoLista.value
  const cerrar = () => {
    ambito.stop()
    globalThis.fetch = fetchOriginal
    ocupado = () => false
  }
  try {
    await st.verificarFinRestriccion() // sesión inicial: bloqueada
    await asentar() // el cambio de bloqueo carga la lista (PENDIENTE)
    assert.equal(st.bloqueado.value, true, 'sesión inicial bloqueada')
    assert.equal(a.hayPendiente.value, true, 'apelación inicial PENDIENTE')
    assert.equal(t.activos.size, 1, 'sondeo en marcha')
  } catch (err) {
    cerrar()
    throw err
  }
  const tic = async () => {
    await t.disparar()
    await asentar()
  }
  // El moderador aprueba: el backend levanta la restricción.
  const aprobar = ({ fallos = 0 } = {}) => {
    srv.apelacion = 'APROBADA'
    srv.restringida = false
    srv.fallosSesion = fallos
  }
  return {
    t, srv, st, a, ambito, tic, aprobar, cerrar,
  }
}

test('4H.2 aprobación + consulta de sesión correcta: se desbloquea y todo se detiene', async () => {
  const e = await escenarioAprobacion()
  try {
    e.aprobar()
    await e.tic() // la lista muestra APROBADA → consulta inmediata de sesión
    assert.equal(e.st.bloqueado.value, false)
    assert.equal(e.a.aprobacionSinConfirmar.value, false)
    assert.equal(e.t.activos.size, 0)
    const { sesion, lista } = e.srv
    await e.tic()
    assert.deepEqual([e.srv.sesion, e.srv.lista], [sesion, lista]) // nada más tras desbloquear
    assert.equal(e.t.creados.length, 1)
  } finally {
    e.cerrar()
  }
})

test('4H.2 aprobación + primer intento fallido: se reintenta en el siguiente ciclo y se desbloquea', async () => {
  const e = await escenarioAprobacion()
  try {
    e.aprobar({ fallos: 1 })
    await e.tic()
    assert.equal(e.st.bloqueado.value, true) // la consulta inmediata falló
    assert.match(e.st.errorAnalisis.value, /No se pudo comprobar el fin de la restricción/)
    assert.equal(e.a.aprobacionSinConfirmar.value, true)
    assert.equal(e.t.activos.size, 1) // el sondeo sigue para reintentar
    const lista = e.srv.lista
    await e.tic() // reintento: solo /api/sesion
    assert.equal(e.srv.lista, lista)
    assert.equal(e.st.bloqueado.value, false)
    assert.equal(e.st.errorAnalisis.value, '')
    assert.equal(e.t.activos.size, 0)
  } finally {
    e.cerrar()
  }
})

test('4H.2 varios fallos seguidos: un solo intervalo y una consulta de sesión por ciclo', async () => {
  const e = await escenarioAprobacion()
  try {
    e.aprobar({ fallos: 4 })
    await e.tic() // consulta inmediata: fallo 1
    const sesion = e.srv.sesion
    const lista = e.srv.lista
    for (let i = 0; i < 3; i++) {
      await e.tic() // fallos 2, 3 y 4
      assert.equal(e.st.bloqueado.value, true)
      assert.equal(e.t.activos.size, 1)
    }
    assert.equal(e.srv.sesion, sesion + 3)
    assert.equal(e.srv.lista, lista) // no se vuelve a pedir la lista
    await e.tic() // quinto intento: correcto
    assert.equal(e.st.bloqueado.value, false)
    assert.equal(e.t.activos.size, 0)
    assert.equal(e.t.creados.length, 1)
  } finally {
    e.cerrar()
  }
})

test('4H.2 desmontar durante un reintento: no hay más consultas ni actualizaciones del componente', async () => {
  const e = await escenarioAprobacion()
  try {
    e.aprobar({ fallos: 1 })
    await e.tic() // falla la consulta inmediata
    let liberar
    e.srv.colgarSesion = new Promise((r) => (liberar = r))
    const fn = [...e.t.activos.values()][0]
    const enCurso = fn() // reintento en vuelo
    await vueltas() // la consulta sigue colgada a propósito
    e.ambito.stop() // desmontaje
    assert.equal(e.t.activos.size, 0)
    const { sesion, lista } = e.srv
    e.srv.colgarSesion = null
    liberar()
    await enCurso
    await asentar()
    await fn() // un tic ya en cola no hace nada
    await asentar()
    assert.deepEqual([e.srv.sesion, e.srv.lista], [sesion, lista])
    assert.equal(e.a.aprobacionSinConfirmar.value, true) // el componente ya no reacciona
    assert.equal(e.t.activos.size, 0)
  } finally {
    e.cerrar()
  }
})

test('4H.2 rechazo: sin reintentos de sesión y el sondeo se detiene', async () => {
  const e = await escenarioAprobacion()
  try {
    e.srv.apelacion = 'RECHAZADA' // la restricción sigue vigente
    const sesion = e.srv.sesion
    await e.tic()
    assert.equal(e.a.hayPendiente.value, false)
    assert.equal(e.a.aprobacionSinConfirmar.value, false)
    assert.equal(e.t.activos.size, 0)
    await e.tic()
    assert.equal(e.srv.sesion, sesion) // ninguna consulta de sesión
    assert.equal(e.st.bloqueado.value, true)
  } finally {
    e.cerrar()
  }
})

test('4H.2 sin consultas simultáneas de sesión (aviso inmediato, tic y reintento a la vez)', async () => {
  const e = await escenarioAprobacion()
  try {
    e.aprobar({ fallos: 1 })
    let liberar
    e.srv.colgarSesion = new Promise((r) => (liberar = r))
    const fn = [...e.t.activos.values()][0]
    await fn() // la lista muestra APROBADA → consulta inmediata (colgada)
    await vueltas()
    await Promise.all([fn(), fn(), e.st.verificarFinRestriccion()])
    await vueltas()
    assert.equal(e.srv.sesionEnVuelo, 1)
    e.srv.colgarSesion = null
    liberar()
    await asentar()
    await e.tic() // reintento tras el fallo
    assert.equal(e.st.bloqueado.value, false)
    assert.equal(e.srv.maxSesionEnVuelo, 1)
  } finally {
    e.cerrar()
  }
})
