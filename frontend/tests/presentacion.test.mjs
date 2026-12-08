// Ajustes de presentación y privacidad: aviso explícito en el formulario de
// resolución y UUID oculto al usuario (disponible para el moderador).
// Sin red: SSR con Vite y lectura de las plantillas.
//   node --test tests/presentacion.test.mjs
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import vue from '@vitejs/plugin-vue'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'

const AVISO =
  'Esta justificación será visible para el usuario. Escribe una explicación clara de la decisión. ' +
  'No incluyas contraseñas, datos personales innecesarios, información confidencial ni notas internas de moderación.'
const UUID = '9f1c2b3a-4d5e-4f60-8a7b-c9d0e1f2a3b4'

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
const texto = (html) => html.replace(/<!--.*?-->/gs, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ')
const leer = (f) => readFileSync(fileURLToPath(new URL(`../src/components/${f}`, import.meta.url)), 'utf8')
const plantilla = (f) => {
  const s = leer(f)
  return s.slice(s.indexOf('<template>'), s.lastIndexOf('</template>'))
}

// ================================================================== aviso
test('el aviso de privacidad aparece junto al campo, antes de escribir', async () => {
  const html = await renderizar('FormularioResolucion', { modelValue: '' })
  assert.ok(texto(html).includes(AVISO))
  // Delante del campo y asociado a él para lectores de pantalla.
  assert.ok(html.indexOf('aviso-privacidad-justificacion') < html.indexOf('<textarea'))
  assert.match(html, /<textarea[^>]*aria-describedby="aviso-privacidad-justificacion[^"]*"/)
  // Sigue visible mientras se escribe.
  const escribiendo = await renderizar('FormularioResolucion', { modelValue: 'Revisado.' })
  assert.ok(texto(escribiendo).includes(AVISO))
})

test('la justificación sigue siendo obligatoria y de 1 a 1000 caracteres', async () => {
  const deshabilitados = (html) => (html.match(/<button[^>]*disabled[^>]*>\s*(Aprobar|Rechazar) apelación/g) || []).length
  const vacia = await renderizar('FormularioResolucion', { modelValue: '' })
  assert.ok(vacia.includes('0 / 1000'))
  assert.equal(deshabilitados(vacia), 2)
  const espacios = await renderizar('FormularioResolucion', { modelValue: '    ' })
  assert.equal(deshabilitados(espacios), 2)
  const larga = await renderizar('FormularioResolucion', { modelValue: 'x'.repeat(1001) })
  assert.equal(deshabilitados(larga), 2)
  assert.ok(larga.includes('1001 / 1000'))
  const valida = await renderizar('FormularioResolucion', { modelValue: 'x'.repeat(1000) })
  assert.equal(deshabilitados(valida), 0)
})

// ================================================================== UUID
test('la vista del usuario no muestra el identificador de la apelación', () => {
  const t = plantilla('ApelacionesUsuario.vue')
  assert.doesNotMatch(t, /Identificador/)
  assert.doesNotMatch(t, /\{\{[^}]*\.id\b[^}]*\}\}/) // ningún id interpolado en pantalla
  assert.doesNotMatch(t, /:title="a\.id"/) // ni en la información emergente
  assert.doesNotMatch(t, /\.id\.slice/)
  // El id solo se usa internamente: clave de la fila y consulta del detalle.
  assert.deepEqual([...t.matchAll(/\ba\.id\b/g)].length, 2)
  assert.match(t, /:key="a\.id"/)
  assert.match(t, /verDetalle\(a\.id\)/)
  assert.match(t, /Apelación \{\{ apelacionesOrdenadas\.length - i \}\}/)
})

test('la sección de resolución del usuario tampoco muestra el identificador', async () => {
  const html = await renderizar('ResolucionApelacionUsuario', { estado: 'RECHAZADA', justificacion: 'Insulto directo.' })
  assert.equal(html.includes(UUID), false)
  assert.doesNotMatch(html, /Identificador/)
})

test('el moderador conserva el identificador en la lista y en el detalle', async () => {
  const apelacion = {
    id: UUID, incidente_id: 'inc-1', motivo: 'Era una cita', estado: 'APROBADA',
    fecha_creacion: '2026-12-07T09:00:00+00:00', fecha_resolucion: '2026-12-07T10:00:00+00:00',
    moderador_id: 'mod-1', justificacion: 'Era una cita.',
  }
  const lista = await renderizar('ListaPendientes', { pestana: 'resueltas', apelaciones: [apelacion], cargadas: true })
  assert.ok(lista.includes(`title="${UUID}"`))
  assert.ok(lista.includes(UUID.slice(0, 8)))
  const detalle = await renderizar('DetalleApelacionModerador', {
    detalle: { ...apelacion, incidente: { disponible: false, mensaje: 'n/d' } },
  })
  assert.ok(detalle.includes(`title="${UUID}"`))
  assert.ok(detalle.includes(UUID.slice(0, 8)))
})
