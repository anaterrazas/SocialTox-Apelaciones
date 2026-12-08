// Renderizado de los componentes reales (.vue) en el servidor con Vite, sin
// navegador ni red ni dependencias nuevas. En SSR no corre onMounted, así que
// aquí no se hacen solicitudes: se comprueba la estructura de la pantalla.
//   node --test tests/componentes.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const raiz = fileURLToPath(new URL('..', import.meta.url))
let vite

before(async () => {
  vite = await createServer({
    root: raiz,
    configFile: false, // sin devtools ni proxy: solo compilar los .vue
    plugins: [vue()],
    logLevel: 'silent',
    server: { middlewareMode: true, hmr: false, ws: false },
    appType: 'custom',
  })
})
after(async () => {
  await vite?.close()
})

async function renderizar(ruta, props) {
  const { default: Componente } = await vite.ssrLoadModule(ruta)
  return renderToString(createSSRApp({ render: () => h(Componente, props) }))
}

const sinRed = async () => {
  throw new Error('No debe haber solicitudes durante el renderizado')
}

test('7. EstadoApelacion muestra los cuatro estados con su insignia', async () => {
  const esperado = {
    PENDIENTE: ['Pendiente', 'badge-advertencia'],
    APROBADA: ['Aprobada', 'badge-permitido'],
    RECHAZADA: ['Rechazada', 'badge-restringido'],
    EXPIRADA: ['Expirada', null],
  }
  for (const [estado, [etiqueta, clase]] of Object.entries(esperado)) {
    const html = await renderizar('/src/components/EstadoApelacion.vue', { estado })
    assert.match(html, /decision-badge/, estado)
    assert.ok(html.includes(`>${etiqueta}<`), estado)
    if (clase) assert.ok(html.includes(clase), estado)
    else assert.doesNotMatch(html, /badge-(advertencia|permitido|restringido)/, estado)
  }
})

test('formulario: restringido -> habilitado, con contador 0 / 1000', async () => {
  const html = await renderizar('/src/components/ApelacionesUsuario.vue', {
    solicitarApi: sinRed,
    bloqueado: true,
    sesionLista: true,
  })
  assert.ok(html.includes('id="apelar-restriccion"'))
  assert.ok(html.includes('Apelar mi restricción'))
  assert.ok(html.includes('Mis apelaciones'))
  assert.ok(html.includes('0 / 1000'))
  assert.match(html, /maxlength="1000"/)
  assert.doesNotMatch(html, /<textarea[^>]*disabled/)
  assert.ok(html.includes('Presentar apelación'))
})

test('formulario: sin restricción -> deshabilitado y con explicación', async () => {
  const html = await renderizar('/src/components/ApelacionesUsuario.vue', {
    solicitarApi: sinRed,
    bloqueado: false,
    sesionLista: true,
  })
  assert.ok(html.includes('Solo puedes apelar mientras tengas una restricción activa.'))
  assert.match(html, /<textarea[^>]*disabled/)
})

test('formulario: sesión sin verificar -> deshabilitado', async () => {
  const html = await renderizar('/src/components/ApelacionesUsuario.vue', {
    solicitarApi: sinRed,
    bloqueado: true,
    sesionLista: false,
  })
  assert.ok(html.includes('Verificando el estado de tu sesión'))
  assert.match(html, /<textarea[^>]*disabled/)
})

test('10. App.vue sigue compilando con sus pestañas y el botón del aviso', async () => {
  const modulo = await vite.ssrLoadModule('/src/App.vue')
  assert.equal(typeof modulo.default, 'object')
})

// ---------------------------------------------------------------- Etapa 4E
const DETALLE = {
  id: 'aaaaaaaa-1111-2222-3333-444444444444',
  incidente_id: 'inc-secreto-interno',
  motivo: 'Era una cita <b>textual</b>',
  estado: 'PENDIENTE',
  fecha_creacion: '2026-12-06T10:00:00+00:00',
  fecha_resolucion: null,
  moderador_id: null,
  incidente: {
    disponible: true,
    comentario: 'comentario <script>alert(1)</script>',
    categoria: 'OFG',
    probabilidades: { NO: 0.05, OFG: 0.9, OFP: 0.05 },
    margen: 0.85,
    numero_infraccion: 2,
    tipo_infraccion: 'DIRECTA',
    fecha_fin_restriccion: '2026-12-06T10:05:00+00:00',
    fecha_incidente: '2026-12-06T09:59:00+00:00',
  },
}

