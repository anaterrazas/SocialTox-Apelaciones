// Estado del panel del moderador. Sin hooks de ciclo de vida (el componente
// decide cuándo verificar la sesión), así se puede probar con Node.
//
// Seguridad:
//   * El token CSRF vive en una variable de este cierre: no es reactivo, no se
//     expone al template y nunca se guarda en almacenamiento persistente.
//   * La contraseña no pasa por aquí más que como argumento de iniciarSesion:
//     el formulario la limpia antes de llamar.
//   * Sin sesión válida no se pide ningún dato del área del moderador.
import { computed, ref } from 'vue'
import {
  crearServicioModerador,
  esRechazoCsrf,
  esSesionInvalida,
  mensajeErrorLogin,
  mensajeErrorPanel,
} from '../utils/moderador.js'
import { useResolucion } from './useResolucion.js'

export function useModerador({ solicitarAPI, reloj = () => Date.now() }) {
  const servicio = crearServicioModerador(solicitarAPI)
  let csrf = null // solo en memoria

  // --- Sesión ---
  const sesion = ref(null) // { moderador_id, expira } (sin el token CSRF)
  const verificando = ref(false)
  const sesionVerificada = ref(false)
  const errorSesion = ref('')
  const enviandoLogin = ref(false)
  const errorLogin = ref('')
  const cerrando = ref(false)
  const autenticado = computed(() => sesion.value !== null)

  // Espera tras un 429 (Retry-After); `ahora` lo actualiza el componente.
  const ahora = ref(reloj())
  const esperaHasta = ref(0)
  const segundosEspera = computed(() =>
    Math.max(0, Math.ceil((esperaHasta.value - ahora.value) / 1000)),
  )
  function tic() {
    ahora.value = reloj()
  }

  // --- Panel ---
  const pendientes = ref([])
  const cargandoPendientes = ref(false)
  const errorPendientes = ref('')
  const pendientesCargadas = ref(false)
  // Pestaña 'resueltas' = «Historial»: todo lo que ya no está pendiente
  // (APROBADAS, RECHAZADAS y EXPIRADAS), desde ?estado=historial. Se
  // conservan los nombres internos (resueltas, cargarResueltas) por
  // compatibilidad.
  const PESTANAS = ['pendientes', 'resueltas']
  const pestana = ref('pendientes')
  const resueltas = ref([])
  const cargandoResueltas = ref(false)
  const errorResueltas = ref('')
  const resueltasCargadas = ref(false)
  const seleccionadaId = ref(null)
  const detalle = ref(null)
  const cargandoDetalle = ref(false)
  const errorDetalle = ref('')

  function aplicarSesion(datos) {
    csrf = typeof datos?.csrf_token === 'string' ? datos.csrf_token : null
    sesion.value = csrf ? { moderador_id: datos.moderador_id, expira: datos.expira } : null
  }

  function limpiarEstado() {
    csrf = null
    sesion.value = null
    pendientes.value = []
    pendientesCargadas.value = false
    pestana.value = 'pendientes'
    resueltas.value = []
    resueltasCargadas.value = false
    errorResueltas.value = ''
    seleccionadaId.value = null
    detalle.value = null
    errorPendientes.value = ''
    errorDetalle.value = ''
    resolucion.reiniciar(null)
  }

  async function verificarSesion() {
    verificando.value = true
    errorSesion.value = ''
    try {
      aplicarSesion(await servicio.consultarSesion())
      return autenticado.value
    } catch (err) {
      limpiarEstado()
      // 401 = no hay sesión: es lo normal, no un error que mostrar.
      if (!esSesionInvalida(err)) errorSesion.value = mensajeErrorPanel(err)
      return false
    } finally {
      verificando.value = false
      sesionVerificada.value = true
    }
  }

  async function iniciarSesion(password) {
    if (enviandoLogin.value) return false
    errorLogin.value = ''
    tic()
    if (segundosEspera.value > 0) {
      errorLogin.value = mensajeErrorLogin({ status: 429, reintentarDespuesSegundos: segundosEspera.value })
      return false
    }
    if (typeof password !== 'string' || !password) {
      errorLogin.value = 'Escribe la contraseña.'
      return false
    }
    enviandoLogin.value = true
    try {
      aplicarSesion(await servicio.iniciarSesion(password))
      errorSesion.value = ''
      if (autenticado.value) void cargarPendientes()
      return autenticado.value
    } catch (err) {
      limpiarEstado()
      if (err?.status === 429 && err.reintentarDespuesSegundos) {
        esperaHasta.value = reloj() + err.reintentarDespuesSegundos * 1000
        tic()
      }
      errorLogin.value = mensajeErrorLogin(err)
      return false
    } finally {
      enviandoLogin.value = false
    }
  }

  async function cerrarSesion() {
    if (cerrando.value) return
    cerrando.value = true
    try {
      if (csrf) await servicio.cerrarSesion(csrf)
    } catch (err) {
      // Si el servidor no pudo revocarla, se avisa; el estado local se limpia igual.
      if (!esSesionInvalida(err)) errorSesion.value = mensajeErrorPanel(err)
    } finally {
      limpiarEstado()
      cerrando.value = false
    }
  }

  // Ejecuta una operación protegida. 401 -> fuera; 403 -> renueva el token
  // CSRF con GET /sesion y reintenta UNA vez.
  async function protegida(operacion) {
    if (!csrf) throw Object.assign(new Error('Sin sesión.'), { status: 401 })
    try {
      return await operacion(csrf)
    } catch (err) {
      if (!esRechazoCsrf(err)) throw err
      if (await verificarSesion()) return operacion(csrf)
      throw Object.assign(new Error('Sin sesión.'), { status: 401 })
    }
  }

  function manejarErrorPanel(err, destino) {
    if (esSesionInvalida(err)) {
      limpiarEstado()
      errorSesion.value = mensajeErrorPanel(err)
    } else {
      destino.value = mensajeErrorPanel(err)
    }
  }

  async function cargarPendientes() {
    if (!autenticado.value || cargandoPendientes.value) return
    cargandoPendientes.value = true
    errorPendientes.value = ''
    try {
      pendientes.value = await protegida((t) => servicio.listarPendientes(t))
      pendientesCargadas.value = true
      // La seleccionada pudo resolverse o expirar: deja de estar en la lista.
      // Excepción (4G): si ya se muestra su estado final (resuelta o expirada
      // en este panel), se mantiene visible con el resultado y la auditoría.
      const mostrandoFinal =
        detalle.value?.id === seleccionadaId.value && detalle.value?.estado !== 'PENDIENTE'
      if (
        seleccionadaId.value &&
        !mostrandoFinal &&
        !pendientes.value.some((a) => a.id === seleccionadaId.value)
      ) {
        seleccionadaId.value = null
        detalle.value = null
      }
    } catch (err) {
      manejarErrorPanel(err, errorPendientes)
    } finally {
      cargandoPendientes.value = false
    }
  }

  async function cargarResueltas() {
    if (!autenticado.value || cargandoResueltas.value) return
    cargandoResueltas.value = true
    errorResueltas.value = ''
    try {
      resueltas.value = await protegida((t) => servicio.listarHistorial(t))
      resueltasCargadas.value = true
    } catch (err) {
      manejarErrorPanel(err, errorResueltas)
    } finally {
      cargandoResueltas.value = false
    }
  }

  // Cambia de pestaña y recarga su lista (la selección actual se conserva).
  async function cambiarPestana(destino) {
    if (!PESTANAS.includes(destino)) return
    pestana.value = destino
    if (destino === 'resueltas') await cargarResueltas()
    else await cargarPendientes()
  }

  // Tras resolver (o descubrir que ya no estaba pendiente): ambas listas al
  // día. El historial solo se pide si ya se había consultado; si no, se
  // cargará entero al abrir su pestaña.
  async function actualizarListas() {
    await cargarPendientes()
    if (resueltasCargadas.value) await cargarResueltas()
  }

  async function seleccionar(id) {
    if (!autenticado.value) return
    // Otra apelación: se descarta la recomendación, la justificación, etc.
    if (resolucion.apelacionId.value !== id) resolucion.reiniciar(id)
    seleccionadaId.value = id
    detalle.value = null
    errorDetalle.value = ''
    cargandoDetalle.value = true
    try {
      const datos = await protegida((t) => servicio.detalle(id, t))
      if (seleccionadaId.value === id) {
        detalle.value = datos
        // Pendiente: se busca una recomendación ya registrada (sin ejecutar
        // el agente). Resuelta o expirada: se muestra su auditoría.
        if (datos?.estado === 'PENDIENTE') void resolucion.cargarRecomendacionExistente()
        else void resolucion.cargarAuditoria()
      }
    } catch (err) {
      manejarErrorPanel(err, errorDetalle)
    } finally {
      cargandoDetalle.value = false
    }
  }

  // Actualiza SOLO restriccion_actual del detalle mostrado, sin reiniciar la
  // resolución ni el resto del detalle. Un fallo no muestra error: el dato
  // anterior se conserva y el moderador puede volver a abrir el detalle.
  async function refrescarRestriccionActual(id) {
    try {
      const datos = await protegida((t) => servicio.detalle(id, t))
      if (seleccionadaId.value === id && detalle.value?.id === id && datos) {
        detalle.value = { ...detalle.value, restriccion_actual: datos.restriccion_actual }
      }
    } catch (err) {
      if (esSesionInvalida(err)) manejarErrorPanel(err, errorDetalle)
    }
  }

  // --- Etapa 4G: recomendación y resolución de la seleccionada ---
  const resolucion = useResolucion({
    servicio,
    protegida,
    alSesionInvalida: (err) => {
      limpiarEstado()
      errorSesion.value = mensajeErrorPanel(err)
    },
    // Resuelta: se muestra el estado final y se actualiza la lista.
    alResuelta: async (apelacion) => {
      if (apelacion && detalle.value?.id === apelacion.id) {
        detalle.value = { ...detalle.value, ...apelacion }
        // Una aprobación levanta la sanción apelada: se vuelve a pedir el
        // estado actual de la restricción (puede seguir otra posterior).
        void refrescarRestriccionActual(apelacion.id)
      }
      await actualizarListas()
    },
    // Ya no estaba pendiente (409): estado real desde el servidor y lista al día.
    alNoPendiente: async (id) => {
      await seleccionar(id)
      await actualizarListas()
    },
  })

  return {
    sesion,
    autenticado,
    verificando,
    sesionVerificada,
    errorSesion,
    enviandoLogin,
    errorLogin,
    cerrando,
    segundosEspera,
    tic,
    pendientes,
    cargandoPendientes,
    errorPendientes,
    pendientesCargadas,
    pestana,
    resueltas,
    cargandoResueltas,
    errorResueltas,
    resueltasCargadas,
    seleccionadaId,
    detalle,
    cargandoDetalle,
    errorDetalle,
    verificarSesion,
    iniciarSesion,
    cerrarSesion,
    cargarPendientes,
    cargarResueltas,
    cambiarPestana,
    seleccionar,
    resolucion,
  }
}
