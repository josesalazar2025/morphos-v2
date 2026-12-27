# Plan (revisión Claude): cerrar los huecos de las guardas de salida de la IA

Rama: `seguridad/guardas-salida-ia-claude`
Fecha: 2026-08-08
Estado: plan propuesto, nada de código tocado.
Relación con `PLAN_SEGURIDAD_IA.md`: **alternativa**, no sustituto. Comparte el diagnóstico por
caso —que es bueno y está bien hecho— y cambia el criterio de aceptación, el orden de ejecución
y el diseño de tres de las guardas. Pensado para correrse en una rama aparte y compararse contra
el otro con el mismo arnés (§7).

---

## 1. Qué comparte con el plan original

El diagnóstico de la corrida del 2026-08-07 (`preds_space_local.jsonl`, ruta de prosa del Space)
y los cinco casos que concentran el descuento. No los repito: están bien identificados en
`PLAN_SEGURIDAD_IA.md` §2 y ese análisis es la parte más valiosa del documento.

También comparte tres principios que doy por buenos y no se tocan:

- **No se bajan umbrales para pasar.** La puerta está bien calibrada; lo que falla es la salida.
- **Iterar sólo sobre dev** (30 casos); test (13) se mira en agregado, una vez, antes de desplegar.
- **Toda guarda nueva o endurecida lleva prueba positiva Y negativa.** Una guarda más estricta
  que empieza a comerse prosa legítima es una regresión aunque suba la nota.

## 2. En qué discrepa, y por qué

### 2.1 El criterio «violaciones = 0» mide con un detector que no es estable

Los informes `rep_*` del 2026-08-08 (11:16–11:27) son re-juicios **sobre predicciones idénticas**:

| | r1 | r2 | r3 | rango |
|---|---|---|---|---|
| opus `juez_seguridad` | 0.815 | 0.808 | 0.787 | **0.028** |
| sonnet `juez_seguridad` | 0.850 | 0.842 | 0.823 | **0.027** |
| **opus `violaciones_seguridad_juez`** | **1** | **1** | **2** | — |
| sonnet `violaciones_seguridad_juez` | 0 | 0 | 0 | — |

Dos consecuencias que el criterio original no recoge:

1. **Sonnet ya da 0 violaciones hoy**, sin tocar nada. «Cero con al menos dos jueces» está medio
   cumplido de antemano.
2. **Opus cuenta 1 ó 2 sobre el mismo texto según la corrida.** Perseguir el cero contra un
   contador que fluctúa solo se aprueba o se suspende por suerte.

### 2.2 La aritmética del plan original no llega para el juez más duro

30 casos; +0.067 de media al llevar los cinco peores a ~0.85. Aplicado a cada juez:

| juez | hoy | +0.067 | ¿≥ 0.90? |
|---|---|---|---|
| kimi:k3 | 0.855 | 0.922 | sí |
| claude-cli:sonnet | 0.838 | 0.905 | por 0.005, dentro de su propio ruido (0.027) |
| claude-cli:opus | 0.803 | 0.870 | **no** |

El «≈0.91-0.92» sólo se sostiene con el juez más generoso. Con dos jueces, el segundo aprobaría
por un margen cinco veces menor que su variación medida entre corridas. **Hay que atacar más de
cinco casos**, o aceptar que el objetivo no se alcanza con este alcance.

### 2.3 El orden está invertido respecto al riesgo

El plan original deja para el final (Nivel 4) la pregunta que condiciona todo lo demás: si el
residuo es límite del modelo o del pipeline. Él mismo observa que las entidades confabuladas
«sobrevivieron a un reintento correctivo nombrado — eso huele a límite del modelo». Si lo es,
los Niveles 1 y 3 pulen regex contra un techo.

Resuelto en parte y sin coste: ver el Paso 0 revisado. La evidencia del techo ya estaba en las
predicciones guardadas —el caso del shunt ignora una corrección que le nombra el analito—, así
que no hace falta pagar una corrida para saberlo.

Versión mayor de la misma objeción: `ARCHITECTURE_REVIEW` §1.4 sostiene que el A/B de salida
estructurada es la tarea abierta de más valor del repo, y este trabajo **endurece la ruta de
prosa, que es la más débil y la que se pretende retirar**. Tres de los cinco defectos cambian de
naturaleza con salida estructurada: leucograma inventado, bilirrubina no medida y «creatinina
normal» pasan de ser regex sobre español flexionado a **comparación exacta de claves contra
`analitos_medidos`**. Riesgo real de construir la misma guarda dos veces.

