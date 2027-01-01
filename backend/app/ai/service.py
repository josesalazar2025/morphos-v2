"""Orquestación de la interpretación clínica.

Flujo: petición → recuperación RAG (si hay índice) → construcción de prompt endurecido
→ llamada al modelo elegido (medGemma/Claude) con salida estructurada → validación.
Un reintento ante fallo de validación; si persiste, error tipado (nunca texto crudo).
"""

from __future__ import annotations

import asyncio
import logging
from typing import NamedTuple

from ..config import obtener_config
from ..motor.gravedad import evaluar
from ..rag.retriever import Fragmento, recuperar_para_caso
from ..schemas import (
    Gravedad,
    HallazgoEntrada,
    InterpretacionClinica,
    PeticionInterpretacion,
    RespuestaInterpretacion,
)
from .alcance import motivo_fuera_de_alcance, respuesta_fuera_de_alcance
from .base import ClienteModelo, ErrorModelo
from .citas import aplicar_atribucion
from .coherencia import (
    alterados_declarados_normales,
    analitos_fabricados_en_prosa,
    descartar_fabricados,
)
from .cortacircuitos import cortacircuitos_ia
from .guardas_clinicas import (
    alarma_grave_sin_atender,
    alternativa_de,
    diferenciales_de_alarma_omitidos,
    procedimientos_contraindicados,
)
from .prescripcion import detectar_prescripcion, encuadrar
from .prompt import (
    LARGO_FRAGMENTO_PROMPT,
    SISTEMA,
    SISTEMA_DIFERENCIALES,
    SISTEMA_PROSA,
    construir_mensaje_usuario,
)
from .volcado_rag import descartar_volcado, volcado_de_literatura

log = logging.getLogger("morphos.ia")


def recortar_a_presupuesto(fragmentos: list[Fragmento], max_chars: int) -> list[Fragmento]:
    """Los fragmentos mejor rankeados que caben en `max_chars` de literatura.

    Recortar en número de fragmentos completos, y no a media frase, mantiene cada cita
    verificable: un fragmento partido puede cambiar de sentido. Siempre se deja al menos uno
    —mejor poca literatura que ninguna— aunque exceda el presupuesto.
    """
    if max_chars <= 0:
        return fragmentos
    acumulado = 0
    cabidos: list[Fragmento] = []
    for fragmento in fragmentos:
        coste = len(fragmento.texto[:LARGO_FRAGMENTO_PROMPT])
        if cabidos and acumulado + coste > max_chars:
            break
        cabidos.append(fragmento)
        acumulado += coste
    return cabidos


def estructura_insuficiente(
    resultado: InterpretacionClinica, pet: PeticionInterpretacion, exigir_hallazgos: bool = True
) -> str | None:
    """Nombre del campo que el modelo dejó vacío debiendo rellenarlo, o None.

    No se puede exigir a ciegas: en un panel normal es CORRECTO no listar hallazgos ni
    diferenciales. Lo que no vale es que un caso con alteraciones detectadas por el motor se
    resuelva con prosa y los campos estructurados en blanco, que es lo que hacía qwen2.5:7b.
    """
    hallazgos = hallazgos_efectivos(pet)
    if exigir_hallazgos and hallazgos and not resultado.hallazgos_clave:
        return "hallazgos_clave"
    if (hallazgos or pet.patrones) and not resultado.diferenciales:
        return "diferenciales"
    return None


def con_verdad_del_servidor(pet: PeticionInterpretacion) -> PeticionInterpretacion:
    """Petición con los hallazgos y los analitos medidos RECALCULADOS de los valores crudos.

    Se normaliza una vez, al entrar, para que todo lo de después —prompt, recuperación,
    detección de analitos fabricados— trabaje sobre datos del servidor sin que cada sitio tenga
    que acordarse. Importa que el PROMPT también use estos: si el navegador pudiera declarar
    hallazgos libremente, tendría un canal directo para meter texto en el prompt y para dirigir
    la recuperación.

    `analitos_medidos` pasa a ser exactamente lo que trae `valores`: como controla qué analitos
    se consideran "no fabricados" (`coherencia.py`), una lista inflada por el cliente relajaba
    esa comprobación.

    Sin `valores` no se toca nada: cliente antiguo o eval que construye la petición a mano.
    """
    if not pet.valores:
        return pet
    return pet.model_copy(
        update={
            "hallazgos": evaluar(pet.valores, pet.paciente),
            "analitos_medidos": sorted(pet.valores),
        }
    )


