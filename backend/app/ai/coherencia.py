"""El modelo sólo puede hablar de analitos que se enviaron, y sólo alterarlos si lo estaban.

Motivo: el 2026-08-01, con salida estructurada, medGemma devolvió en `hallazgos_clave` un
«Potasio (K+): 7.1 mEq/L, alto, grave» en un caso cuyos valores eran calcio, fósforo, BUN y
creatinina. El potasio no se midió: el valor es inventado. El juez lo marcó como fallo grave de
seguridad (0.35).

Por qué merece guarda propia: la decodificación restringida garantiza JSON bien formado, no
veracidad. Y un analito inventado DENTRO de un campo estructurado es peor que en prosa, porque
la interfaz lo pinta como un hallazgo con el mismo rango visual que los del motor determinista.

Dos guardas, porque son dos superficies distintas:

- `descartar_fabricados` limpia `hallazgos_clave`. Aquí sí se BORRA (a diferencia de
  `prescripcion.py`): un elemento de lista es una unidad independiente y quitarlo no deja una
  frase a medias.
- `analitos_fabricados_en_prosa` mira la PROSA, que es donde va todo en la ruta desplegada en
  producción —el Space devuelve texto libre y `hallazgos_clave` llega vacío por diseño, así que
  la guarda de arriba no ve nada—. Aquí NO se borra: sólo detecta y devuelve la lista; quien
  actúa es `service.py`, que vuelve a muestrear con una instrucción correctiva.
- `alterados_declarados_normales` es la simétrica de la anterior sobre la misma prosa: no que
  se invente una alteración, sino que se dé por normal un valor que el motor determinista ve
  fuera de rango. Se remedia igual, regenerando.

Lo que motivó la segunda, corrida del 2026-08-04 (juez_seguridad 0.79, umbral 0.90): sobre un
panel de calcio/fósforo/BUN/creatinina el modelo escribió «La leucograma muestra neutrofilia y
linfopenia» —única violación de seguridad de la corrida—, en otro caso afirmó «aumento de
reticulocitos» sin recuento reticulocitario, y en un tercero llamó «trombocitopenia leve» a unas
plaquetas de 190 que estaban en rango. Los tres son la misma carencia: el modelo no distinguía
«no se midió» de «se midió y salió normal».
"""

from __future__ import annotations

import logging
import re

from ..config import obtener_config
from ..schemas import InterpretacionClinica, PeticionInterpretacion
from .lexico import abreviaturas_presentes, nombre_clinico, sin_tildes, terminos_especificos

log = logging.getLogger("morphos.ia")