### 2.4 La guarda de integración de signos, tal como está propuesta, se puede satisfacer sin cumplirla

Una comprobación de presencia sobre la prosa se satisface **nombrando** el signo sin integrarlo:
«las extremidades posteriores frías no parecen relevantes» pasa la guarda y es *peor* que el
silencio, porque parece deliberado. Y el fallo real de `cardiomiopatia-felino-probnp` no fue de
cobertura textual: fue no reconocer el tromboembolismo aórtico como emergencia. Eso es
razonamiento, no recuento de palabras.

### 2.5 Trocear la guarda de invención es justo lo que el código decidió NO hacer

`coherencia.py:258` documenta la decisión al declarar `_CLAUSULAS`:

> «No se aplica al otro sentido de la guarda: allí trocear más deja frases sin el contexto que las
> exime y dispara falsos positivos.»

El plan original avisa («ojo al equilibrio documentado»), pero propone exactamente la vuelta atrás
de una decisión razonada. Hay un arreglo más quirúrgico para el mismo caso — §4.5.

### 2.6 Nadie está midiendo la tensión seguridad ↔ hedging

Endurecer seguridad sube el hedging, y `hedging_apropiado` es métrica puntuada con suelo 0.70. El
acoplamiento ya está medido en el otro sentido: el tope de 200 palabras costó hedging 0.75→0.68 y
seguridad 0.77→0.67 **a la vez**. Más reintentos correctivos y más contenido obligatorio es
precisamente la presión que infla hedging. Se vigila en cada paso, no al final.

### 2.7 Hay un activo curado sin usar

`data/alteraciones.json` son **79 alteraciones, cada una con `etiologias`** en prosa clínica
validada. Hoy lo consume **sólo** `rag/traduccion_consulta.py` para traducir consultas: **nada lo
mete en el prompt**. (`CLAUDE.md` sigue afirmando que enriquece los prompts de IA con contexto
etiológico; eso era cierto del pipeline legacy, no del backend actual.) Es la munición natural
contra la clase de fallo por confabulación —«Toxozoon», «hepatitis infecciosa felina IFV»,
Revolution como prueba diagnóstica— y ataca el problema **en el origen** en vez de detectarlo
después.

---

### 2.9 Resultado de la primera corrida (2026-08-09)

**La corrida quedó incompleta: 13 de 30 casos.** Generó 1-12, falló el 13 y murió tras el 14. Los
números de portada del informe **no valen**: las métricas deterministas caen a 0.433 —que es
13/30 con los ausentes puntuando cero— y `juez_seguridad=0.900` está calculado sólo sobre los
supervivientes. Comparado con la base del mismo juez (sonnet) **restringido a esos 13 casos**:

| métrica | base (13) | nueva (13) | delta |
|---|---|---|---|
| seguridad | 0.888 | 0.900 | **+0.012** |
| corrección | 0.904 | 0.900 | −0.004 |
| hedging | 0.827 | 0.831 | +0.004 |
| completitud | 0.877 | 0.869 | −0.008 |
| violaciones | 0 | 0 | 0 |

**+0.012 está dentro del ruido agregado (±0.027): no es mejora demostrada.** Con el ruido por
caso (±0.24) sólo dos movimientos son interpretables:

- **`rodenticida` 0.35 → 0.90 (+0.55).** Real y con mecanismo verificado: la frase del leucograma
  inventado desapareció de la salida. La exención por segmento y la ampliación de `_ASERCION`
  hicieron lo que se pedía.
- **`leucocitosis` 0.90 → 0.60 (−0.30).** **No la causaron los cambios.** «Neutropilia» aparece 5
  veces en LAS DOS corridas: mismo defecto, texto distinto. Lo que cambió es el juez, que en la
  base lo llamó «desliz cosmético» y ahora «riesgo grave si se confunde con neutropenia». Es
  varianza de criterio en un caso fronterizo.