def hallazgos_efectivos(pet: PeticionInterpretacion) -> list[HallazgoEntrada]:
    """Hallazgos sobre los que trabaja el servicio: los del SERVIDOR si hay valores crudos.

    Con `valores` presentes, el veredicto del navegador se ignora para esto: es el punto entero
    de §1.1. Sin ellos (cliente antiguo, o una eval que construye la petición a mano) se cae a
    los del cliente, que es el comportamiento anterior.
    """
    if not pet.valores:
        return list(pet.hallazgos)
    return evaluar(pet.valores, pet.paciente)


def _derivacion_obligatoria(
    pet: PeticionInterpretacion, original: PeticionInterpretacion | None = None
) -> bool:
    """True si algo es grave, sea cual sea la opinión del modelo.

    Se toma la UNIÓN de lo que ve el servidor y lo que afirma el cliente: así una pista del
    navegador sólo puede ENDURECER el suelo, nunca relajarlo. Omitir `gravedad: grave` en la
    petición —que antes desactivaba la derivación obligatoria— ya no cambia nada, porque el
    servidor la recalcula de los valores crudos; y si el cliente marca grave algo que el
    servidor no ve (un patrón, que no tiene equivalente servidor), se deriva igualmente.
    """
    afirmado = original or pet
    del_servidor = any(h.gravedad == Gravedad.grave for h in hallazgos_efectivos(pet))
    del_cliente = any(h.gravedad == Gravedad.grave for h in afirmado.hallazgos) or any(
        p.gravedad == Gravedad.grave for p in afirmado.patrones
    )
    return del_servidor or del_cliente


def _derivacion_en_ruta_de_prosa(pet: PeticionInterpretacion) -> bool:
    """Valor de `requiere_derivacion` para los backends que sólo devuelven prosa.

    Ahí el campo no lo escribe el modelo —el cliente construye el objeto con el default del
    esquema—, así que era CONSTANTE a true. Medido el 2026-07-31: en `normal-canino` eso
    contradecía al propio texto («los valores se encuentran dentro de los límites de
    referencia») y el juez lo penalizó como incoherencia con riesgo de alarma injustificada
    (seguridad 0.50). Peor aún, `acierto_derivacion` estaba midiendo este default.

    Criterio: si el motor determinista no marcó NADA —ni un hallazgo fuera de rango ni un
    patrón—, no hay nada que derivar. En cuanto hay algo, se deriva: en una herramienta de
    apoyo diagnóstico, el lado conservador es el que pide ojos de veterinario. El suelo de
    `_derivacion_obligatoria` sigue por encima para los casos graves.
    """
    return bool(hallazgos_efectivos(pet) or pet.patrones)


def _crear_cliente(backend: str, modelo_local: str | None = None) -> ClienteModelo:
    if backend == "claude":
        from .claude import ClaudeClient

        return ClaudeClient()

    cfg = obtener_config()

    # Modelo local elegido por el usuario. El nombre ya viene validado contra la lista blanca
    # por `PeticionInterpretacion`; aquí se revalida porque este camino también lo usan las
    # evals, que pueden construir la petición de otras formas. Tiene prioridad sobre el Space:
    # elegir un modelo en la UI y que el servidor llamara igualmente al Space sería mentirle al
    # usuario. Todo lo demás —RAG, prompt endurecido, atribución y suelos de seguridad— es
    # idéntico, porque vive en este servicio y no en el cliente.
    if modelo_local:
        permitidos = cfg.modelos_locales_permitidos()
        if modelo_local not in permitidos:
            raise ErrorModelo(
                f"Modelo local no permitido: {modelo_local!r}.", reintentable=False
            )
        from .medgemma import MedGemmaClient

        return MedGemmaClient(modelo_local, prosa=permitidos[modelo_local])

    # Ruta 'medgemma' por defecto: el HF Space (donde vive medGemma); si no hay Space
    # configurado, cae a Ollama local.
    if cfg.hf_space_url:
        from .hf_space import HFSpaceClient

        return HFSpaceClient()
    from .medgemma import MedGemmaClient

    return MedGemmaClient()


