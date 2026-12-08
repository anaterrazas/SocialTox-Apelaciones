// Relación entre el «Historial de análisis» (temporal, solo en esta página) y
// las apelaciones de la sesión. Sin hooks de ciclo de vida: App.vue decide
// cuándo actualizar, así se puede probar con Node.
//
// * La relación es incidente_id: /api/analizar lo devuelve solo cuando el
//   análisis generó una sanción (restricción) nueva, y GET /api/apelaciones
//   (aislado por la cookie de sesión) lo incluye en cada apelación propia.
// * No crea análisis ni modifica el historial: solo consulta y devuelve, para
//   cada registro, la apelación asociada (o null).
// * Solo consulta si algún registro tiene incidente_id (sin sanciones, nada
//   que relacionar) y nunca en paralelo.
// * Un fallo no rompe el historial: se conserva la última relación conocida.
import { ref, unref } from 'vue'
import { crearServicioApelaciones, indexarApelacionesPorIncidente } from '../utils/apelaciones.js'

export function useAsociacionApelaciones({ solicitarAPI, historial }) {
  const servicio = crearServicioApelaciones(solicitarAPI)
  const indice = ref(new Map())
  const cargando = ref(false)
  const error = ref('')

  const conSancion = () => (unref(historial) || []).some((h) => typeof h?.incidenteId === 'string' && h.incidenteId)

  async function actualizar() {
    if (cargando.value || !conSancion()) return
    cargando.value = true
    try {
      indice.value = indexarApelacionesPorIncidente(await servicio.listar())
      error.value = ''
    } catch {
      error.value = 'No se pudo consultar el estado de tus apelaciones.'
    } finally {
      cargando.value = false
    }
  }

  // Apelación asociada a un registro del historial: { id, estado, numero } o null.
  function apelacionDe(registro) {
    const id = registro?.incidenteId
    return typeof id === 'string' && id ? indice.value.get(id) || null : null
  }

  return { indice, cargando, error, actualizar, apelacionDe }
}
