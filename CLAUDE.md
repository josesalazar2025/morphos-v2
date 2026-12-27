# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Morphos is a veterinary diagnostic support tool — a single-page application (SPA) that performs real-time clinical pattern detection from lab values and optionally calls an AI model (self-hosted medGemma, or Claude via the hybrid route) for clinical interpretation. It targets Canino and Felino patients.

## Project Structure (status and how-to in MIGRACION.md)

- **frontend/** — Vite + TypeScript. The vet-validated engine is ported to
  `frontend/src/analisis.ts` with a Vitest regression suite (`frontend/tests/`).
- **backend/** — FastAPI service (managed with **uv**). Structured AI output (Pydantic),
  hybrid medGemma/Claude clients, RAG retrieval, and all security (auth guard on the AI
  endpoint, rate limiting, locked CORS, secure sessions, security headers).
- **evals/** — rigorous clinical eval harness with a CI gate (`.github/workflows/evals.yml`).
- **RAG** — LlamaIndex + LanceDB; index built offline from `books/` and baked read-only
  into the image (lives in `instance/`, outside the webroot).

## Running the App

```bash
make frontend-install && make frontend-build   # build the SPA → dist/
make backend-sync && make dev                  # FastAPI on http://localhost:8000
```
Secrets come from `backend/.env` (see `backend/.env.example`) or HF Space secrets — never
from a file under the served root. For local AI, Ollama must run at
`http://localhost:11434` with a medGemma model pulled.

## Architecture

### Data Flow

```
User form input
  → analisis.ts (real-time pattern detection, no server)
  → UI updates (color-coded fields, pattern cards)

User clicks "Análisis IA"
  → ia.ts (thin typed client, sends patient data + flagged values + CSRF token)
  → POST /api/interpret (FastAPI: sesión + CSRF + rate limit)
      → recuperación RAG (LanceDB, degrada a sin-RAG si no hay índice)
      → prompt endurecido (app/ai/prompt.py)
      → [ruta medgemma] → HF Space Gradio (texto libre por defecto) u Ollama (salida estructurada)
      → [ruta claude]   → Anthropic SDK con tool use (salida estructurada validada)
  → Render de la InterpretacionClinica en #salida-ia
```

### Key Files and Their Roles

- **`frontend/src/analisis.ts`** — Core engine. Compares values against species-specific reference ranges, classifies severity (mild/moderate/severe), applies age and breed adjustments, and identifies 50+ clinical patterns (anemia types, hepatic, renal, endocrine, etc.). Cubierto por los tests dorados de `frontend/tests/analisis.test.ts` — **es la red de regresión: no tocar sin ejecutarlos**.
- **`frontend/src/ia.ts`** — Cliente tipado de `POST /api/interpret`; renderiza la salida estructurada (hallazgos, diferenciales con citas, banner de derivación). No construye el prompt (eso vive en el backend).
  - **El render se construye con nodos del DOM y `textContent`, nunca concatenando HTML.** El
    texto lo escribe un LLM alimentado con fragmentos del RAG y con los `signos_clinicos` del
    usuario, y entra por un cast (`data as RespuestaInterpretacion`) que no valida nada. La
    versión anterior era una plantilla con un helper `esc()`, y no bastaba: `esc()` escapaba
    contexto de TEXTO (dejaba pasar `"` y `'`) mientras la plantilla interpolaba valores dentro
    de ATRIBUTOS —`class="ia-prob-${probabilidad}"`, `<li value="${indice}">`— donde ni se
    llamaba. Medido: una `probabilidad` con comilla doble materializaba un `onmouseover` real
    sobre el `<span>`. `frontend/tests/ia.test.ts` lo fija con cargas útiles de etiqueta y de
    ruptura de atributo; si alguien vuelve a la plantilla, falla.
- **`frontend/src/main.ts`** — Orquestación: carga los JSON, cablea eventos del formulario, dispara el análisis, exporta PDF.
- **`frontend/src/ui.ts`** — Tab navigation (10 panels, 6 of them exam sub-tabs), swipe gestures, mobile/desktop field sync, collapsible panels.
- **`frontend/src/pdf-parser.ts`** — Client-side PDF extraction using PDF.js. Regex patterns identify analytes in Spanish/English. Runs fully in the browser. También cablea el arrastrar-y-soltar sobre los paneles de exámenes.
  - **pdf.js va vendorizado y la versión es un invariante.** Los ficheros de `assets/lib/pdfjs/`
    se copian de la devDependency `pdfjs-dist` con `npm run vendor-pdfjs`, para que la versión que
    usa el navegador y la que usan las pruebas sean la misma. **No volver a la 3.x**: leía mal los
    CMap `ToUnicode` con destinos de un byte —fuera de especificación, pero los emiten informes de
    laboratorio reales generados con Ghostscript— y devolvía cada carácter desplazado 8 bits
    ('H' → U+4800), con lo que la importación fallaba entera con «No se encontraron datos
    reconocibles». El desplazamiento **no se puede reparar a posteriori**: el '0' desplazado cae
    en U+3000 y el extractor lo normaliza a espacio, así que una ALT de 260 U/L se leería como 26.
    Por eso `textoIlegible()` detecta el caso y aborta en vez de importar números equivocados.
    Fijado en `frontend/tests/pdf-parser.test.ts` con un PDF construido con esa anomalía.
  - Un valor sólo se acepta en la línea de su etiqueta o en la línea `RESULTADO` que sigue a su
    cabecera. La ventana ciega anterior saltaba de sección: importaba el cociente A/G como
    albúmina y una densidad urinaria sacada de un párrafo interpretativo.
- **`frontend/src/panel-vacio.ts`** — Estado vacío de los seis paneles de exámenes **en escritorio**: la clase `.sin-datos` del `<section>` cambia el formulario por una zona de adjuntar (arrastrar / explorar / «Insertar resultados manualmente»). En móvil no aplica: el CSS que la enciende vive dentro de `@media (min-width: 1101px)`. Los importadores llaman a `revelarPanelDeCampo()` por cada valor inyectado, así que un panel que recibe datos sale del estado vacío solo. **Sólo depende de `dom.ts`**: lo importa `form-inject.ts`, que es la base común de los dos importadores, y colgarlo de `ui.ts` —que toca el DOM al cargarse— rompería sus tests.
- **`backend/app/ai/hf_space.py`** — Cliente del HF Space (Gradio) donde vive medGemma. Tiene tres modos: prosa (por defecto), estructurado (`MORPHOS_HF_SPACE_ESTRUCTURADO`, manda el JSON Schema de `InterpretacionClinica`) y diferenciales (`MORPHOS_HF_SPACE_DIFERENCIALES`, esquema pequeño de `ListaDiferenciales`; manda sobre el anterior). Los dos últimos están apagados hasta medirlos contra la puerta de evals. En prosa, `ai/prosa.py` limpia los tokens del modelo, detecta salida defectuosa (razonamiento filtrado, bucle, frase cortada) y envuelve el resultado en el campo `interpretacion`; un modelo local declarado `=prosa` usa la misma ruta.
- **`backend/app/ai/claude.py`** — Ruta Claude vía tool use forzado: el `input_schema` es el JSON Schema de `InterpretacionClinica`, así que valida contra Pydantic sin regex.
- **`data/valores_referencia.json`** — Reference ranges for 90 analytes per species.
- **`data/ajustes_clinicos.json`** — **Fuente única de las reglas del suelo de seguridad**:
  umbrales de gravedad, límites de las categorías de edad y factores de ajuste por edad y raza.
  Lo leen LOS DOS motores —`frontend/src/analisis.ts` (fetch, como los demás datos) y
  `backend/app/motor/gravedad.py` (disco)— y también `evals/engine_runner.ts`.
  - **No volver a incrustar estos valores en el código.** Estaban duplicados como constantes en
    ambos motores, y eso es lo que de verdad se desincroniza: la lógica de comparar no cambia
    casi nunca, los umbrales sí, y son justo lo que un veterinario querría ajustar sin pasar por
    un build. Hay una prueba a cada lado (`test_el_motor_obedece_al_json_y_no_a_constantes` y su
    gemela en `analisis.test.ts`) que muta el JSON y exige que el veredicto cambie: si alguien
    vuelve a fijar los umbrales en el código, fallan.
  - **Tampoco empaquetarlo en el bundle.** Un `import` de JSON lo inlinearía en tiempo de build
    y editar el fichero dejaría de tener efecto sin recompilar, que es justo lo que se quiere
    evitar. Se carga con `fetch`, como `valores_referencia.json`.
  - `moderado_hasta: null` significa que ese analito **nunca** llega a `grave` por ese lado (es
    el caso de `upc`, que la guía IRIS no subestadia más allá de «proteinúrico»).
  - `backend/tests/test_paridad_motor.py` ejecuta el motor TS REAL contra el puerto Python sobre
    18 casos: es el guardarraíl de que las dos implementaciones sigan de acuerdo.
- **`data/alteraciones.json`** — Nombre y descripción de cada patrón que emite `analisis.ts`; llegan
  al prompt como el bloque «Patrones detectados», no como un bloque etiológico aparte. Sólo `anemia`
  trae `etiologias` (por subtipo de VCM), y el motor ya incrusta la que corresponde en la
  descripción del patrón: el bloque que las volcaba todas se retiró el 2026-09-26 porque le decía
  «déficit de hierro» a una IMHA.

### AI Backend Configuration

La selección de ruta se aplica **en el servidor** (`MORPHOS_IA_BACKEND_DEFECTO`: `medgemma` |
`claude`), no en `localStorage`. Dentro de `medgemma`, si
`MORPHOS_HF_SPACE_URL` está definida se usa el HF Space; si se vacía, cae a Ollama en
`MORPHOS_MEDGEMMA_BASE_URL`. Ambas rutas aceptan hasta 4 imágenes (validadas en servidor:
número, mime y tamaño).

**Modelos locales elegibles desde la UI.** `MORPHOS_MODELOS_LOCALES` declara una lista blanca
(`nombre[=prosa]`, vacía por defecto → selector oculto). Si el usuario elige uno, ese modelo
manda sobre el Space y recibe **exactamente el mismo tratamiento**: RAG, prompt endurecido,
atribución de citas y suelos de seguridad viven en `ai/service.py`, no en los clientes, así que
son agnósticos del modelo. Dos invariantes que no se tocan:

- **Nombres, nunca URLs.** La base_url se queda en `medgemma_base_url`; aceptar una del cliente
  convierte `/api/interpret` en un SSRF. El nombre se valida contra la lista blanca en el
  esquema (`PeticionInterpretacion`, → 422) y otra vez en `_crear_cliente` (para las evals).
- **El modo de salida se declara, no se infiere.** `=prosa` manda el modelo por
  `ai/prosa.py` (limpieza + envoltura) en vez de por la decodificación restringida de Ollama.
  Existe porque qwen2.5:7b acepta el `format` y devuelve JSON válido con `hallazgos_clave`,
  `diferenciales` y `siguientes_pruebas` vacíos. `cliente.prosa` —no el nombre del cliente— es
  lo que el servicio consulta para elegir system prompt y suplir `requiere_derivacion`.

Para la ruta Claude el modelo por defecto es `claude-opus-5`. No cambiar a `claude-fable-5`:
cuesta el doble, exige retención de datos de 30 días (incompatible con el posicionamiento de
privacidad) y sus clasificadores pueden rechazar trabajo clínico legítimo con
`stop_reason="refusal"` — ver el comentario en `backend/app/config.py`.

### Admisión de cuentas y superficie de laboratorio

Dos defectos que se cerraron y **no se vuelven a abrir sin sustituirlos por algo mejor**:

- **El alta está CERRADA** (`registro_abierto=False` + `registro_allowlist`). Una cuenta llega
  a `/api/interpret`, que gasta cuota de ZeroGPU compartida y dinero real por la ruta Claude:
  con el alta abierta, `limite_interpret_usuario` protegía una identidad que costaba una
  petición HTTP acuñar. La comprobación de allowlist va **antes** que la de existencia, si no
  el alta se convierte en un oráculo de qué cuentas hay (403 siempre, nunca 409, fuera de la
  lista). Es una **lista de emails y no un booleano** porque `instance/` es efímero: sin ella,
  el primer reinicio deja la instancia sin cuentas y sin forma de crear ninguna.
- **Los resultados de analizador están segmentados por CLÍNICA (tenant).** El tenant lo pone
  siempre el servidor: de la API key del dispositivo en la ingesta (`clinica:clave`) y de la
  cookie firmada en la lectura. **Nunca del cuerpo ni de un parámetro** — si el puente pudiera
  declarar su clínica, mentir en un campo bastaría para escribir en la de otro. Una muestra de
  otra clínica devuelve 404, no 403. Sin tenants declarados todo cae en `principal`, así que un
  despliegue de una sola clínica no nota nada.
- **`GET /api/lab/pendientes` sigue apagado por defecto** (`lab_pendientes_habilitado=False` →
  404). Ya no es un volcado global —sólo lista la clínica de la sesión—, pero dentro de ella
  enumera todas las muestras, así que se enciende a propósito.

Las pruebas describen el defecto CERRADO; las que sólo necesitan sesión piden el fixture
`alta_abierta`. El fixture `_limitador_limpio` (autouse) vacía el contador de rate limiting
entre pruebas: es de proceso y el TestClient sale siempre de la misma IP, así que sin él los
429 aparecían según el orden de ejecución.

### Pattern Detection Logic (`analisis.ts`)

Severity comes from explicit clinical cutoffs in `data/ajustes_clinicos.json` where the analyte has them (Hct, platelets, feline potassium, creatinine, SDMA, UPC), and otherwise from how many reference-range widths the value deviates. Reference ranges are dynamically adjusted for:
- **Age** (in months): puppies and kittens (higher ALP, WBC and phosphorus ceilings) and geriatric dogs (ALP); the other age categories carry no adjustment
- **Breed**: sighthounds (higher Hct/Hgb/RBC, lower platelets and T4), Akita/Shiba and other Asian breeds (lower MCV), etc.
- **Sex**: no adjustment. `ajustes_sexo` is empty on purpose: the higher creatinine ceiling for male cats was withdrawn because neither book supports it

The `analizarResultados()` function is called on every `input` event and returns flagged findings + matched clinical patterns.

### CSS Notes

Do not use `!important` — use specificity or cascade ordering instead. The stylesheet is `css/styles.css`. The desktop grid breakpoint is `>1100px`.

### Distribución del corpus RAG

Los libros con licencia y el índice **nunca** entran en git (`books/*` y `instance/` están en
`.gitignore`). Viven en dos datasets **privados** del Hub, declarados en `scripts/hub.py` y en
`backend/app/config.py`:

| Artefacto | Repo | Tamaño | Para qué |
|---|---|---|---|
| Índice LanceDB | `blackmistcode/morphos-rag-index` | 30 MB | Lo consume la app; se hornea en la imagen |
| PDFs originales | `blackmistcode/morphos-books` | 226 MB | Sólo para reingerir |

```bash
make ingest          # construye el índice desde books/ (local, requiere grupo rag)
# Añadir un documento nuevo sin reprocesar los libros grandes (OCR sobre cientos de MB):
#   uv run --group rag python -m app.rag.ingest --fuente ../books --salida ../instance/rag_index --anexar
make curar-indice    # descarta índices alfabéticos + reetiqueta especie (ARGS=--aplicar)
make publish-index   # sube instance/rag_index al dataset privado
make fetch-index     # lo descarga (clon limpio, otra máquina, CI)
make publish-books   # respalda los PDFs (no hace falta para desplegar)
```

**Las citas llevan la página IMPRESA, no la del PDF.** El índice guarda la página del PDF (y
`rag_alcance.json` usa esa numeración), pero la p. 1 de Thrall es la 17 del PDF y la de
Fundamentals la 19. `app/rag/paginacion.py` traduce al construir cada `Fragmento`, con
`data/paginacion_libros.json` generado desde los `/PageLabels` de cada PDF (`make paginacion`,
tras añadir un libro). Fuera de un tramo numerado la cita sale sin página: nunca con una inventada.

Se usa la API de Python de `huggingface_hub`, **no el CLI `hf`**: en la versión instalada
(1.16.1) el CLI devuelve código 1 aunque la operación vaya bien, por una incompatibilidad
typer/click, y eso aborta cualquier Makefile o build.

### Alcance del corpus: qué entra y con qué especie

**`data/rag_alcance.json`** declara, por rangos de página, las dos decisiones que la ingesta y
`make curar-indice` aplican por igual (`app/rag/alcance_corpus.py`):

- **`descartes`** — rangos de página que no entran en el corpus: los preliminares (portada,
  créditos, índice general, colaboradores, prefacio; el contenido empieza en la p. 19 en ambos
  libros), el índice alfabético del final y la SECTION VII entera de Thrall (los 117 casos
  clínicos, pp. 791–1025 del PDF). Los casos son historias y analíticas de OTROS pacientes: eran
  el 28 % de los pasajes que llegaban al prompt y el modelo copiaba sus hallazgos como del
  paciente (eritroblastos y RDW ajenos en el rodenticida). La doctrina está en los capítulos.
- **`umbral_lideres_de_puntos`** — descarte por CONTENIDO: cualquier fragmento cuya fracción de
  líderes de puntos («Urine Samples . . . . . . 6») supere el umbral. Fundamentals repite un
  sumario al principio de cada capítulo, 23 bloques por todo el libro, que por rangos serían 23
  entradas a mano; la firma tipográfica los coge de una vez. El reparto real es bimodal (164
  fragmentos por encima de 0.20, 8 entre 0.05 y 0.18 con contenido real), así que 0.20 se
  equivoca por el lado de conservar.
- **`rangos`** — restringidos a una especie (abajo).

Total fuera: **1293 fragmentos, 6772 → 5479 (19 %)**: 571 de índices y sumarios, que no traen prosa clínica, y 722 de la SECTION VII (2026-09-27).

`curar-indice` **compacta al terminar**, y no es cosmético: LanceDB versiona, así que
sobrescribir deja los datos viejos en disco y el índice *crece* al quitarle filas (medido:
73 MB → 140 MB → 33 MB tras compactar). Este artefacto se sube al Hub y se hornea en la imagen.

### Sólo canino y felino

Morphos atiende **sólo canino y felino**, pero los dos libros son de patología clínica
veterinaria **comparada** y traen secciones enteras de aves, reptiles y peces (5,7 % de los
fragmentos mencionan aves). `retriever.py` filtra por especie, pero sólo excluye un fragmento
si su metadato `especie` está relleno — y hasta el 2026-08-01 **los 6772 chunks lo tenían
vacío**, así que el filtro estaba inerte sobre el índice real aunque sus tests pasaran contra un
índice sintético que sí lo traía.

Sólo se etiquetan **secciones declaradas por el propio libro en su índice** (488 fragmentos,
8,9 % de los 5479, como `no_domestico`). El material comparado que menciona caballo o vaca de pasada se deja
intacto: enseña el principio general y sirve igual para un perro. Etiquetar no es descartar —esas
secciones siguen en el corpus, sólo quedan fuera del alcance de un paciente canino o felino.

**Si se reingiere o se reetiqueta, hay que `make publish-index`**: si no, el arreglo se queda en
local y las builds siguen bajando el índice sin etiquetar. `test_alcance_corpus.py` comprueba el
índice REAL (se omite donde no está) precisamente porque un fixture sintético no puede ver este
fallo.

En Docker, `WITH_RAG=1` es el valor por defecto y los modelos (bge-m3 + bge-reranker-v2-m3,
~6.4 GB) se hornean en `/opt/hf` con `HF_HUB_OFFLINE=1` en runtime, para que un fallo de red no
degrade la recuperación en silencio. Si `instance/rag_index` no está en el contexto de build, la
imagen lo descarga usando `HF_TOKEN` como **secreto de build** (nunca `--build-arg`, que quedaría
en el historial de capas). Al arrancar, `_verificar_rag()` distingue en el log entre «RAG
desactivado a propósito», «faltan dependencias» y «falta el índice».

### Coding notes

All variables should be named in spanish unless they're referencing common technical names like tab, input, output, etc.
Always use descriptive names for variables and functions keeping legibility as a priority.
Don't use aligment spaces.