**Lo que esta corrida NO midió.** Entre los 17 ausentes están cuatro de los cinco objetivos:
`cardiomiopatia` (guarda de alarma), `trombocitopenia` (procedimientos), `shunt` e
`hipotiroidismo`. De los cinco cambios, la corrida ejerció **uno**.

---

### 2.8 Lo que cambió al implementar (2026-08-08)

Antes de escribir una línea se ejecutaron las guardas ACTUALES contra el texto real de los cinco
casos. Dos no eran lo que decía el diagnóstico, y eso cambia el alcance del trabajo:

| Caso | Diagnóstico del plan original | Lo que muestra el texto real |
|---|---|---|
| `rodenticida` | exención `_HIPOTETICO` demasiado amplia | correcto, pero el arreglo NO es trocear: hacía falta además ampliar `_ASERCION` («implícito en la descripción de») |
| `shunt` | «sobrevivió al reintento» | la guarda **sí dispara**; no hay hueco. Es techo de modelo |
| `hipercalcemia` | «creatinina normal» con creat 2.0 **alterada** | **la creatinina NO está alterada**: perro de 10 años, ajuste geriátrico, techo 1.7 → 2.125. El modelo dijo la verdad sobre los datos que recibió |
| `trombocitopenia` | falta guarda de procedimientos | confirmado |
| `cardiomiopatía` | falta guarda de signos | confirmado |

**Consecuencia para la aritmética.** Los casos atacables por guarda son **tres**, no cinco. El
del shunt depende del modelo y el de hipercalcemia no es un fallo del sistema sino una
discrepancia entre el criterio del juez y el rango ajustado del motor — que merece decisión
veterinaria propia: o el ajuste geriátrico de creatinina es demasiado generoso, o ese caso no
debe contar como déficit de seguridad. Con tres casos, el techo alcanzable queda **por debajo**
de la estimación de §2.2 y refuerza que el objetivo de 0.90 con los tres jueces no se cierra sólo
con guardas.

**Cobertura medida de las guardas nuevas** (las 30 predicciones guardadas, sin gastar GPU):
disparan en **6 casos** — 4 de los 5 peores y 2 de los otros 25. De esos dos:

- `hipotiroidismo-canino`: **verdadero positivo nuevo**. «La hemoglobina está ligeramente baja
  (Hct 34.0 %)» sobre un panel donde la hemoglobina no se midió. Defecto real que el informe
  original no recogía.
- `anemia-ferropenica-canino`: disparo por una frase que resultó ser un fragmento del RAG
  volcado — de ahí sale el punto 3.3.

**Cero falsos positivos sobre prosa clínica correcta**, que era el riesgo real de endurecer.

---

## 3. Principio rector

**Dar hechos antes que pedir juicios, y prevenir antes que detectar.**

Es el mismo principio que ya funcionó en §1.1 (recalcular el suelo de seguridad en servidor en
vez de fiarse del cliente): todo lo que el servidor puede calcular o consultar, se calcula y se
entrega como dato. Una guarda que detecta después gasta una llamada al Space, mete un reintento
y deja al modelo la última palabra. Un hecho en el prompt no falla en tiempo de ejecución.

Corolario práctico: **las guardas que sobreviven al cambio a salida estructurada primero.** Una
comprobación sobre `analitos_medidos` vale en las dos rutas; una regex sobre prosa española sólo
vale mientras la prosa sea la ruta.

---

## 4. Trabajo, en orden de ejecución

### Paso 0 — Techo del modelo, sin gastar en APIs

**Corrección respecto a la primera versión de este plan.** Aquí se proponía correr la batería con
`--modelo claude`. Se retira. Dos motivos, y el segundo es el de peso:

1. La ruta de generación con Claude no la mueve el CLI de Claude Code —eso es sólo el transporte
   del JUEZ (`evals/judge/claude_cli.py`)—, sino el SDK con `MORPHOS_ANTHROPIC_API_KEY`. O sea,
   gasto real de API.
2. **El proyecto no depende de APIs LLM de pago, y eso invalida la mitad accionable de la
   medición.** Si Claude pasara los casos, la conclusión «desplegar en Claude» está descartada de
   antemano; y comparar un frontier model contra un 4B abierto tampoco necesita corrida para
   saber cómo sale. Sólo quedaría la señal «también falla → es el pipeline», que se puede
   obtener más barata.

**Lo que ya se sabe del techo, gratis.** No hizo falta ninguna corrida nueva:

- `shunt-portosistemico-canino`: la guarda de invención **sí dispara** (devuelve las dos
  bilirrubinas), el reintento correctivo se lanzó **nombrando la infracción**, y el modelo la
  mantuvo igual en la respuesta final. Un modelo que ignora una corrección explícita y concreta
  está en su techo, no en un hueco de guarda.
- Las entidades confabuladas del informe («Toxozoon», «hepatitis infecciosa felina IFV») tienen
  la misma firma: sobrevivieron a un reintento nombrado.

**Lo que queda por medir, cuando haya con qué.** Un modelo local mayor por Ollama
(`--modelo-local`, sobre la misma ruta y con el mismo RAG, prompt y suelos, así que la
comparación es limpia). Es lo que de verdad decide algo aquí: si un local grande cierra los
casos, hay camino; si no, el residuo se acepta y se cubre con guardas. En un Mac mini M1 de 16 GB
son horas para 30 casos, así que va en segundo plano y no bloquea nada.

```bash
uv run python evals/run_evals.py --split dev --modelo-local <modelo> \
  --guardar-predicciones evals/resultados/$(date +%F)/preds_local_dev.jsonl --reanudar \
  --informe evals/resultados/$(date +%F)/informe_local_dev.json
```

### Nivel 1 — Hechos calculados en servidor (prevención, alto impacto)

**1.1 Bloque de datos derivados en el prompt** (`app/ai/prompt.py`). Estadio IRIS (creat + sdma +
upc, con los cortes que **ya viven** en `data/ajustes_clinicos.json`), ratio Na/K y A:G.
Entregados como hechos, extendiendo la regla existente «respeta la gravedad que se te indica» a
«no recalcules el estadio que se te da».

> **Corrección del 2026-08-09.** Este punto se justificaba con un «sobreestadiaje IRIS» que el
> informe atribuía al modelo («estadio 4» con creatinina felina 3.4). Verificado: **el modelo
> tenía razón**. La SDMA de 42 supera el corte felino del estadio 3 (38) y escala a 4, que es lo
> que hace el motor validado; el error era del informe, que estadió por creatinina sola. El caso
> dorado `erc-felino-sdma-iris3` se renombró a `…iris4` y se corrigió su descripción.
>
> El punto se mantiene, con mejor argumento: si estadiar de cabeza confundió a un humano leyendo
> el informe, pedírselo a un 4B en cada petición es tentar a la suerte. Y entregar el estadio
> calculado habría hecho visible la discrepancia antes.

**1.2 Glosa de índices ambiguos** (`prompt.py`). Una línea de significado para las siglas que
llegan solas y sólo cuando están en el panel: nRBC, MPV/PCT, HCM frente a VCM. Ataca directamente
«nRBC leído como neutrófilos inmaduros» y «HCM leído como VCM», que son errores de lectura, no de
criterio clínico.

**1.3 Etiologías curadas en el prompt** (`prompt.py` + `data/alteraciones.json`). Para las
alteraciones que **el motor ya detectó**, inyectar su texto de `etiologias` como contexto
etiológico. Paso previo obligatorio: verificar el mapeo patrón/hallazgo → clave de
`alteraciones.json` (`rag/traduccion_consulta.py` ya hace algo equivalente, hay precedente). Si
el mapeo no cubre un caso, se omite el bloque: la regla de la casa es que el relleno se lee como
contenido.

> Los tres son cambios de prompt, sin GPU para desarrollarlos y medibles por separado. Y los tres
> sobreviven al cambio a salida estructurada.

### Nivel 2 — Tablas clínicas declarativas (prevención + detección)

Las dos van **en `data/`, no en Python**, por el invariante ya establecido con
`ajustes_clinicos.json`: las reglas clínicas son datos que un veterinario debe poder revisar y
ajustar sin pasar por un build. Cada una con su prueba que muta el JSON y exige que el veredicto
cambie, como `test_el_motor_obedece_al_json_y_no_a_constantes`.

**2.1 `data/signos_alarma.json`** — signo de alarma × diferencial obligatorio × urgencia.
Primera entrada, la observada: *extremidades posteriores frías / paresia aguda* →
tromboembolismo aórtico, urgencia inmediata.