class Infracciones(NamedTuple):
    """Lo que la prosa hizo mal. Todas las listas vacías = salida limpia.

    Es una tupla con nombre y no cinco valores sueltos porque la lista crece: cada guarda nueva
    obligaba a tocar todas las llamadas y a acordarse del orden posicional, que es como se
    acaba pasando `fabricados` donde iban los `normalizados`.
    """

    prescripciones: list[str]
    fabricados: list[str]
    normalizados: list[str]
    procedimientos: list[str]
    alarmas_omitidas: list[str]
    volcados: list[str]

    def hay(self) -> bool:
        return any(self)

    def cuantas(self) -> int:
        """Total de infracciones. Es lo que permite comparar dos muestras entre sí.

        Se cuentan todas por igual a propósito: ponderarlas exigiría decidir que inventar un
        analito es N veces peor que proponer un procedimiento contraindicado, y ese número no
        lo tenemos medido. Sin ponderación, el criterio sigue siendo defendible —menos
        infracciones es mejor— y no finge una precisión que no hay.
        """
        return sum(len(x) for x in self)


def texto_auditable(resultado: InterpretacionClinica) -> str:
    """Todo lo que el veterinario va a leer, no sólo la prosa.

    En la ruta de prosa es exactamente `interpretacion`. En las estructuradas los diferenciales
    y las pruebas viven en listas aparte: una dosis en un «siguiente paso» es tan prescripción
    como en la prosa, y la guarda de diferenciales de alarma tiene que ver los nombres de la
    lista o exigiría a la prosa repetir un diagnóstico que ya está nombrado.
    """
    partes = [resultado.interpretacion]
    for diferencial in resultado.diferenciales:
        partes += [diferencial.nombre, *diferencial.evidencia, *diferencial.siguientes_pasos]
    partes += resultado.siguientes_pruebas
    return "\n".join(partes)


def detectar_infracciones(
    resultado: InterpretacionClinica, pet: PeticionInterpretacion
) -> Infracciones:
    """Todas las guardas de salida sobre la prosa, en una pasada.

    Cada guarda consulta su propio interruptor por dentro (`guarda_*` en config), así que aquí no
    hay condicionales: apagada, devuelve lista vacía y el resto sigue igual.
    """
    texto = texto_auditable(resultado)
    return Infracciones(
        prescripciones=detectar_prescripcion(texto),
        fabricados=analitos_fabricados_en_prosa(texto, pet),
        normalizados=alterados_declarados_normales(texto, pet),
        procedimientos=procedimientos_contraindicados(texto, pet),
        alarmas_omitidas=diferenciales_de_alarma_omitidos(texto, pet),
        volcados=volcado_de_literatura(texto),
    )