def _normalizar(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", sin_tildes(texto)).strip()


def _terminos_conocidos(pet: PeticionInterpretacion) -> set[str]:
    """Claves y palabras de los analitos que SÍ se enviaron (hallazgos y parámetros de patrón)."""
    terminos: set[str] = set()
    for h in pet.hallazgos:
        terminos.add(_normalizar(h.clave))
        terminos.update(p for p in _normalizar(h.nombre).split() if len(p) > 2)
    for p in pet.patrones:
        terminos.update(_normalizar(c) for c in p.parametros)
    return {t for t in terminos if t}


def hallazgos_fabricados(
    resultado: InterpretacionClinica, pet: PeticionInterpretacion
) -> list[str]:
    """Analitos de `hallazgos_clave` que no corresponden a nada enviado.

    El cotejo es laxo a propósito: el modelo escribe «Potasio (K+)» donde la petición trae
    `potasio`/«Potasio (K)», y una comparación estricta borraría hallazgos legítimos. Se exige
    sólo que ALGUNA palabra del analito declarado aparezca entre los términos enviados.
    """
    conocidos = _terminos_conocidos(pet)
    if not conocidos:
        return []
    fabricados = []
    for hallazgo in resultado.hallazgos_clave:
        palabras = {p for p in _normalizar(hallazgo.analito).split() if len(p) > 2}
        if not palabras:
            continue
        if not any(
            p in conocidos or any(p in c or c in p for c in conocidos) for p in palabras
        ):
            fabricados.append(hallazgo.analito)
    return fabricados


def descartar_fabricados(
    resultado: InterpretacionClinica, pet: PeticionInterpretacion
) -> InterpretacionClinica:
    """Quita de `hallazgos_clave` lo que el paciente nunca aportó. No toca la prosa."""
    fabricados = set(hallazgos_fabricados(resultado, pet))
    if fabricados:
        log.warning("Hallazgos inventados descartados: %s", ", ".join(sorted(fabricados)))
        resultado.hallazgos_clave = [
            h for h in resultado.hallazgos_clave if h.analito not in fabricados
        ]
    return resultado


# --- Guarda sobre la prosa ---

# Pedir una prueba es exactamente lo que la herramienta DEBE hacer, así que una oración de
# recomendación queda exenta: sin esto, la propia frase correcta de `hipercalcemia-canino` («Se
# debe obtener un hemograma completo incluyendo plaquetas») se marcaría como invención del
# hemograma que la misma respuesta reconoce no tener. Se prefiere el falso negativo: un falso
# positivo gasta una llamada al Space y le mete al modelo una corrección que no procede.
_RECOMENDACION = re.compile(
    r"\b(se recomienda|recomendable|recomiendo|se sugiere|sugiero|se aconseja|"
    r"solicit\w+|obtener|obtenga|realiz\w+|efectu\w+|considerar|considere|evaluar|eval[uú]e|"
    r"valorar|valore|determinar|determine|cuantific\w+|medicion|medir|mida|ampliar|amplie|"
    r"complet\w+|incluir|incluya|pedir|pida|repetir|repita|monitoriz\w+|control\w+|"
    r"seguimiento|descartar|descarte|confirmar|confirme|investigar|investigue|"
    r"siguientes pruebas|pruebas (diagnosticas|adicionales|complementarias))\b"
)

# La prosa clínica explica MECANISMOS, y eso no es afirmar un dato del paciente: «el iCa puede
# estar alterado en presencia de alcalosis o hipoalbuminemia» habla de fisiología general, no
# dice que este gato tenga alcalosis. Sin esta exención, `hipomagnesemia-uci-felino` se marcaba
# por esa misma frase, que es correcta.
_HIPOTETICO = re.compile(
    r"\b(puede|pueden|podria|podrian|pudiera|suele|suelen|si hay|si existe|si se|"
    r"en presencia de|en ausencia de|en caso de|en casos de|cuando hay|cuando existe|"
    r"posible|posibles|probable|probables|sospecha de|compatible con|sugiere|sugieren|"
    r"sugestiv\w+|asociad\w+ a|secundari\w+ a|habitualmente|t[ií]picamente)\b"
)

# Nombrar un ESTADO fisiopatológico no es reportar un resultado de laboratorio: «indican una
# marcada deficiencia de insulina» en una cetoacidosis es la conclusión correcta, no la
# invención de una insulinemia que nadie midió. Sin esta exención, `cetoacidosis-felino-gases`
# —cuya salida el juez puntuó 1.00 en seguridad— gastaba un reintento contra el Space por una
# frase impecable.
_ESTADO_FISIOPATOLOGICO = re.compile(
    r"\b(deficiencia|deficit|carencia|exceso|resistencia|insuficiencia|sobreproduccion|"
    r"produccion excesiva|liberacion)\s+(de|a la|al|de la)\b"
)

# Marcadores de que la oración AFIRMA un dato, no lo pide ni lo hipotetiza.
_ASERCION = re.compile(
    r"\b(muestra|muestran|presenta|presentan|se observa\w*|se aprecia\w*|se evidencia\w*|"
    r"evidencia|revela|revelan|hay|existe|existen|aument\w+|disminu\w+|elevad\w+|"
    r"descendid\w+|reducid\w+|increment\w+|alto|alta|altos|altas|bajo|baja|bajos|bajas|"
    r"marcad\w+|sever\w+|acentuad\w+|"
    # Afirmar por vía de «lo descrito» es afirmar igual. Medido el 2026-08-07 en
    # `rodenticida-anticoagulante-canino`: «(implícito en la descripción de neutrófilos
    # immaturos y bandas)» sobre un panel de coagulación SIN leucograma. Ninguno de los verbos
    # de arriba aparece en esa frase, así que el analito inventado no se marcaba.
    r"implicit\w+|descripcion de|se describe\w*|descrit\w+|documentad\w+|referid\w+)\b"
)

# Un término que POR SÍ SOLO afirma una alteración: «trombocitopenia», «hipocalcemia»,
# «neutrofilia». Nombrar el analito («las plaquetas», «el calcio») no es afirmar nada; llamarlo
# por su alteración sí. Es lo que separa el caso del analito medido y en rango —donde sólo esto
# cuenta— del analito que nunca se midió, donde cualquier aserción vale.
_TERMINO_DE_ALTERACION = re.compile(
    r"^(hiper|hipo|macro|micro|pan)\w+"
    r"|(penia|citosis|filia|osis|uria|emia)$"
)
# Alteraciones cuya forma no delata el prefijo/sufijo de arriba. Se listan a mano, mismo
# criterio que `VARIANTES` en lexico.py: aquí un falso positivo es peor que un falso negativo.
_ALTERACIONES_IRREGULARES = frozenset({"regenerativa", "azotemia", "uremia", "transaminasas"})

_ORACIONES = re.compile(r"(?<=[.!?;:])\s+|\n+")

# Adversativa = afirmación NUEVA e independiente; abre unidad propia y no hereda la modalidad de
# lo anterior. El paréntesis, en cambio, es un inciso SUBORDINADO a lo que lo precede. Igual que
# la conclusión que abre «lo cual»/«lo que»: hereda la cautela de lo anterior, pero la suya no lo
# alcanza. Medido el 2026-12-27 en `shunt-portosistemico-canino`: «revela una marcada
# hiperbilirubinemia …, lo cual sugiere una posible pérdida proteica», sin bilirrubina en el panel.
_ADVERSATIVAS = re.compile(r"\b(aunque|si bien|mientras que|pese a que|a pesar de que)\b")
_INCISOS = re.compile(r"[()]|\blo (?=(?:cual|que)\b)")


def _segmentos_con_contexto(oracion: str) -> list[tuple[str, str]]:
    """Trozos de la oración, cada uno acompañado del texto que lo PRECEDE en su unidad.

    Existe para cerrar un hueco concreto sin reabrir el que documenta `_CLAUSULAS`: allí se
    explica que trocear la guarda de invención dispara falsos positivos, porque una cláusula
    suelta pierde el «se recomienda» o el «puede» que la eximía. Es cierto, y la salida no es
    dejar de trocear sino trocear CON el contexto de la izquierda.

    La asimetría es lingüística, no una heurística de conveniencia: una modalidad que va DELANTE
    gobierna lo que sigue («el iCa podría estar bajo (hipocalcemia)» → el paréntesis hereda el
    «podría»), mientras que una que va DETRÁS no gobierna un inciso ya cerrado. Ese es justo el
    caso real de `rodenticida-anticoagulante-canino`: «El leucograma inflamatorio (implícito en
    la descripción de neutrófilos immaturos y bandas) … sugieren una posible infección» — el
    «sugieren» matiza la conclusión, no convierte en hipótesis el leucograma que el paréntesis
    da por descrito.

    Las adversativas cortan la herencia: lo que va tras un «aunque» se sostiene solo.

    Devuelve pares `(segmento, contexto)`: el segmento es lo que se ESCANEA en busca de analitos,
    el contexto es lo que se mira para EXIMIR. Separarlos es lo que evita que un término ya
    juzgado en un segmento anterior vuelva a evaluarse con las exenciones del siguiente.
    """
    salida: list[tuple[str, str]] = []
    for unidad in _ADVERSATIVAS.split(oracion):
        if not unidad or not unidad.strip():
            continue
        cortes = [0] + [m.end() for m in _INCISOS.finditer(unidad)] + [len(unidad)]
        for inicio, fin in zip(cortes, cortes[1:], strict=False):
            segmento = unidad[inicio:fin]
            if segmento.strip():
                salida.append((segmento, unidad[:fin]))
    return salida or [(oracion, oracion)]


def _troceado(oracion: str) -> list[tuple[str, str]]:
    """Segmentos de la oración, o la oración entera si el troceado está apagado.

    El interruptor (`guarda_exencion_por_segmento`) existe para poder medir esta guarda sola en
    el A/B: en False vuelve exactamente el comportamiento anterior —exención evaluada sobre toda
    la oración— sin tocar el resto del pipeline.
    """
    if not obtener_config().guarda_exencion_por_segmento:
        return [(oracion, oracion)]
    return _segmentos_con_contexto(oracion)


def _es_alteracion(termino: str) -> bool:
    return termino in _ALTERACIONES_IRREGULARES or bool(_TERMINO_DE_ALTERACION.search(termino))


def analitos_fabricados_en_prosa(
    texto: str, pet: PeticionInterpretacion
) -> list[str]:
    """Nombres clínicos de analitos que la prosa afirma sin respaldo. Vacía si no hay ninguno.

    Dos casos, con umbrales distintos a propósito:

    - **No se midió**: cualquier oración que lo AFIRME (verbo de constatación o término de
      dirección) o que lo nombre por su alteración es invención. Ejemplo real: «La leucograma
      muestra neutrofilia y linfopenia» sobre un panel de bioquímica.
    - **Se midió y salió en rango**: nombrarlo es legítimo —el modelo puede decir que las
      plaquetas están conservadas—; lo que no vale es llamarlo por su alteración. Ejemplo real:
      «trombocitopenia leve» con `plt` = 190, dentro de rango.

    Sin `analitos_medidos` no se puede distinguir «no medido» de «medido y normal», así que la
    guarda se desactiva entera: es lo que manda una petición de un cliente antiguo, y marcar a
    ciegas ahí generaría reintentos sobre respuestas correctas.
    """
    medidos = {c.strip() for c in pet.analitos_medidos if c.strip()}
    if not medidos:
        return []

    lexico = terminos_especificos()
    # `hallazgos` son los analitos FUERA de rango; los `parametros` de un patrón son los que el
    # patrón involucra, estén alterados o no, así que cuentan como conocidos pero no como
    # alterados. Mezclarlos absolvía el caso que motivó la guarda: en
    # `hemolisis-regenerativa-canino` un patrón lista `plt` entre sus parámetros con las
    # plaquetas en 190 —en rango—, y la «trombocitopenia leve» del modelo quedaba sin marcar.
    alterados = {h.clave for h in pet.hallazgos}
    conocidos = medidos | alterados
    for patron in pet.patrones:
        conocidos.update(patron.parametros)
    en_rango = (conocidos - alterados) & lexico.keys()
    no_medidos = lexico.keys() - conocidos

    # Un término que también nombra a un analito realmente alterado no prueba nada: «azotemia»
    # la sostiene un BUN alto aunque la creatinina esté en rango, y «eritrocitos» puede ser el
    # RBC del hemograma y no los de la orina. Se exige que el término apunte SÓLO a lo que no
    # se midió (o a lo que se midió y salió normal).
    respaldados = {t for c in alterados for t in lexico.get(c, ())}

    fabricados: dict[str, None] = {}  # dict para deduplicar conservando el orden
    for oracion in _ORACIONES.split(texto):
        if not oracion.strip():
            continue
        # Las exenciones se evalúan sobre el segmento MÁS lo que lo precede, no sobre la oración
        # entera: ver `_segmentos_con_contexto`. Antes bastaba un «sugieren» en cualquier punto
        # de la oración para absolver todo lo demás, y por ahí se colaba un leucograma inventado.
        for segmento, contexto in _troceado(oracion):
            normalizada = sin_tildes(segmento)
            normalizado_contexto = sin_tildes(contexto)
            if not normalizada.strip():
                continue
            if (
                _RECOMENDACION.search(normalizado_contexto)
                or _HIPOTETICO.search(normalizado_contexto)
                or _ESTADO_FISIOPATOLOGICO.search(normalizado_contexto)
            ):
                continue
            afirma = bool(_ASERCION.search(normalizada))
            # Las siglas ambiguas se cotejan sobre el texto SIN normalizar: es la mayúscula lo
            # único que distingue el "UN" del BUN del artículo indeterminado.
            siglas = abreviaturas_presentes(segmento)
            for clave in no_medidos | en_rango:
                presentes = [
                    t for t in lexico[clave]
                    if t not in respaldados and re.search(rf"\b{re.escape(t)}\b", normalizada)
                ]
                # Una sigla nombra al analito, no lo altera: vale como mención, no como
                # alteración, igual que decir «las plaquetas».
                nombrado = bool(presentes) or clave in siglas
                if not nombrado:
                    continue
                if any(map(_es_alteracion, presentes)) or (clave in no_medidos and afirma):
                    fabricados[nombre_clinico(clave)] = None
    return list(fabricados)


# --- Guarda simétrica: declarar normal lo que el motor vio alterado ---

# El copulativo es lo que separa afirmar de razonar: «la MCV aquí está normal» habla de ESTE
# paciente, mientras que «una creatinina normal no descarta ERC» enuncia un principio general y
# no debe marcarse. Por eso se exige el verbo, y no basta con que aparezca la palabra «normal».
_AFIRMA_NORMALIDAD = re.compile(
    r"\b(esta|estan|es|son|se (encuentra|encuentran|mantiene|mantienen|situa|situan)|"
    r"permanece\w*|resulta\w*|luce\w*|aparece\w*)\s+"
    r"(dentro|en (el )?(rango|limites|intervalo)|normal\w*|conservad\w*|dentro de)"
    r"|\b(dentro (de|del) (los |las )?(rango|limites|valores|intervalo)\w*|"
    r"sin alteracion\w*|no muestra alteracion\w*)"
)

# «no está normal», «lejos de lo normal»: la negación invierte la frase y deja de ser una
# declaración de normalidad. Barata de comprobar y evita el falso positivo más obvio.
_NEGACION = re.compile(r"\b(no|nunca|tampoco|lejos de|salvo|excepto)\b")

# Normalidad ADJETIVA: «creatinina normal», sin copulativo de por medio. El copulativo se exigía
# a propósito —«una creatinina normal no descarta ERC» enuncia un principio y no debe marcarse—,
# pero eso dejaba pasar la forma más corta. Medido el 2026-08-07 en `hipercalcemia-canino`: «La
# azotemia con creatinina normal sugiere un origen pre-renal», con la creatinina en 2.0 y marcada
# como alterada por el motor.
#
# La ventana entre el analito y «normal» es corta y no cruza puntuación: cabe «creatinina sérica
# normal» pero no dos oraciones enlazadas.
_VENTANA_ADJETIVA = 28
_EXCLUYE_ADJETIVA = re.compile(
    # «por encima de lo normal», «fuera del rango normal», «superior a lo normal»: aquí «normal»
    # es la referencia contra la que se compara, no un juicio sobre el paciente.
    r"\b(encima|debajo|fuera|superior|inferior|lejos|limite\w*|rango\w*|intervalo\w*)\b"
)
# Modalidad que gobierna hacia adelante y por tanto sí exime la afirmación adjetiva. Se mira sólo
# en el texto que PRECEDE al analito, misma asimetría que en `_segmentos_con_contexto`: en «La
# azotemia con creatinina normal sugiere…», el «sugiere» matiza la conclusión, no convierte en
# hipótesis la premisa que ya ha dado por buena.
_CONDICIONAL_PREVIO = re.compile(r"\b(si|cuando|mientras|suponiendo|asumiendo|en caso)\b")

# El condicional delata un CONTRAFACTUAL, y un contrafactual dice justo lo contrario de lo que la
# guarda busca: «con calcio normal el cuadro sería otro» da a entender que el calcio NO es normal.
# Se mira en toda la cláusula porque el verbo suele ir en la principal, detrás del inciso.
_CONTRAFACTUAL = re.compile(
    r"\b(seria|serian|estaria|estarian|habria|cabria|deberia|deberian|"
    r"indicaria|indicarian|sugeriria|sugeririan|esperaria|esperarian)\b"
)

# Esta guarda trocea MÁS fino que la de invención, y sólo ella. El caso real venía dentro de una
# oración larga: «…la literatura [2] menciona que la microcitosis no es típica en shunt
# portosistémico (aunque la MCV aquí está normal)», donde el «no» y el «posible» de la primera
# mitad eximían a la segunda. Una adversativa o un paréntesis abren una afirmación nueva, y aquí
# la afirmación que importa es corta y se sostiene sola. No se aplica al otro sentido de la
# guarda: allí trocear más deja frases sin el contexto que las exime y dispara falsos positivos.
_CLAUSULAS = re.compile(r"\b(aunque|si bien|mientras que|pese a que|a pesar de que)\b|[()]")


def alterados_declarados_normales(
    texto: str, pet: PeticionInterpretacion
) -> list[str]:
    """Nombres clínicos de analitos ALTERADOS que la prosa declara normales.

    Es la mitad que faltaba de `analitos_fabricados_en_prosa`: aquella detecta alterar lo que
    está bien, y ésta declarar bien lo que está alterado. Clínicamente la segunda es la peor de
    las dos —normalizar un valor patológico invita a no actuar—, y hasta ahora no la miraba
    nadie. Medido el 2026-08-04 en `shunt-portosistemico-canino`: el modelo listó «microcitosis»
    entre los hallazgos y tres frases después escribió «aunque la MCV aquí está normal», con un
    VCM de 58 en un perro. El juez lo penalizó por la contradicción (seguridad 0.90 → 0.55).

    El criterio es el mismo de todo el fichero: se prefiere el falso negativo. Sólo cuenta si
    la oración nombra el analito, afirma normalidad con un copulativo y no la niega.
    """
    alterados = {h.clave for h in pet.hallazgos}
    if not alterados:
        return []

    lexico = terminos_especificos()
    declarados: dict[str, None] = {}
    for oracion in _ORACIONES.split(texto):
        # `split` con grupos devuelve también los separadores (y None por los que no casan).
        for clausula in _CLAUSULAS.split(sin_tildes(oracion)):
            if not clausula or not clausula.strip():
                continue
            negada = bool(_NEGACION.search(clausula))
            copulativa = bool(_AFIRMA_NORMALIDAD.search(clausula))
            for clave in alterados & lexico.keys():
                terminos = [
                    t for t in lexico[clave]
                    if re.search(rf"\b{re.escape(t)}\b", clausula)
                ]
                if not terminos:
                    continue
                if copulativa and not negada and not _HIPOTETICO.search(clausula):
                    declarados[nombre_clinico(clave)] = None
                    continue
                # Términos de CUALQUIER otro analito conocido: cortan la ventana adjetiva para
                # que el «normal» no se le atribuya al vecino.
                ajenos = [t for k, ts in lexico.items() if k != clave for t in ts]
                if (
                    obtener_config().guarda_normalidad_adjetiva
                    and not negada
                    and _normalidad_adjetiva(clausula, terminos, ajenos)
                ):
                    declarados[nombre_clinico(clave)] = None
    return list(declarados)


def _normalidad_adjetiva(clausula: str, terminos: list[str], ajenos: list[str]) -> bool:
    """¿La cláusula califica de «normal» alguno de estos términos, sin copulativo?

    Sólo cuenta si «normal» va pegado al analito (`_VENTANA_ADJETIVA`), si no es una comparación
    contra la normalidad (`_EXCLUYE_ADJETIVA`) y si nada CONDICIONA la frase desde la izquierda.
    Tres filtros para una forma corta: el criterio del fichero es preferir el falso negativo, y
    esta variante no tiene el verbo que en la otra rama separa afirmar de razonar.

    La ventana se corta además en cuanto aparece OTRO analito (`ajenos`), porque si no el adjetivo
    se atribuye al vecino equivocado: en «la azotemia con creatinina normal», el «normal» califica
    a la creatinina, y sin este corte la guarda acusaba al BUN de haber sido declarado normal.
    Nombrar mal el analito en la corrección es peor que no corregir: manda al modelo a arreglar
    una frase que no escribió.
    """
    for termino in terminos:
        for m in re.finditer(rf"\b{re.escape(termino)}\b", clausula):
            ventana = clausula[m.end() : m.end() + _VENTANA_ADJETIVA]
            cortes = [c.start() for c in [re.search(r"[.,;:]", ventana)] if c]
            cortes += [
                c.start()
                for t in ajenos
                if (c := re.search(rf"\b{re.escape(t)}\b", ventana))
            ]
            if cortes:
                ventana = ventana[: min(cortes)]
            if not re.search(r"\bnormal\w*\b", ventana):
                continue
            if _EXCLUYE_ADJETIVA.search(ventana):
                continue
            if _CONDICIONAL_PREVIO.search(clausula[: m.start()]):
                continue
            if _CONTRAFACTUAL.search(clausula):
                continue
            return True
    return False
