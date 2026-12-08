// «Muestras» restaurado y «Análisis por lotes» retirado. Sin red: fetch es un
// doble; los .vue y useSocialTox (usa import.meta.env) se cargan con Vite.
//   node --test tests/muestras.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, effectScope, h } from 'vue'
import { renderToString } from 'vue/server-renderer'

import { MUESTRAS_DATASET } from '../src/utils/datasetOffendES.js'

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

async function renderizar(ruta, props = {}) {
  const { default: C } = await vite.ssrLoadModule(ruta)
  return renderToString(createSSRApp({ render: () => h(C, props) }))
}

test('«Muestras» aparece en la navegación, al final, y «Análisis por lotes» ya no', async () => {
  const html = await renderizar('/src/components/AppSidebar.vue', { active: 'panel', open: false })
  const etiquetas = [...html.matchAll(/<\/svg>([^<]+)<\/button>/g)].map((m) => m[1].trim())
  assert.deepEqual(etiquetas, [
    'Panel principal', 'Analizar comentario', 'Historial', 'Moderación y sanciones',
    'Revisión de apelaciones', 'Evaluación de modelos', 'Muestras',
  ])
  assert.doesNotMatch(html, /lotes/i)
  // La barra lateral (fija, alto completo) permite desplazarse: ningún elemento
  // queda fuera de la pantalla en ventanas bajas.
  const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
  assert.match(css, /\.sidebar \{[^}]*overflow-y: auto;/)
})

test('la pestaña «Muestras» muestra los comentarios de ejemplo y no queda vista de lotes', async () => {
  const html = await renderizar('/src/App.vue')
  assert.ok(html.includes('Explorador de Datos'))
  assert.ok(MUESTRAS_DATASET.length > 0)
  for (const m of MUESTRAS_DATASET) assert.ok(html.includes(`&quot;${m.texto}&quot;`) || html.includes(`"${m.texto}"`), m.texto)
  assert.equal((html.match(/Probar en Analizador/g) || []).length, MUESTRAS_DATASET.length)
  for (const retirado of ['Analizar un archivo', 'Análisis por lotes', 'ejemplo_lote', 'batch-view', 'por lotes']) {
    assert.equal(html.includes(retirado), false, retirado)
  }
})

test('al elegir una muestra se usa en el flujo habitual de análisis individual', async () => {
  const llamadas = []
  const fetchOriginal = globalThis.fetch
  globalThis.fetch = async (url, opciones = {}) => {
    llamadas.push({ url: String(url), metodo: opciones.method || 'GET', cuerpo: opciones.body })
    if (String(url).endsWith('/sesion')) {
      return new Response(JSON.stringify({ estado: 'ACTIVO', infracciones: 0, advertencias_vulgaridad: 0 }), { status: 200 })
    }
    if (String(url).endsWith('/analizar')) {
      const { comentario } = JSON.parse(opciones.body)
      return new Response(JSON.stringify({
        comentario,
        categoria_predicha: 'NO',
        probabilidades: { NO: 0.9, OFP: 0.05, OFG: 0.05 },
        margen: 0.85,
        moderacion: { estado: 'ACTIVO', infracciones: 0, advertencias_vulgaridad: 0 },
      }), { status: 200 })
    }
    return new Response(JSON.stringify({}), { status: 200 })
  }
  const ambito = effectScope()
  try {
    const { useSocialTox } = await vite.ssrLoadModule('/src/composables/useSocialTox.js')
    const st = ambito.run(() => useSocialTox())
    st.pestanaActiva.value = 'datos'
    const muestra = st.muestrasDatosFiltradas.value[0]
    assert.equal(muestra.texto, MUESTRAS_DATASET[0].texto)

    st.probarMuestraEnAnalizador(muestra.texto) // no devuelve la promesa del análisis
    for (let i = 0; i < 50 && !st.historialAnalisis.value.length; i++) {
      await new Promise((r) => setTimeout(r, 0))
    }
    assert.equal(st.pestanaActiva.value, 'analizar')
    assert.equal(st.comentario.value, muestra.texto)
    const analisis = llamadas.filter((l) => l.metodo === 'POST' && l.url.endsWith('/analizar'))
    assert.equal(analisis.length, 1)
    assert.deepEqual(JSON.parse(analisis[0].cuerpo), { comentario: muestra.texto })
    assert.equal(st.historialAnalisis.value[0].comentario, muestra.texto)

    // Los filtros de «Muestras» siguen funcionando.
    st.filtroDatos.value = 'NO'
    assert.ok(st.muestrasDatosFiltradas.value.every((m) => m.categoria === 'NO'))
  } finally {
    ambito.stop()
    globalThis.fetch = fetchOriginal
  }
})