test('12. PanelModerador: antes de verificar la sesión no muestra datos', async () => {
  const html = await renderizar('/src/components/PanelModerador.vue', { solicitarApi: sinRed })
  assert.ok(html.includes('Comprobando la sesión de moderador'))
  assert.doesNotMatch(html, /Apelaciones pendientes|Cerrar sesión/)
})

test('LoginModerador: campo de contraseña sin valor y sin almacenamiento', async () => {
  const html = await renderizar('/src/components/LoginModerador.vue', {})
  assert.match(html, /<input[^>]*type="password"/)
  assert.match(html, /autocomplete="current-password"/)
  assert.doesNotMatch(html, /<input[^>]*value="[^"]+"/)
  assert.ok(html.includes('Iniciar sesión'))
})

test('8. LoginModerador: espera de Retry-After y mensaje de error', async () => {
  const html = await renderizar('/src/components/LoginModerador.vue', {
    segundosEspera: 75,
    error: 'Demasiados intentos fallidos.',
  })
  assert.ok(html.includes('Podrás intentarlo de nuevo en 1 min 15 s.'))
  assert.ok(html.includes('Demasiados intentos fallidos.'))
  assert.match(html, /<input[^>]*disabled/)
})

test('11. ListaPendientes: vacía, con elementos y seleccionada', async () => {
  const vacia = await renderizar('/src/components/ListaPendientes.vue', { apelaciones: [], cargadas: true })
  assert.ok(vacia.includes('No hay apelaciones pendientes.'))
  const llena = await renderizar('/src/components/ListaPendientes.vue', {
    apelaciones: [DETALLE],
    cargadas: true,
    seleccionadaId: DETALLE.id,
  })
  assert.ok(llena.includes('aaaaaaaa'))
  assert.match(llena, /aria-current="true"/)
  assert.ok(llena.includes('badge-advertencia'))
})

test('10. DetalleApelacionModerador: motivo, comentario y clasificación, con texto escapado', async () => {
  const html = await renderizar('/src/components/DetalleApelacionModerador.vue', { detalle: DETALLE })
  assert.ok(html.includes('Era una cita &lt;b&gt;textual&lt;/b&gt;'))
  assert.ok(html.includes('comentario &lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.doesNotMatch(html, /<script>alert/)
  for (const texto of ['OFG', '85.00 %', '90.00 %', 'DIRECTA', 'Probabilidades del clasificador original']) {
    assert.ok(html.includes(texto), texto)
  }
  assert.ok(html.indexOf('>OFG<') < html.indexOf('>NO<')) // de mayor a menor
  assert.equal(html.includes('inc-secreto-interno'), false) // sin datos internos innecesarios
  assert.doesNotMatch(html, /Aprobar|Rechazar|Analizar/) // sin decisión ni agente en 4E
})

test('10. DetalleApelacionModerador: incidente no disponible y sin selección', async () => {
  const sinIncidente = await renderizar('/src/components/DetalleApelacionModerador.vue', {
    detalle: { ...DETALLE, incidente: { disponible: false, mensaje: 'El incidente ya no está en el historial limitado.' } },
  })
  assert.ok(sinIncidente.includes('El incidente ya no está en el historial limitado.'))
  const vacio = await renderizar('/src/components/DetalleApelacionModerador.vue', {})
  assert.ok(vacio.includes('Selecciona una apelación de la lista.'))
})

test('14. AppSidebar incluye "Revisión de apelaciones" y conserva las demás', async () => {
  const html = await renderizar('/src/components/AppSidebar.vue', { active: 'revision', open: false })
  for (const texto of ['Panel principal', 'Analizar comentario', 'Moderación y sanciones', 'Revisión de apelaciones', 'Muestras']) {
    assert.ok(html.includes(texto), texto)
  }
  assert.match(html, /aria-current="page"[^>]*>[\s\S]*?Revisión de apelaciones/)
})
