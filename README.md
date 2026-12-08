# SocialTOX-Apelaciones

Sistema de detección y moderación de comentarios ofensivos en español (**SocialTOX**) ampliado con un **agente de apelaciones de sanciones** basado en Claude (API de Anthropic) con supervisión humana obligatoria.

---

## Índice

1. [Descripción del proyecto](#1-descripción-del-proyecto)
2. [Modelo de Machine Learning](#2-modelo-de-machine-learning)
3. [Arquitectura](#3-arquitectura)
4. [Patrones agénticos](#4-patrones-agénticos)
5. [Funcionamiento](#5-funcionamiento)
6. [Requisitos previos e instalación](#6-requisitos-previos-e-instalación)
7. [Configuración](#7-configuración)
8. [Ejecución](#8-ejecución)
9. [Pruebas](#9-pruebas)
10. [Persistencia y limitaciones](#10-persistencia-y-limitaciones)
11. [Autoría y proyecto base](#11-autoría-y-proyecto-base)
12. [Asistencia de inteligencia artificial](#12-asistencia-de-inteligencia-artificial)

---

## 1. Descripción del proyecto

### SocialTOX (proyecto base)

SocialTOX analiza comentarios de texto e identifica distintos niveles de lenguaje ofensivo mediante técnicas de Procesamiento de Lenguaje Natural (PLN) y Machine Learning. Su objetivo es apoyar la moderación de contenido en plataformas digitales: a partir de la categoría predicha, el sistema aplica una acción de moderación (advertencia o restricción temporal de la sesión).

### Agente de apelaciones (proyecto final)

Cuando un usuario recibe una restricción, puede **apelarla** explicando su motivo. Un agente basado en Claude analiza la apelación consultando, mediante herramientas de solo lectura, el incidente, el historial de la sesión, la política de sanciones y el propio clasificador, y genera una **recomendación fundamentada con evidencias verificables** (`APROBAR`, `RECHAZAR` o `INSUFICIENTE`).

La **decisión final corresponde siempre a un moderador humano**, que debe aprobar o rechazar con una justificación obligatoria. Claude recomienda; nunca decide.

### Resultado verificable para el usuario

- El usuario ve el estado de su apelación (`PENDIENTE`, `APROBADA`, `RECHAZADA` o `EXPIRADA`) y la justificación escrita por el moderador.
- Si la apelación se aprueba, la restricción apelada se levanta y el usuario puede volver a publicar.
- En el «Historial de análisis», un comentario sancionado indica si tiene apelación asociada y su estado.

---

## 2. Modelo de Machine Learning

### Categorías

| Categoría | Significado |
|---|---|
| `NO` | Comentario no ofensivo |
| `NOE` | Lenguaje vulgar u obsceno no ofensivo |
| `OFG` | Lenguaje ofensivo dirigido a un grupo |
| `OFP` | Lenguaje ofensivo dirigido a una persona |

### Modelos y métricas (primer parcial)

Se entrenaron y compararon dos modelos con representación TF-IDF. Resultados sobre el conjunto de prueba (13 606 comentarios), tomados de `resultados/resultados_modelos.json`:

| Modelo | Accuracy | F1 macro |
|---|---|---|
| **Regresión Logística** | **83,93 %** | **64,57 %** |
| XGBoost | 83,08 % | 54,81 % |

La **Regresión Logística** obtuvo el mejor F1 macro y es el **modelo principal** integrado en la API. XGBoost se mantiene como modelo de comparación.

F1 por clase de la Regresión Logística: NO 0,914 · NOE 0,709 · OFG 0,303 · OFP 0,656. La clase `OFG` es la más difícil (211 ejemplos de prueba); esta limitación del clasificador es una de las razones por las que las apelaciones aportan valor.

### Política de sanciones

Definida en `api/moderation_service.py` (`PENALIZACIONES`), según el número de infracciones confirmadas de la sesión:

| Infracción | Acción |
|---|---|
| 1.ª | Advertencia |
| 2.ª | Restricción de 1 minuto |
| 3.ª | Restricción de 5 minutos |
| 4.ª | Restricción de 15 minutos |
| 5.ª o más | Restricción de 30 minutos |

---

## 3. Arquitectura

```
┌──────────────────────────┐        ┌───────────────────────────────────────────┐
│  Frontend (Vue 3 + Vite) │  HTTP  │  Backend (FastAPI)                         │
│  localhost:5173          │◄──────►│  localhost:8001                            │
│  · Usuario: analizar,    │ cookie │  · /api/analizar ──► Clasificador OffendES │
│    historial, apelar     │ sesión │  · Rutas de apelaciones (usuario)          │
│  · Moderador: revisión,  │ + CSRF │  · Rutas del moderador (autenticadas)      │
│    recomendación, decisión│        │  · Servicio del agente ──► Agente ReAct ───┼──► Claude (API de Anthropic)
└──────────────────────────┘        │  · Almacenes en RAM: incidentes,           │
                                    │    sanciones, apelaciones, análisis,       │
                                    │    auditoría, sesiones de moderador        │
                                    └───────────────────────────────────────────┘
```

### Componentes

| Componente | Ubicación | Función |
|---|---|---|
| Frontend | `frontend/src/` | Interfaz Vue 3: análisis de comentarios, historial, sanciones y apelaciones del usuario, panel del moderador |
| API | `api/main.py` | Aplicación FastAPI, CORS restringido, cookie de sesión firmada, rutas |
| Clasificador OffendES | `src/models/offendes_moderacion.py` (función `analizar_comentario`) | Predicción de categoría y probabilidades con el modelo de Regresión Logística |
| Moderación | `api/moderation_service.py`, `api/moderation_store.py` | Aplica la política de sanciones y guarda infracciones y restricciones |
| Incidentes | `api/incidentes_store.py` | Registra cada infracción aplicada (comentario, categoría, probabilidades, sanción) |
| Apelaciones | `api/apelaciones_store.py`, `api/rutas_apelaciones.py` | Ciclo de vida de las apelaciones y sus estados |
| Agente | `api/agente/` | Agente ReAct, herramientas, esquemas, prompts y cliente LLM |
| Servicio del agente | `api/servicio_agente.py` | Conecta el agente con la API y con el clasificador |
| Cliente de Anthropic | `api/cliente_anthropic.py`, `api/proveedor_llm.py` | Llamadas a Claude con límites de solicitudes y presupuesto estimado |
| Análisis | `api/analisis_store.py` | Estado de cada análisis del agente, caché y cupos de uso |
| Resolución y auditoría | `api/rutas_resolucion.py`, `api/auditoria_apelaciones.py` | Recomendación, decisión humana y registro de auditoría |
| Autenticación del moderador | `api/auth_moderador.py`, `api/sesion_moderador.py`, `api/rutas_sesion_moderador.py` | Inicio de sesión con contraseña, cookie HttpOnly, token CSRF, validación de `Origin` y límite de intentos; alternativa con token `Bearer` |
| Configuración | `api/config.py` | Lectura y validación de variables de entorno |

### Herramientas del agente

Definidas en `api/agente/fuente_apelacion.py`. Son **seis herramientas de solo lectura, sin argumentos** (el agente no puede elegir qué apelación consultar: la decide el servidor):

| Herramienta | Qué devuelve |
|---|---|
| `obtener_apelacion` | Estado, motivo y fechas de la apelación |
| `obtener_incidente` | Comentario sancionado, categoría, tipo y número de infracción, y coherencia con la política |
| `obtener_clasificacion_original` | Probabilidades y margen originales del clasificador |
| `obtener_historial_sesion` | Incidentes y contadores de la sesión apelante |
| `reevaluar_comentario` | Nueva clasificación del comentario con el mismo clasificador OffendES |
| `consultar_politica_sancion` | Tabla vigente de minutos por infracción |

Ninguna herramienta puede aprobar, rechazar, levantar restricciones ni modificar contadores.

---

## 4. Patrones agénticos

### Tool Use (uso de herramientas)

- **Dónde:** `api/agente/herramientas.py` (registro, validación y ejecución) y `api/agente/fuente_apelacion.py` (definición de las seis herramientas).
- **Función:** Claude solo puede invocar herramientas de una lista blanca. Cada definición se envía con `strict: true` y `additionalProperties: false`, y el servidor vuelve a validar los argumentos antes de ejecutar. Los resultados se devuelven como observaciones con identificador (`obs_N`), que el modelo debe citar como evidencia.

### ReAct (razonar y actuar)

- **Dónde:** `api/agente/agente_apelaciones.py` (clases `AgenteApelaciones` y `ConfigAgente`) y `api/agente/prompts.py`.
- **Función:** ciclo acotado «el modelo decide qué consultar → se ejecuta la herramienta → el modelo recibe la observación → nueva decisión», hasta producir una recomendación final estructurada. Está limitado a **6 iteraciones** y **10 llamadas a herramientas** por análisis. El servidor valida la recomendación con Pydantic (`api/agente/esquemas.py`) y comprueba que cada evidencia citada coincida exactamente con lo que devolvió la herramienta. `APROBAR` y `RECHAZAR` exigen haber consultado `reevaluar_comentario`.

### Human-in-the-Loop (humano en el ciclo)

- **Dónde:** `api/rutas_resolucion.py`, `api/apelaciones_store.py` (`aprobar`, `resolver`), `api/auditoria_apelaciones.py` y, en el frontend, `PanelModerador.vue`, `RecomendacionAgente.vue`, `FormularioResolucion.vue` y `AuditoriaApelacion.vue`.
- **Función:** el agente solo recomienda. La aprobación o el rechazo los registra un moderador autenticado mediante `POST /api/moderador/apelaciones/{apelacion_id}/resolucion`, con **justificación obligatoria** (1 a 1000 caracteres). La auditoría separa las recomendaciones de la IA de las decisiones humanas e indica si la decisión coincide o no con la sugerencia del agente.

---

## 5. Funcionamiento

1. **Sanción.** El usuario analiza comentarios en «Analizar comentario». Si el clasificador detecta lenguaje ofensivo, se registra una infracción y, desde la segunda, una restricción temporal de su sesión (ver la política de sanciones).
2. **Apelación.** Mientras la restricción está activa, el usuario abre «Moderación y sanciones» → «Apelar mi restricción» y escribe su motivo. El servidor asocia la apelación a la restricción vigente de esa sesión (el cliente no puede elegir otra). Cada restricción admite una sola apelación.
3. **Análisis del agente.** En «Revisión de apelaciones», el moderador inicia sesión, selecciona la apelación pendiente y solicita la recomendación. El agente consulta la apelación, el incidente, el historial, la política y **vuelve a ejecutar el clasificador OffendES** mediante sus herramientas.
4. **Recomendación de Claude.** Claude devuelve `APROBAR`, `RECHAZAR` o `INSUFICIENTE`, con fundamentos, evidencias citadas y limitaciones. Una recomendación ya generada se vuelve a mostrar desde la caché sin nuevo costo.
5. **Revisión humana.** El moderador revisa el comentario original, las probabilidades, las evidencias y el estado actual de la restricción del usuario.
6. **Decisión.** El moderador aprueba o rechaza con una justificación obligatoria. El agente no puede hacerlo por él.
7. **Registro y efecto.**
   - **APROBADA:** se levanta únicamente la restricción apelada; los contadores de infracciones no cambian. Si después se aplicó otra sanción, esa sigue vigente.
   - **RECHAZADA:** la restricción se mantiene.
   - La decisión queda en la auditoría y el usuario ve el resultado y la justificación en «Mis apelaciones».

### Estado EXPIRADA

Si la restricción apelada deja de estar vigente **antes** de que un moderador resuelva (porque cumplió su duración, porque una sanción posterior la reemplazó o por otra causa), la apelación pasa a `EXPIRADA`:

- No es una decisión humana: no tiene moderador ni justificación.
- Ya no puede aprobarse ni rechazarse, y nunca vuelve a `PENDIENTE`.
- Se muestra con su motivo de expiración y con la fecha real de expiración solo cuando se conoce; nunca se inventa.
- Aparece en el «Historial» del moderador junto con las apelaciones aprobadas y rechazadas.

---

## 6. Requisitos previos e instalación

### Requisitos

| Herramienta | Versión verificada en el entorno de desarrollo |
|---|---|
| Python | 3.13 (el entorno virtual usa 3.13.17) |
| Node.js | `^22.18.0` o `>=24.12.0` (campo `engines` de `frontend/package.json`; desarrollado con 24.19.0) |
| npm | Incluido con Node.js |

Dependencias principales: `fastapi 0.162.0`, `uvicorn 0.54.0`, `anthropic 2.16.0`, `python-dotenv 1.2.4`, `pydantic 2.14.2`, `scikit-learn 1.9.1`, `pandas 3.1.0`, `nltk 3.10.4` (ver `requirements.txt`) y, en el frontend, `vue ^3.5.42` y `vite ^8.2.2` (ver `frontend/package.json`).

> `xgboost` no figura en `requirements.txt`: solo se necesita para reproducir los experimentos de comparación de los notebooks, no para ejecutar la API.

### Backend

Desde la raíz del repositorio:

```bash
python -m venv venv
```

Activar el entorno virtual en Windows:

```bash
# PowerShell o CMD
venv\Scripts\activate
```

Instalar las dependencias:

```bash
pip install -r requirements.txt
```

### Frontend

```bash
cd frontend
npm install
```

### Configuración

Crear el archivo `.env` a partir de `.env.example` (ver la sección siguiente) antes de arrancar el backend: sin `SOCIALTOX_SESSION_SECRET` válido el servidor no arranca.

---

## 7. Configuración

### Crear `.env`

Copiar la plantilla en la raíz del repositorio y completar los valores:

```bash
# PowerShell
Copy-Item .env.example .env
```

Para generar secretos aleatorios (token, contraseña y secreto de sesión, todos **distintos**):

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

> **Nunca subas el `.env` real al repositorio** ni compartas la clave de Anthropic, el token, la contraseña o el secreto de sesión. Solo `.env.example`, con valores de ejemplo, forma parte del repositorio.

Prioridad de la configuración: **variables de entorno del sistema > `.env` > valores predeterminados del código** (`load_dotenv` con `override=False` en `api/config.py`). Un valor inválido en una variable del proveedor desactiva la integración con Anthropic (el agente responde 503) en lugar de arrancar con una configuración insegura.

### Variables de la aplicación

| Variable | Obligatoria | Descripción |
|---|---|---|
| `SOCIALTOX_SESSION_SECRET` | Sí | Firma de las cookies de sesión. Mínimo 32 caracteres; sin él el servidor no arranca |
| `SOCIALTOX_MODERATOR_ID` | Sí (para el moderador) | Identificador del moderador registrado en cada decisión (máximo 100 caracteres) |
| `SOCIALTOX_MODERATOR_PASSWORD` | Sí (para el panel) | Contraseña del formulario de acceso. Mínimo 16 caracteres y distinta del token y del secreto de sesión |
| `SOCIALTOX_MODERATOR_TOKEN` | Opcional | Token `Bearer` alternativo para las rutas `/api/moderador/*` (mínimo 32 caracteres) |

Si falta la configuración del moderador, sus rutas responden 503 (fallo cerrado).

### Variables de Anthropic

La integración con Claude está **desactivada por defecto**. Para activarla hacen falta `SOCIALTOX_ANTHROPIC_ENABLED=true` **y** una clave válida.

| Variable | Predeterminado | Rango | Descripción |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | — | — | Clave de la API de Anthropic (solo en el `.env` local) |
| `SOCIALTOX_ANTHROPIC_ENABLED` | `false` | `true`/`false` | Activa el cliente real |
| `SOCIALTOX_ANTHROPIC_MODEL` | `claude-haiku-5-5` | — | Solo se activan modelos con precios verificados en el código |
| `SOCIALTOX_ANTHROPIC_MAX_OUTPUT_TOKENS` | 1024 | 64–4096 | Tokens de salida por solicitud |
| `SOCIALTOX_ANTHROPIC_MAX_INPUT_TOKENS` | 40000 | 5000–100000 | Tokens de entrada por solicitud (también se reservan del presupuesto como peor caso) |
| `SOCIALTOX_ANTHROPIC_TIMEOUT_SECONDS` | 30 | 1–120 | Tiempo máximo por solicitud, sin reintentos |
| `SOCIALTOX_ANTHROPIC_MAX_REAL_ANALYSES` | 10 | 1–50 | Análisis reales por proceso |
| `SOCIALTOX_ANTHROPIC_MAX_REQUESTS` | 60 | 1–1000 | Solicitudes al proveedor por proceso |
| `SOCIALTOX_ANTHROPIC_BUDGET_USD` | 5 | 0,01–1000 | Presupuesto **estimado** por proceso (no es un límite de la cuenta) |
| `SOCIALTOX_ANTHROPIC_TRIAGE_ENABLED` | `false` | `true`/`false` | Triaje real de solicitudes con texto libre |
| `SOCIALTOX_ANTHROPIC_EFFORT` | `medium` | `low`/`medium`/`high` | Esfuerzo del modelo |

### Límites de uso del agente

| Límite | Valor | Configuración |
|---|---|---|
| Análisis por apelación | 2 | Fijo en el código |
| Análisis por hora (global) | 3 | `SOCIALTOX_AGENT_MAX_ANALYSES_PER_HOUR` (1–100) |
| Análisis por día (global) | 10 | `SOCIALTOX_AGENT_MAX_ANALYSES_PER_DAY` (1–500) |
| Iteraciones por análisis | 6 | Fijo en el código |
| Llamadas a herramientas por análisis | 10 | Fijo en el código |

Las ventanas por hora y por día son deslizantes. Volver a mostrar una recomendación ya generada no consume cupo; solicitar un nuevo análisis sí. Si los cupos por hora o por día son inválidos, se usan los predeterminados (3 y 10).

---

## 8. Ejecución

Se necesitan dos terminales.

### Backend (FastAPI)

Desde la raíz del repositorio, con el entorno virtual activado:

```bash
uvicorn api.main:app --port 8001
```

El repositorio no incluye un script de arranque. El módulo `api.main:app` y el puerto 8001 son los que espera el frontend (`frontend/vite.config.js` y `API_URL` en `frontend/src/composables/useSocialTox.js`). No se recomienda `--reload` durante una demostración: cada recarga reinicia el proceso y borra los datos en memoria.

- API: <http://localhost:8001>
- Estado del servidor: <http://localhost:8001/api/salud>
- Documentación interactiva de FastAPI: <http://localhost:8001/docs>

### Frontend (Vue)

```bash
cd frontend
npm run dev
```

Abrir <http://localhost:5173>. El backend solo acepta los orígenes `http://localhost:5173` y `http://127.0.0.1:5173` (`ORIGENES_PERMITIDOS` en `api/config.py`), por lo que el frontend debe servirse en ese puerto.

### Acceso a los paneles

| Rol | Dónde | Cómo |
|---|---|---|
| Usuario | «Analizar comentario», «Historial» y «Moderación y sanciones» | Sin inicio de sesión: la identidad es la cookie de sesión del navegador |
| Moderador | «Revisión de apelaciones» | Contraseña definida en `SOCIALTOX_MODERATOR_PASSWORD` |

Para probar varias apelaciones a la vez se pueden usar sesiones de navegador distintas (por ejemplo, ventanas privadas), ya que cada sesión tiene sus propias sanciones.

---

## 9. Pruebas

Todas las pruebas son locales: el agente se prueba con clientes simulados y **no realiza llamadas reales a Anthropic**.

### Backend

Desde la raíz, con el entorno virtual activado:

```bash
python -m unittest discover -s tests -t .
```

Resultado verificado: **718 pruebas, `OK`**.

### Frontend

El `package.json` no define un script `test`. Las pruebas usan el ejecutor integrado de Node (`node:test`) y se ejecutan por archivo desde `frontend/`:

```bash
cd frontend
node --test tests/apelaciones.test.mjs
```

Archivos de prueba en `frontend/tests/`: `apelaciones`, `clienteApi`, `componentes`, `historial`, `historialTerminal`, `moderador`, `muestras`, `presentacion`, `resolucion`, `restriccion` y `sesion` (todos con extensión `.test.mjs`).

### Compilación del frontend

```bash
cd frontend
npm run build
```

Genera la versión de producción en `frontend/dist/`.

---

## 10. Persistencia y limitaciones

- **Todo el estado vive en memoria (RAM)**: sanciones e infracciones, incidentes, apelaciones, análisis del agente, auditoría, estadísticas en vivo, sesiones del moderador y contadores del proveedor. **Reiniciar el backend borra todos esos datos.** No hay base de datos.
- El «Historial de análisis» del usuario solo existe en la página abierta: se borra al recargar.
- Los contadores y el presupuesto del proveedor son por proceso y se reinician con él. El costo mostrado es una **estimación local**; el costo real solo consta en la consola de Anthropic.
- Los incidentes se guardan con un máximo de 50 por sesión; el historial del moderador muestra las 100 apelaciones terminadas más recientes.
- La expiración de las apelaciones se evalúa al consultarlas (sin procesos en segundo plano); por eso la fecha en que se registra una expiración puede ser posterior a la fecha real.
- El clasificador tiene un rendimiento limitado en `OFG` (F1 0,303); el agente lo reutiliza como herramienta, por lo que su reevaluación **no es una evidencia independiente**.
- Existe un único moderador configurado por servidor.

---

## 11. Autoría y proyecto base

- **Proyecto base:** SocialTOX, desarrollado en el primer parcial (exploración de datos, preprocesamiento PLN, entrenamiento y comparación de modelos, API e interfaz). Las contribuciones de ese proyecto se detallan en [`CONTRIBUCIONES.md`](CONTRIBUCIONES.md).
- **Proyecto final:** repositorio individual **SocialTox-Apelaciones**, que añade el agente de apelaciones sobre SocialTOX.

Componentes correspondientes al desarrollo del agente de apelaciones:

- **Backend:**
  - `api/agente/` (agente, herramientas, esquemas, prompts, cliente LLM);
  - `api/servicio_agente.py`, `api/proveedor_llm.py`, `api/cliente_anthropic.py`;
  - `api/analisis_store.py`, `api/apelaciones_store.py`, `api/auditoria_apelaciones.py`, `api/limitador_frecuencia.py`;
  - `api/rutas_apelaciones.py`, `api/rutas_resolucion.py`, `api/rutas_sesion_moderador.py`, `api/auth_moderador.py`, `api/sesion_moderador.py`;
  - y la configuración del proveedor y del moderador en `api/config.py`.
- **Frontend:**
  - componentes `ApelacionesUsuario`, `EstadoApelacion`, `ResolucionApelacionUsuario`, `PanelModerador`, `LoginModerador`, `ListaPendientes`, `DetalleApelacionModerador`, `RecomendacionAgente`, `FormularioResolucion` y `AuditoriaApelacion`;
  - composables `useApelaciones`, `useModerador`, `useResolucion`, `useSondeoSesion` y `useAsociacionApelaciones`;
  - utilidades `apelaciones.js`, `moderador.js` y `clienteApi.js`.
- **Pruebas:** `tests/` (backend) y `frontend/tests/` (frontend).

### Estructura del proyecto

```
SocialTOX/
├── api/                     # Backend FastAPI
│   ├── agente/              # Agente de apelaciones (ReAct, herramientas, prompts)
│   └── ...                  # Rutas, almacenes, configuración, servicios
├── data/
│   ├── raw/                 # Conjuntos de datos (OffendES)
│   └── processed/
├── docs/                    # Documentación del proyecto
├── frontend/                # Interfaz Vue 3 + Vite
│   ├── src/                 # Componentes, composables y utilidades
│   └── tests/               # Pruebas del frontend (node:test)
├── notebooks/               # Exploración y experimentos
├── resultados/              # Métricas de los modelos y auditoría técnica del agente
├── src/
│   ├── models/              # Modelos entrenados y clasificador OffendES
│   └── nlp/                 # Preprocesamiento de texto
├── tests/                   # Pruebas del backend (unittest)
├── .env.example             # Plantilla de configuración (sin secretos)
├── requirements.txt
├── CONTRIBUCIONES.md
└── README.md
```

---

## 12. Asistencia de inteligencia artificial

Durante el desarrollo se utilizaron herramientas de inteligencia artificial como apoyo:

- **ChatGPT:** apoyo en la consulta de conceptos y en la redacción de instrucciones y textos.
- **Claude Code:** asistencia en la implementación, revisión y depuración del código, redacción de pruebas automatizadas, auditorías técnicas y documentación.

Las decisiones de diseño, la revisión del código generado y la validación del funcionamiento fueron responsabilidad de quien desarrolló el proyecto. El uso de estas herramientas no sustituye la comprensión del sistema que se presenta.
