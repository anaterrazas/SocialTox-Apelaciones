// Estado reactivo de las apelaciones del usuario. No usa hooks de ciclo de
// vida (el componente decide cuándo cargar), así se puede probar con Node.
import { computed, ref, unref } from 'vue'
import {
  MAX_MOTIVO,
  crearServicioApelaciones,
  mensajeErrorApelacion,
  validarMotivo,
} from '../utils/apelaciones.js'

// alDetectarAprobada: se invoca cuando, con la sesión bloqueada, la lista o el
// detalle muestran una apelación APROBADA que no se había notificado (el
// backend ya levantó la restricción; quien la recibe vuelve a consultar
// /api/sesion). Una vez por apelación.
export function useApelaciones({ solicitarAPI, bloqueado, sesionLista, alDetectarAprobada = () => {} }) {
  const servicio = crearServicioApelaciones(solicitarAPI)

  // --- Formulario ---
  const motivo = ref('')
  const enviando = ref(false)
  const errorEnvio = ref('')
  const exitoEnvio = ref('')
  const longitudMotivo = computed(() => motivo.value.trim().length)
  const errorMotivo = computed(() => (motivo.value ? validarMotivo(motivo.value) : ''))

  // --- Lista y detalle ---
  const apelaciones = ref([])
  const cargandoLista = ref(false)
  const errorLista = ref('')
  const listaCargada = ref(false)
  const detalle = ref(null)
  const cargandoDetalle = ref(false)
  const errorDetalle = ref('')

  // Más reciente primero (el backend las devuelve de la más antigua a la más reciente).
  const apelacionesOrdenadas = computed(() => [...apelaciones.value].reverse())

  // Una apelación PENDIENTE solo existe mientras su restricción sigue vigente
  // (regla del backend), así que, si la hay, la restricción actual ya está
  // apelada. En cualquier otro caso decide el backend al enviar.
  const hayPendiente = computed(() => apelaciones.value.some((a) => a.estado === 'PENDIENTE'))

  const motivoNoDisponible = computed(() => {
    if (!unref(sesionLista)) return 'Verificando el estado de tu sesión…'
    if (!unref(bloqueado)) return 'Solo puedes apelar mientras tengas una restricción activa.'
    if (hayPendiente.value) return 'Ya tienes una apelación pendiente para esta restricción.'
    return ''
  })
  const puedeApelar = computed(() => !motivoNoDisponible.value)
  const puedeEnviar = computed(
    () => puedeApelar.value && !enviando.value && !validarMotivo(motivo.value),
  )

  const aprobadasNotificadas = new Set()
  // Verdadero desde que se detecta una APROBADA con la sesión bloqueada hasta
  // que quien gestiona la sesión confirma el desbloqueo (y lo pone a falso).
  // Mientras tanto el sondeo reintenta la consulta de /api/sesion.
  const aprobacionSinConfirmar = ref(false)
  function revisarAprobadas(lista) {
    if (!unref(bloqueado)) return
    const nuevas = lista.filter((a) => a?.estado === 'APROBADA' && !aprobadasNotificadas.has(a.id))
    if (!nuevas.length) return
    for (const a of nuevas) aprobadasNotificadas.add(a.id)
    aprobacionSinConfirmar.value = true
    alDetectarAprobada()
  }

  async function cargarApelaciones() {
    if (cargandoLista.value) return
    cargandoLista.value = true
    errorLista.value = ''
    try {
      apelaciones.value = await servicio.listar()
      listaCargada.value = true
      revisarAprobadas(apelaciones.value)
    } catch (err) {
      errorLista.value = mensajeErrorApelacion(err)
    } finally {
      cargandoLista.value = false
    }
  }

  // Actualización discreta para el sondeo: misma consulta que la lista, pero
  // sin indicador de carga ni banner de error (el siguiente tic reintenta; el
  // error se propaga a quien sondea). Si ya hay una carga en curso, no hace nada.
  // Así se conoce la resolución (APROBADA o RECHAZADA), que /api/sesion no expone.
  let refrescando = false
  async function refrescarEstado() {
    if (cargandoLista.value || refrescando) return
    refrescando = true
    try {
      const lista = await servicio.listar()
      apelaciones.value = lista
      listaCargada.value = true
      revisarAprobadas(lista)
    } finally {
      refrescando = false
    }
  }

  async function presentarApelacion() {
    if (enviando.value) return false
    errorEnvio.value = ''
    exitoEnvio.value = ''
    const invalido = validarMotivo(motivo.value)
    if (invalido) {
      errorEnvio.value = invalido
      return false
    }
    if (!puedeApelar.value) {
      errorEnvio.value = motivoNoDisponible.value
      return false
    }
    enviando.value = true
    try {
      const creada = await servicio.crear(motivo.value)
      motivo.value = ''
      exitoEnvio.value =
        'Tu apelación se presentó correctamente y está PENDIENTE de revisión por un moderador.'
      // Se añade de inmediato y luego se confirma con el servidor.
      apelaciones.value = [...apelaciones.value.filter((a) => a.id !== creada.id), creada]
      void cargarApelaciones()
      return true
    } catch (err) {
      errorEnvio.value = mensajeErrorApelacion(err)
      // Un 409 puede significar que ya existe una apelación: se actualiza la lista.
      if (err?.status === 409) void cargarApelaciones()
      return false
    } finally {
      enviando.value = false
    }
  }

  async function verDetalle(id) {
    if (cargandoDetalle.value) return
    cargandoDetalle.value = true
    errorDetalle.value = ''
    try {
      detalle.value = await servicio.detalle(id)
      // Refleja en la lista el estado más reciente (p. ej. EXPIRADA).
      apelaciones.value = apelaciones.value.map((a) => (a.id === id ? detalle.value : a))
      revisarAprobadas([detalle.value])
    } catch (err) {
      detalle.value = null
      errorDetalle.value = mensajeErrorApelacion(err)
    } finally {
      cargandoDetalle.value = false
    }
  }

  function cerrarDetalle() {
    detalle.value = null
    errorDetalle.value = ''
  }

  return {
    MAX_MOTIVO,
    motivo,
    enviando,
    errorEnvio,
    exitoEnvio,
    longitudMotivo,
    errorMotivo,
    apelaciones,
    apelacionesOrdenadas,
    cargandoLista,
    errorLista,
    listaCargada,
    detalle,
    cargandoDetalle,
    errorDetalle,
    hayPendiente,
    aprobacionSinConfirmar,
    motivoNoDisponible,
    puedeApelar,
    puedeEnviar,
    cargarApelaciones,
    refrescarEstado,
    presentarApelacion,
    verDetalle,
    cerrarDetalle,
  }
}