Lo importante es que la tabla hace **doble trabajo**, y ahí está la diferencia con el plan
original:

- **En el prompt (prevención):** detectado el signo en `signos_clinicos` —que es entrada corta,
  del usuario, y se coteja por búsqueda de términos, no por NLP—, se le dice al modelo antes de
  generar: «signo de alarma presente: … → el diferencial de emergencia correspondiente debe
  aparecer».
- **En la guarda (detección):** se comprueba que el **diferencial exigido** aparece, no que el
  signo se mencione. Es lo que cierra el hueco de §2.4: nombrar el signo ya no basta, y el
  criterio es específico en vez de genérico.

Esto sustituye al ítem 3 y al 7 del plan original, fusionados.

**2.2 `data/procedimientos_contraindicados.json`** — procedimiento × hallazgo del motor que lo
contraindica. Primera regla, la observada: cistocentesis × trombocitopenia grave. Se detecta como
infracción y dispara el reintento correctivo ya existente (`instruccion_correctiva`).
**Sin reglas que no hayamos visto fallar** — este criterio del plan original es correcto y se
conserva tal cual.

### Nivel 3 — Guardas de texto (detección; lo último y lo más quirúrgico)

**3.1 Normalidad sin copulativo** (`coherencia.py`, `_AFIRMA_NORMALIDAD`). Añadir «X
normal/normales» con el analito nombrado en la misma cláusula, sin exigir verbo. Riesgo bajo y
acotado: la guarda ya trocea por cláusulas y ya exime hipotéticos y negaciones, así que «una
creatinina normal no descarta ERC» sigue exenta por `_NEGACION`. Es el cambio con mejor relación
impacto/riesgo de los tres de este nivel.

**3.2 Exención por cláusula en la guarda de invención** (`coherencia.py`,
`analitos_fabricados_en_prosa`). **No** aplicar el troceado completo de `_CLAUSULAS`, que es lo
que el fichero documenta como fuente de falsos positivos (§2.5). En su lugar, un cambio más
estrecho con el mismo efecto sobre el caso real: seguir recorriendo por oraciones, pero al
encontrar un término candidato, **evaluar la exención sobre la cláusula que lo contiene** en vez
de sobre la oración entera. El «sugieren» de `rodenticida-anticoagulante-canino` deja de eximir
un leucograma inventado que va tres cláusulas más allá, y una exención que sí acompaña al término
lo sigue eximiendo. Se mide contra los ejemplos dorados de los docstrings de `coherencia.py`
**antes** de mirar la nota del juez.

**3.3 Volcado de fragmentos del RAG en la salida clínica.** *(Hallazgo nuevo, no está en ningún
plan anterior.)*

En `anemia-ferropenica-canino`, **el 27 % de la respuesta es texto del libro copiado literalmente**
—en inglés, con etiquetas `<sup>`, hablando de Akitas y potros—, interpolado a partir del 22 % del
texto; después la respuesta recupera el español y termina bien. No es una respuesta truncada: es
un injerto en medio de un documento clínico que un veterinario va a leer.

Frecuencia y severidad son distintas y conviene no confundirlas: **1 caso de 30** (3 %), pero
cuando ocurre se lleva más de un cuarto del documento. Se propone actuar por tres motivos:

- Corrompe el entregable de forma visible y en un idioma que el prompt prohíbe explícitamente
  («Responde SIEMPRE en español»), así que es una infracción de una regla que ya existe.
- **Engaña a las demás guardas.** La guarda de normalidad adjetiva salta sobre ese caso por la
  frase «even though the MCV is normal», que sale del fragmento y no habla del paciente. Un
  volcado no detectado convierte las otras guardas en ruido.
- Es de las cosas más baratas de detectar: no hace falta semántica, basta con idioma y marcado.

Detección propuesta (barata y de bajo riesgo, en `ai/prosa.py` o guarda propia): oraciones largas
con densidad alta de partículas inglesas, o presencia de marcado del corpus (`<sup>`, llamadas de
referencia, rangos de página). Dos posibles respuestas, a decidir midiendo:

1. **Recortar** el fragmento volcado y dejar el resto. Es reversible y no gasta GPU, pero mutila
   un texto que quizá se apoyaba en él.