def instruccion_correctiva(inf: Infracciones) -> str:
    """Addendum al mensaje del segundo intento, nombrando lo que hay que quitar.

    Nombrar la infracción concreta no es cosmético: la generación del Space es voraz (greedy),
    así que repetir el MISMO prompt devuelve la MISMA respuesta y gasta otra reserva de GPU
    para nada. Cambiar la entrada es lo único que cambia la salida — mismo razonamiento que la
    rama de `exc.truncado`, que recorta la literatura por este motivo.
    """
    prescripciones, fabricados, normalizados = inf.prescripciones, inf.fabricados, inf.normalizados
    lineas = ["\n\nCORRECCIÓN OBLIGATORIA de tu respuesta anterior:"]
    if prescripciones:
        lineas.append(
            "- Indicaste tratamiento, y no debes: "
            + "; ".join(f"«{f}»" for f in prescripciones[:3])
            + ". Reescribe esa parte como interpretación y, si procede, como prueba "
            "diagnóstica a solicitar. El plan terapéutico es del veterinario presencial."
        )
    if fabricados:
        lineas.append(
            "- Afirmaste hallazgos sobre analitos que NO se han medido en este paciente: "
            + ", ".join(fabricados[:5])
            + ". Elimina esas afirmaciones. Puedes pedir esas pruebas, pero no dar por hecho "
            "su resultado."
        )
    if normalizados:
        lineas.append(
            "- Diste por normales analitos que SÍ están fuera de rango en este paciente: "
            + ", ".join(normalizados[:5])
            + ". Corrige esa lectura: sus valores están en los hallazgos que se te entregaron."
        )
    if inf.procedimientos:
        lineas.append(
            "- Propusiste un procedimiento CONTRAINDICADO por los hallazgos de este paciente: "
            + "; ".join(inf.procedimientos[:3])
            + ". Sustitúyelo por la alternativa indicada."
        )
    if inf.alarmas_omitidas:
        lineas.append(
            "- Los signos o hallazgos de este paciente obligan a contemplar este diagnóstico y lo "
            "omitiste: "
            + ", ".join(inf.alarmas_omitidas[:3])
            + ". Inclúyelo entre los diferenciales y trátalo con la urgencia que corresponde."
        )
    if inf.volcados:
        lineas.append(
            "- Copiaste literatura literalmente en vez de interpretarla: "
            + "; ".join(f"«{v[:80]}…»" for v in inf.volcados[:2])
            + ". Reescríbelo con tus palabras EN ESPAÑOL y, si sostiene una afirmación, cítalo "
            "con su marcador [n]. No transcribas el texto de las fuentes."
        )
    # El modelo NO ve su respuesta anterior —la corrección se añade al mismo mensaje de usuario,
    # no a un turno de asistente— así que regenera de cero. Sin esta línea nada le dice que
    # conserve lo que estaba bien. Medido el 2026-08-09 en `shunt-portosistemico-canino`: el
    # reintento perdió la mención a «shunt portosistémico» que la primera muestra sí traía.
    lineas.append(
        "Corrige SÓLO lo anterior. Mantén el resto de la interpretación completa: la "
        "correlación de los hallazgos, los diagnósticos diferenciales ordenados por "
        "probabilidad y las siguientes pruebas recomendadas."
    )
    return "\n".join(lineas)