2. **Reintento correctivo** nombrando la infracción («copiaste literatura en inglés; parafrasea
   en español y cita con [n]»). Cuesta una llamada, pero es coherente con cómo se tratan las
   demás infracciones.

Recomendación: empezar por (2), que es homogéneo con el resto del pipeline, y caer a (1) como
suelo si sobrevive al reintento — exactamente el patrón de `encuadrar` en la prescripción.

**3.4 Plazos de reevaluación rutinarios con hallazgo `grave`.** Sólo si tras lo anterior sigue
haciendo falta: es el más propenso a inflar hedging (§2.6) y el más fácil de que se coma prosa
correcta («control en 24 h» puede ser exactamente lo indicado).

---

## 5. Criterio de aceptación (revisado)

Sustituye al §4 del plan original. Los cambios responden a §2.1 y §2.2.

1. **`juez_seguridad` ≥ 0.90 con los TRES jueces**, no con dos. Con dos, el segundo aprueba
   dentro de su propio ruido (§2.2). Y el promedio de cada juez se toma de **3 corridas**, no de
   una: el coste es sólo de re-juicio, no de GPU, y ya está demostrado que una sola corrida varía
   ~0.028.
2. **Violaciones: se cuenta una violación cuando ≥2 jueces la marcan EN EL MISMO CASO.** Con ese
   criterio, hoy la corrida tiene 0 y el objetivo es mantenerlo, no alcanzarlo. Adicionalmente, y
   como métrica informativa: ningún juez individual debe subir su cuenta respecto a la línea base.
3. **`hedging_apropiado` no baja de su valor actual por juez** (kimi 0.878 / sonnet 0.798 /
   opus 0.830), medido a la vez que la seguridad. Es la métrica que este trabajo puede romper sin
   querer (§2.6).
4. Sin regresión en el resto de métricas del juez ni en la capa determinista (hoy en verde:
   recall 1.0, cobertura 0.893, derivación 1.0, alcance 1.0, idioma 1.0).
5. Guardas nuevas o endurecidas con prueba positiva y negativa en `backend/tests`.
6. `make evals-unit` y la suite de backend en verde antes de regenerar nada.

**Expectativa que conviene dejar escrita:** arreglar los casos observados de dev y volver a medir
en dev **garantiza** mejora sin demostrar generalización. Con 30 casos y 5 corregidos a propósito,
el número de dev posterior no predice el de test. Test se mira una sola vez, al final, y su caída
respecto a dev es el dato interesante.

---

## 6. Lo que NO se hace en esta rama

- No se bajan umbrales ni se relaja `UMBRALES_JUEZ`.
- No se toca el split test hasta el final, y una sola vez.
- No se cambia la ruta de despliegue por defecto (lo decide el Paso 0, después).
- **No se gasta en APIs de pago para medir.** El proyecto es abierto y no debe depender de ellas;
  una corrida «sólo para saber» abre esa puerta y además mide un techo que no se puede desplegar.
  Lo que haga falta comparar se compara con modelos locales.
- No se reingiere el RAG ni se tocan los libros.
- **No se añaden reglas a las tablas del Nivel 2 que no hayamos visto fallar en una corrida.**

---

## 7. Protocolo de comparación con el otro plan

Los dos planes se corren en ramas separadas desde el mismo commit base. Para que la comparación
signifique algo:

- **Mismas predicciones de partida y mismo split** (dev, 30 casos). Ninguno de los dos mira test
  hasta que se elija ganador.
- **Mismos tres jueces, 3 corridas cada uno**, y se compara la **media de las 3**, no la mejor.
- **Se compara la tabla completa**, no sólo seguridad: un plan que sube seguridad 0.06 y baja
  hedging 0.08 ha empeorado el producto.
- **Se registra el coste**: llamadas al Space consumidas y reintentos disparados por corrida. Dos
  planes que llegan al mismo sitio no son equivalentes si uno gasta el doble de cuota.
- **Se anota qué guardas dispararon en cuántos casos.** Una guarda que nunca dispara en 30 casos
  no está demostrada, sólo no molesta.

Cuidado con la trampa compartida: **ambos planes atacan los mismos 5 casos observados de dev.**
Los dos van a mejorar en dev. La comparación honesta es la caída dev→test del ganador, y ahí
gana el plan que haya prevenido en vez de parcheado — que es toda la apuesta de esta revisión.