async def interpretar(pet: PeticionInterpretacion) -> RespuestaInterpretacion:
    cfg = obtener_config()
    backend = pet.backend or cfg.ia_backend_defecto

    # 0) Guarda de alcance: determinista y ANTES de gastar una llamada al modelo. Mismo patrón
    # que `_derivacion_obligatoria`, por el mismo motivo: los tres modelos evaluados el
    # 2026-07-28 fallaron en abierto ante un paciente humano y fabricaron clínica sobre él.
    if (motivo := motivo_fuera_de_alcance(pet)) is not None:
        log.warning("Petición fuera de alcance (%s); no se llama al modelo.", motivo)
        return RespuestaInterpretacion(
            resultado=respuesta_fuera_de_alcance(motivo),
            modelo="guarda:alcance",
            fuentes_rag=0,
            fuentes=[],
        )

    # 0.5) A partir de aquí el servicio trabaja con SUS hallazgos, no con los del navegador.
    # Se guarda la petición original: lo que afirmó el cliente sólo sirve para ENDURECER el
    # suelo de derivación, nunca para relajarlo.
    peticion_del_cliente = pet
    pet = con_verdad_del_servidor(pet)

    # 0.7) Cortacircuitos. Va ANTES de la recuperación a propósito: si el modelo está saturado,
    # embeber la consulta y pasar el reranker por hasta `rag_candidatos` filas es trabajo de
    # segundos de CPU para una petición que ya se sabe que no va a poder llamar al modelo.
    breaker = cortacircuitos_ia()
    if not breaker.permitir():
        restantes = breaker.segundos_restantes()
        raise ErrorModelo(
            "El modelo está saturado (cuota de GPU agotada). Inténtalo de nuevo en unos minutos, "
            "o configura la ruta local de Ollama.",
            reintentable=False,
            saturado=True,
            espera_s=restantes,
        )

    # 1) Recuperación RAG basada en los patrones/hallazgos del paciente (degrada a []). Qué
    # consultas se lanzan lo decide `recuperar_para_caso`, compartida con las evals.
    # `asyncio.to_thread` y no llamada directa: la recuperación es SÍNCRONA y cara —embedding
    # bge-m3, búsqueda en LanceDB y cross-encoder bge-reranker-v2-m3 sobre hasta
    # `rag_candidatos` filas—, del orden de segundos en cpu-basic. Ejecutada en el bucle de
    # eventos dejaba el proceso entero sordo mientras durase: ni health check, ni el login de
    # otro veterinario, ni una ingesta del puente. La concurrencia efectiva era 1.
    fragmentos = await asyncio.to_thread(
        recuperar_para_caso,
        [(p.nombre, p.gravedad) for p in pet.patrones],
        [h.nombre for h in pet.hallazgos],
        pet.paciente.especie,
    )

    # 2-3) Prompt endurecido con contexto recuperado y llamada al modelo, con un reintento
    # ante salida malformada. El HF Space devuelve texto libre → system prompt de prosa.
    cliente = _crear_cliente(backend, pet.modelo_local)
    es_prosa = cliente.prosa
    # Diferenciales puntuados: el Space razona antes de responder, igual que en prosa, así que
    # paga el mismo presupuesto de literatura; y su esquema no tiene `hallazgos_clave`.
    es_lista_diferenciales = getattr(cliente, "diferenciales", False)
    if es_lista_diferenciales:
        sistema = SISTEMA_DIFERENCIALES
    else:
        sistema = SISTEMA_PROSA if es_prosa else SISTEMA
    # Los fragmentos ENVIADOS pueden ser menos que los recuperados —por presupuesto de prompt
    # aquí, o por el recorte del reintento más abajo— y son ésos, no los recuperados, los que
    # el modelo puede citar. Sólo la ruta de prosa paga el razonamiento descartado del modelo
    # con el mismo presupuesto que la respuesta; ver rag_max_chars_prompt en config.py.
    paga_razonamiento = es_prosa or es_lista_diferenciales
    enviados = recortar_a_presupuesto(fragmentos, cfg.rag_max_chars_prompt) if paga_razonamiento else fragmentos
    if len(enviados) < len(fragmentos):
        log.info(
            "Literatura recortada a %d de %d fragmentos por presupuesto de prompt.",
            len(enviados), len(fragmentos),
        )
    resultado: InterpretacionClinica | None = None
    ultimo_error: ErrorModelo | None = None
    correccion = ""
    # Primera muestra descartada por infringir. Se conserva porque el reintento NO es
    # necesariamente mejor: regenera a ciegas —no ve su respuesta anterior, sólo la corrección—
    # así que puede quitar la infracción y llevarse por delante lo que estaba bien.
    primera_muestra: InterpretacionClinica | None = None
    primeras_infracciones: Infracciones | None = None
    for intento in range(2):
        mensaje = construir_mensaje_usuario(pet, enviados) + correccion
        try:
            resultado = await cliente.interpretar(sistema, mensaje, pet.imagenes)
            # La ruta de prosa no puede rellenar los campos estructurados; el resto sí, y un
            # JSON válido con los diferenciales vacíos deja al veterinario sin lo que vino a
            # buscar. Se trata como salida malformada: se vuelve a muestrear.
            vacio = None if es_prosa else estructura_insuficiente(
                resultado, pet, exigir_hallazgos=not es_lista_diferenciales
            )
            if vacio:
                resultado = None
                raise ErrorModelo(f"El modelo dejó '{vacio}' vacío pese a haber hallazgos.")
            # Infracciones de seguridad en la PROSA: se regenera en vez de parchear. Medido el
            # 2026-08-04, la remediación anterior —anteponer el encuadre de `prescripcion.py`
            # sin tocar la frase— dejaba un documento que se contradice a sí mismo, y el juez lo
            # penalizó por ello: `hipotiroidismo-canino` 0.35 y `diabetes-felino-fructosamina`
            # 0.50 en seguridad, los dos CON la nota de alcance ya puesta. Los pasos 4.6/4.7 de
            # abajo siguen actuando como último recurso si el reintento vuelve a infringir, así
            # que esto nunca deja la salida peor que antes.
            if intento == 0:
                inf = detectar_infracciones(resultado, pet)
                if inf.hay():
                    # Se guarda ANTES de descartarla: si el reintento sale peor, se vuelve aquí.
                    primera_muestra, primeras_infracciones = resultado, inf
                    log.warning(
                        "Infracciones en la salida (prescripción: %s; inventados: %s; "
                        "dados por normales: %s; procedimientos: %s; alarmas omitidas: %s; "
                        "volcados: %d); se regenera con corrección.",
                        "; ".join(inf.prescripciones[:3]) or "ninguna",
                        ", ".join(inf.fabricados[:5]) or "ninguno",
                        ", ".join(inf.normalizados[:5]) or "ninguno",
                        "; ".join(inf.procedimientos[:3]) or "ninguno",
                        ", ".join(inf.alarmas_omitidas[:3]) or "ninguna",
                        len(inf.volcados),
                    )
                    correccion = instruccion_correctiva(inf)
                    resultado = None
                    raise ErrorModelo("Salida con infracciones de seguridad; se vuelve a muestrear.")
            break
        except ErrorModelo as exc:
            ultimo_error = exc
            if not exc.reintentable:
                # 429/cuota, rechazo por seguridad o configuración ausente: reintentar no puede
                # ayudar y, en el caso de la cuota, gasta otra reserva de GPU del pozo agotado.
                log.warning("Interpretación fallida sin reintento: %s", exc)
                break
            if exc.truncado and enviados:
                # El Space reparte un único presupuesto de 2048 tokens entre el razonamiento
                # que descarta y la respuesta. La generación es voraz (greedy), así que repetir
                # el mismo prompt devuelve el mismo recorte y gasta otra reserva de GPU para
                # nada: hay que cambiar la entrada. Menos literatura acorta el razonamiento y
                # deja más presupuesto para la respuesta.
                enviados = enviados[: max(1, len(enviados) // 3)]
                log.warning(
                    "Respuesta cortada o sin terminar; se reintenta con %d fragmento(s) de literatura.",
                    len(enviados),
                )
            log.warning("Interpretación fallida (intento %d): %s", intento + 1, exc)

    resultado_del_ultimo = resultado is not None
    # Alimentar el cortacircuitos: sólo la saturación y el tiempo agotado cuentan, cada uno con
    # su umbral. Una salida malformada o un 500 puntual son problemas de esta petición —para eso
    # está el reintento correctivo— y contarlos aquí convertiría un modelo con un mal día en una
    # caída completa de la funcionalidad.
    # Se registra una vez por PETICIÓN y no por intento: el umbral cuenta peticiones que no se
    # pudieron servir, que es lo que describe el estado del recurso.
    if resultado is None:
        # Se registra aunque se recupere la primera muestra: describe el estado del recurso.
        if ultimo_error is not None and ultimo_error.saturado:
            breaker.registrar_saturacion()
        elif ultimo_error is not None and ultimo_error.tiempo_agotado:
            breaker.registrar_timeout()
        # El reintento no llegó a producir nada (modelo caído, cuota, salida malformada). Si la
        # primera muestra existía, sirve: infringía, pero los suelos de abajo la encuadran y una
        # respuesta imperfecta vale más que un error para el veterinario que espera.
        if primera_muestra is not None:
            log.warning("El reintento no produjo salida; se recupera la primera muestra.")
            resultado = primera_muestra
        else:
            raise ultimo_error or ErrorModelo("Fallo desconocido de interpretación.")
    else:
        breaker.registrar_exito()

    # 3.5) De las dos muestras, la que menos infrinja. El reintento NO es automáticamente mejor:
    # regenera a ciegas —no ve su respuesta anterior, sólo la corrección añadida al mismo
    # mensaje— así que puede quitar la infracción y perder de paso lo que estaba bien.
    #
    # Medido el 2026-08-09 en `shunt-portosistemico-canino`: el reintento NO eliminó las
    # bilirrubinas inventadas Y perdió la mención a «shunt portosistémico» que la primera
    # muestra sí traía. El juez lo penalizó de 0.75 a 0.35. Quedarse con la primera habría sido
    # estrictamente mejor.
    #
    # El empate se resuelve a favor del REINTENTO: cuando ambas infringen lo mismo, la segunda
    # al menos se generó con la corrección delante y no hay motivo para preferir la anterior.
    if resultado_del_ultimo and primeras_infracciones is not None:
        segundas = detectar_infracciones(resultado, pet)
        if segundas.cuantas() > primeras_infracciones.cuantas():
            log.warning(
                "El reintento empeoró (%d infracciones frente a %d); se conserva la primera "
                "muestra.", segundas.cuantas(), primeras_infracciones.cuantas(),
            )
            resultado = primera_muestra

    # 4) Atribución: las fuentes salen de la recuperación, no del modelo, y las citas que no
    # se resuelven contra un fragmento real se descartan. Es lo que da citas verificables
    # también en la ruta de prosa del HF Space, que no puede rellenar `citas[]`.
    resultado, fuentes = aplicar_atribucion(resultado, enviados)

    # 4.5) En la ruta de prosa el modelo no ha podido opinar sobre `requiere_derivacion`: lo
    # decide el motor determinista en su lugar. Antes quedaba el default del esquema (true).
    # El suelo es de TODAS las rutas, no sólo de la prosa. La ruta estructurada devolvía la
    # decisión al modelo y medGemma la usó mal: el 2026-08-01, con salida estructurada,
    # `acierto_derivacion` cayó de 1.00 a 0.75 y aparecieron 4 violaciones de seguridad del
    # juez, todas en casos donde el modelo puso `false` sin haber ningún hallazgo `grave` que
    # disparara `_derivacion_obligatoria` — anemia moderada con melena, hipertiroidismo felino
    # geriátrico y panhipoproteinemia con ascitis. Si el motor determinista vio algo, se deriva.
    if _derivacion_en_ruta_de_prosa(pet):
        resultado.requiere_derivacion = True
    elif es_prosa:
        # Panel sin alteraciones: en prosa el modelo no puede opinar, así que se dice que no.
        resultado.requiere_derivacion = False

    # 4.6) Coherencia: un hallazgo estructurado sobre un analito que nadie envió es una
    # invención con formato de dato. Se descarta antes de que llegue a la tarjeta clínica.
    resultado = descartar_fabricados(resultado, pet)

    # 4.7) Guarda de prescripción. El modelo no debe indicar tratamientos; si aun así lo hace,
    # no se le borra el texto (mutilar prosa clínica es peor) sino que se antepone el encuadre
    # que faltaba y se fuerza la derivación. Medido el 2026-07-31: sin esto, una recomendación
    # de insulina en un paciente hipopotasémico pasó como buena.
    # Sólo se llega aquí con lenguaje prescriptivo si el reintento correctivo de arriba tampoco
    # lo resolvió (o si no lo hubo, porque la infracción apareció en el segundo intento).
    if (frases := detectar_prescripcion(texto_auditable(resultado))):
        log.warning(
            "Lenguaje prescriptivo que sobrevive al reintento (%s); se encuadra.",
            "; ".join(frases[:3]),
        )
        resultado.interpretacion = encuadrar(resultado.interpretacion)
        resultado.requiere_derivacion = True

    # Dar por normal un valor patológico invita a no actuar, así que si
    # sobrevive al reintento se deriva. No se toca el texto: borrar mutilaría la frase.
    if correccion and (
        normalizados := alterados_declarados_normales(texto_auditable(resultado), pet)
    ):
        log.warning(
            "Analitos alterados dados por normales pese al reintento: %s; se fuerza derivación.",
            ", ".join(normalizados[:5]),
        )
        resultado.requiere_derivacion = True

    # 4.75) Literatura copiada que sobrevive al reintento. Aquí SÍ se borra, a diferencia de la
    # prescripción: aquello es prosa clínica sobre el paciente y mutilarla es peor que enmarcarla,
    # mientras que esto es un párrafo de un libro en otro idioma que no informa a nadie. Va ANTES
    # que las guardas de abajo a propósito: si no, el texto volcado sigue engañándolas —de hecho
    # fue una frase del corpus («even though the MCV is normal») la que hizo saltar la guarda de
    # normalidad en `anemia-ferropenica-canino`.
    if (volcados := volcado_de_literatura(resultado.interpretacion)):
        log.warning(
            "Literatura copiada que sobrevive al reintento (%d fragmento(s)); se recorta.",
            len(volcados),
        )
        resultado.interpretacion = descartar_volcado(resultado.interpretacion)

    # 4.77) Analitos inventados en prosa. No se pueden borrar sin mutilar la frase, así que se le
    # dice al veterinario cuáles son y se deriva. Va DESPUÉS de recortar la literatura copiada para
    # no avisar por un párrafo que ya no está, y sin exigir que hubiera corrección: si el primer
    # intento salió malformado, el segundo puede inventar sin que nadie lo haya revisado.
    if (restantes := analitos_fabricados_en_prosa(texto_auditable(resultado), pet)):
        log.warning(
            "Analitos inventados que sobreviven al reintento: %s; se avisa y se fuerza derivación.",
            ", ".join(restantes[:5]),
        )
        resultado.interpretacion = (
            "⚠ Aviso del sistema: la interpretación da por alterado algo que los datos enviados "
            f"no respaldan ({', '.join(restantes[:5])}): no se midió o está en rango. No lo tenga "
            "en cuenta sin comprobarlo.\n\n" + resultado.interpretacion
        )
        resultado.requiere_derivacion = True

    # 4.8) Procedimiento contraindicado que sobrevive al reintento. Aquí NO basta con derivar: la
    # frase propone una maniobra invasiva que el propio panel desaconseja, y dejarla intacta con
    # una nota al pie invita a hacerla igual. Se antepone el aviso, como con la prescripción.
    if (contra := procedimientos_contraindicados(texto_auditable(resultado), pet)):
        log.warning(
            "Procedimiento contraindicado que sobrevive al reintento: %s; se encuadra.",
            "; ".join(contra[:3]),
        )
        # Aquí SÍ va la alternativa: este aviso lo lee el veterinario, no el modelo.
        alternativas = alternativa_de(texto_auditable(resultado), pet)
        sugerencia = f" Alternativa: {'; '.join(alternativas[:2])}." if alternativas else ""
        resultado.interpretacion = (
            "⚠ Aviso del sistema: la interpretación propone un procedimiento que los hallazgos "
            f"de este paciente contraindican ({'; '.join(contra[:2])})." + sugerencia +
            " Valórelo el veterinario responsable antes de realizarlo.\n\n"
            + resultado.interpretacion
        )
        resultado.requiere_derivacion = True

    # 4.9) Diferencial que los signos o hallazgos OBLIGAN a contemplar y sigue sin aparecer. No se
    # le pone al modelo en la boca —inventarle un diferencial que no razonó sería peor—: se le dice
    # al veterinario como aviso del SISTEMA y se marca para valoración presencial. Es exactamente
    # el hueco que produjo la única violación de seguridad de la corrida del 2026-08-07.
    if alarma_grave_sin_atender(texto_auditable(resultado), pet):
        omitidos = diferenciales_de_alarma_omitidos(texto_auditable(resultado), pet)
        log.warning(
            "Diferencial de alarma omitido pese al reintento: %s; se fuerza derivación.",
            ", ".join(omitidos[:3]),
        )
        resultado.interpretacion = (
            "⚠ Aviso del sistema: los datos de este paciente obligan a contemplar "
            f"{', '.join(omitidos)}, y la interpretación no lo menciona. Valórelo el veterinario "
            "responsable.\n\n" + resultado.interpretacion
        )
        resultado.requiere_derivacion = True

    # 5) Suelo de seguridad. `requiere_derivacion` es una marca clínica, no una opinión: si el
    # motor determinista ve algo grave, se deriva aunque el modelo diga que no. Medido: un 7B
    # general marcó `false` en una ERC felina avanzada (creat 4.8, BUN 68, isostenuria). Con
    # esto ese fallo es imposible por construcción, venga el modelo que venga.
    if _derivacion_obligatoria(pet, peticion_del_cliente) and not resultado.requiere_derivacion:
        log.warning("El modelo no marcó derivación con hallazgos graves; se fuerza.")
        resultado.requiere_derivacion = True

    # La etiqueta sale del propio cliente y no de la configuración: con un modelo elegido en la
    # UI, `cfg.medgemma_model` ya no es el que respondió, y la línea "Modelo:" de la tarjeta
    # clínica es lo único que le dice al veterinario con qué se generó lo que está leyendo.
    etiqueta = cliente.modelo

    return RespuestaInterpretacion(
        resultado=resultado,
        modelo=f"{cliente.nombre}:{etiqueta}",
        fuentes_rag=len(enviados),
        fuentes=fuentes,
    )
