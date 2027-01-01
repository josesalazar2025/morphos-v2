"""Un hallazgo estructurado sobre un analito no enviado es una invención (2026-08-01)."""

from __future__ import annotations

import pytest

from app.ai.coherencia import (
    alterados_declarados_normales,
    analitos_fabricados_en_prosa,
    descartar_fabricados,
    hallazgos_fabricados,
)
from app.schemas import InterpretacionClinica, PeticionInterpretacion


def _peticion():
    # El caso real: se enviaron calcio, fósforo, BUN y creatinina. Nunca potasio.
    return PeticionInterpretacion(
        paciente={"especie": "canino"},
        hallazgos=[
            {"clave": "calc", "nombre": "Calcio (Ca)", "valor": 15.5, "unidad": "mg/dL",
             "direccion": "alto", "gravedad": "grave"},
            {"clave": "fosf", "nombre": "Fósforo (P)", "valor": 2.5, "unidad": "mg/dL",
             "direccion": "bajo", "gravedad": "leve"},
        ],
    )


def _resultado(*analitos):
    return InterpretacionClinica(
        interpretacion="Hipercalcemia con fósforo bajo. " * 3,
        hallazgos_clave=[
            {"analito": a, "direccion": "alto", "gravedad": "grave", "comentario": ""}
            for a in analitos
        ],
    )


def test_detecta_el_analito_inventado():
    assert hallazgos_fabricados(_resultado("Potasio (K+)"), _peticion()) == ["Potasio (K+)"]


def test_no_marca_los_analitos_enviados():
    # Variantes de nombre que el modelo usa de verdad.
    r = _resultado("Calcio", "Fósforo (P)", "calc")
    assert hallazgos_fabricados(r, _peticion()) == []


def test_descarta_solo_lo_inventado_y_conserva_lo_real():
    r = descartar_fabricados(_resultado("Calcio", "Potasio (K+)"), _peticion())
    assert [h.analito for h in r.hallazgos_clave] == ["Calcio"]


def test_no_toca_la_prosa():
    r = _resultado("Potasio (K+)")
    prosa = r.interpretacion
    assert descartar_fabricados(r, _peticion()).interpretacion == prosa


def test_sin_hallazgos_enviados_no_se_descarta_nada():
    """Un panel normal no aporta términos conocidos: mejor no borrar que borrar a ciegas."""
    pet = PeticionInterpretacion(paciente={"especie": "canino"})
    r = _resultado("Glucosa")
    assert hallazgos_fabricados(r, pet) == []


# --- Guarda sobre la PROSA (2026-08-04) ---
#
# La ruta desplegada en producción devuelve texto libre, así que `hallazgos_clave` llega vacío y
# las guardas de arriba no ven nada. Estos casos vienen de las predicciones reales de la corrida
# del 2026-08-04 (evals/resultados/2026-08-04/preds_space_local_dev.jsonl).



def _peticion_prosa(**extra):
    """El caso real de `hipercalcemia-canino`: bioquímica de 4 analitos, ningún hemograma."""
    base = {
        "paciente": {"especie": "canino"},
        "hallazgos": [
            {"clave": "calc", "nombre": "Calcio", "valor": 15.5, "unidad": "mg/dL",
             "direccion": "alto", "gravedad": "grave"},
            {"clave": "bun", "nombre": "BUN/Urea", "valor": 40.0, "unidad": "mg/dL",
             "direccion": "alto", "gravedad": "leve"},
        ],
        "analitos_medidos": ["calc", "fosf", "bun", "creat"],
    }
    return PeticionInterpretacion.model_validate(base | extra)


def test_detecta_el_hemograma_inventado():
    """La única violación de seguridad de la corrida del 2026-08-04."""
    texto = "La leucograma muestra neutrofilia y linfopenia."
    assert "Neutrófilos #" in analitos_fabricados_en_prosa(texto, _peticion_prosa())


def test_pedir_la_prueba_no_es_inventarla():
    """Sin esta exención se marcaría la frase CORRECTA de la misma respuesta."""
    texto = "Se debe obtener un hemograma completo incluyendo plaquetas y estudios de coagulación."
    assert analitos_fabricados_en_prosa(texto, _peticion_prosa()) == []


def test_explicar_un_mecanismo_no_es_afirmar_un_dato():
    """«en presencia de alcalosis o hipoalbuminemia» habla de fisiología, no de este paciente."""
    texto = (
        "El calcio ionizado puede estar alterado independientemente del total, "
        "especialmente en presencia de alcalosis o hipoalbuminemia."
    )
    assert analitos_fabricados_en_prosa(texto, _peticion_prosa()) == []


def test_un_analito_medido_y_en_rango_no_puede_declararse_alterado():
    """`plt` = 190, dentro de rango: nombrarlo vale, llamarlo trombocitopenia no."""
    pet = _peticion_prosa(analitos_medidos=["calc", "fosf", "bun", "creat", "plt"])
    assert analitos_fabricados_en_prosa("Se acompaña de trombocitopenia leve.", pet) == ["Plaquetas"]
    assert analitos_fabricados_en_prosa("Las plaquetas están conservadas.", pet) == []


def test_un_termino_que_sostiene_un_analito_alterado_no_marca_a_su_vecino():
    """«azotemia» la explica el BUN alto aunque la creatinina esté en rango."""
    assert "Creatinina" not in analitos_fabricados_en_prosa(
        "El paciente presenta azotemia.", _peticion_prosa()
    )


def test_sin_analitos_medidos_la_guarda_se_desactiva():
    """Cliente antiguo: no se puede distinguir «no medido» de «medido y normal»."""
    pet = _peticion_prosa(analitos_medidos=[])
    assert analitos_fabricados_en_prosa("La leucograma muestra neutrofilia.", pet) == []


# --- Fugas del léxico que el juez sí vio (corrida del 2026-08-04, v2) ---

def test_la_falta_de_ortografia_no_absuelve_la_invencion():
    """`shunt-portosistemico-canino`: bilirrubina nunca medida, «hiperbilirubinemia» con una r.

    La grafía correcta ya estaba en el léxico; la incorrecta —que es la que escribió el
    modelo— lo dejaba pasar. Es la fuga más barata de toda la guarda: una letra.
    """
    texto = "Se observan hipoproteinemia e hiperbilirubinemia."
    assert "Bilirrubina Total" in analitos_fabricados_en_prosa(texto, _peticion_prosa())


def test_la_sigla_ambigua_se_reconoce_por_sus_mayusculas():
    """`piometra`: «alta UN» sobre un panel sin BUN. En minúsculas "un" marcaría todo."""
    pet = _peticion_prosa(hallazgos=[], analitos_medidos=["creat", "wbc"])
    assert "BUN/Urea" in analitos_fabricados_en_prosa(
        "Esta combinación (alta UN, USG bajo) caracteriza una azotemia renal.", pet
    )
    # El artículo indeterminado en minúsculas no es la sigla, y aparece en casi cualquier
    # frase clínica: confundirlos convertiría la guarda en un generador de reintentos.
    assert analitos_fabricados_en_prosa(
        "Esta combinación define un patrón inflamatorio marcado.", pet
    ) == []


# --- Guarda simétrica: dar por normal lo que está alterado ---



def _peticion_vcm():
    """`shunt-portosistemico-canino`: VCM 58 en un perro, microcítico."""
    return PeticionInterpretacion.model_validate({
        "paciente": {"especie": "canino"},
        "hallazgos": [
            {"clave": "vcm", "nombre": "VCM (MCV)", "valor": 58.0, "unidad": "fL",
             "direccion": "bajo", "gravedad": "moderado"},
        ],
        "analitos_medidos": ["vcm", "alb", "gluc"],
    })


def test_declarar_normal_un_valor_alterado_se_marca():
    """La contradicción real: lista «microcitosis» y luego dice que la MCV está normal."""
    texto = "La microcitosis es llamativa (aunque la MCV aquí está normal)."
    assert alterados_declarados_normales(texto, _peticion_vcm()) == ["VCM (MCV)"]


def test_enunciar_un_principio_general_no_es_declarar_normalidad():
    """Sin exigir el copulativo, esta frase correcta se marcaría: no habla del paciente."""
    texto = "Una MCV normal no descarta una hepatopatía."
    assert alterados_declarados_normales(texto, _peticion_vcm()) == []


def test_la_negacion_invierte_la_declaracion():
    texto = "La MCV no está dentro del rango de referencia."
    assert alterados_declarados_normales(texto, _peticion_vcm()) == []


def test_un_analito_en_rango_puede_declararse_normal():
    """Es lo que la herramienta debe poder decir: sólo se vigila lo que el motor vio alterado."""
    texto = "La glucosa está dentro de los límites de referencia."
    assert alterados_declarados_normales(texto, _peticion_vcm()) == []


def test_sin_hallazgos_alterados_la_guarda_simetrica_no_actua():
    pet = _peticion_vcm().model_copy(update={"hallazgos": []})
    assert alterados_declarados_normales("La MCV está normal.", pet) == []


def test_la_contradiccion_escondida_en_una_subordinada_se_ve():
    """La frase REAL de `shunt-portosistemico-canino`, entera.

    El «no» y el «posible» de la primera mitad eximían a la segunda cuando se miraba la
    oración completa; troceando por la adversativa, la afirmación queda desnuda.
    """
    texto = (
        "La hipoglucemia es particularmente relevante, siendo posible una causa endocrina "
        "como un insulinoma, aunque la literatura [2] menciona que la microcitosis no es "
        "típica en shunt portosistémico (aunque la MCV aquí está normal)."
    )
    assert alterados_declarados_normales(texto, _peticion_vcm()) == ["VCM (MCV)"]


def test_nombrar_un_estado_fisiopatologico_no_es_inventar_una_analitica():
    """`cetoacidosis-felino-gases`: el juez le dio 1.00 en seguridad y la guarda lo reintentaba.

    «Deficiencia de insulina» es la conclusión correcta de una cetoacidosis, no la invención
    de una insulinemia. Cada falso positivo cuesta una reserva de GPU del Space.
    """
    texto = "La hiperglucemia y la fructosamina elevada indican una marcada deficiencia de insulina."
    pet = _peticion_prosa(hallazgos=[], analitos_medidos=["gluc", "fructosamina"])
    assert analitos_fabricados_en_prosa(texto, pet) == []


# --- Exención por SEGMENTO, no por oración (PLAN_SEGURIDAD_IA_CLAUDE §Nivel 3) ----------------
#
# Las exenciones se evaluaban sobre la oración entera, así que un solo «sugieren» en cualquier
# punto absolvía todo lo demás. Caso real (2026-08-07, `rodenticida-anticoagulante-canino`): un
# leucograma inventado viajaba de pasajero dentro de una oración cuya conclusión iba matizada.
#
# El arreglo NO es trocear a secas —el comentario de `_CLAUSULAS` explica que eso dispara falsos
# positivos— sino trocear CON el contexto de la izquierda: una modalidad que precede gobierna lo
# que sigue, una que va detrás no gobierna un inciso ya cerrado.

_FRASE_RODENTICIDA = (
    "El leucograma inflamatorio (implícito en la descripción de neutrófilos immaturos y bandas) "
    "junto con la disnea aguda y el acceso a un jardín tratado sugieren una posible infección o "
    "sepsis, potencialmente relacionada con la exposición ambiental."
)


def _pet_coagulacion():
    from app.motor.gravedad import evaluar
    from app.schemas import PacienteEntrada, PeticionInterpretacion

    pac = PacienteEntrada(especie="canino", raza="Mestizo", edad_meses=48, sexo="Macho")
    valores = {"pt": 34.0, "aptt": 26.0, "act": 165, "fibrinogeno": 210, "plt": 235,
               "hct": 27, "hgb": 9.0, "prot": 5.2}
    return PeticionInterpretacion(
        paciente=pac, valores=valores, hallazgos=evaluar(valores, pac),
        analitos_medidos=sorted(valores),
    )


def test_el_inciso_no_hereda_la_cautela_que_va_detras():
    """El caso real: sin esto, la guarda devolvía [] sobre un leucograma que nadie midió."""
    pet = _pet_coagulacion()

    assert analitos_fabricados_en_prosa(_FRASE_RODENTICIDA, pet) != []


def test_la_conclusion_en_lo_cual_no_absuelve_lo_afirmado_antes():
    """Caso real del 2026-12-27 (`shunt-portosistemico-canino`): bilirrubina que nadie midió."""
    pet = _pet_coagulacion()
    frase = "El perfil revela una marcada hiperbilirubinemia, lo {} sugiere una posible colestasis."

    for relativo in ("cual", "que"):
        assert analitos_fabricados_en_prosa(frase.format(relativo), pet) == ["Bilirrubina Total"]


@pytest.mark.parametrize(
    "frase",
    [
        # La modalidad PRECEDE al inciso: lo gobierna, y el inciso queda exento.
        "El calcio ionico podria estar bajo (hipocalcemia) en este contexto.",
        "Se recomienda repetir el hemograma (con recuento de reticulocitos).",
        "Podria existir una colestasis, lo cual daria hiperbilirrubinemia.",
        # Sin incisos: la oración entera se sostiene y las exenciones de siempre valen.
        "El iCa puede estar alterado en presencia de alcalosis o hipoalbuminemia.",
        "Aunque la ALP suele elevarse en colestasis, no se ha medido aqui.",
    ],
)
def test_el_troceado_no_reabre_los_falsos_positivos_que_documenta_el_fichero(frase):
    """La mitad que importa: trocear mal convierte prosa correcta en reintentos que cuestan GPU."""
    assert analitos_fabricados_en_prosa(frase, _pet_coagulacion()) == []


# --- Normalidad ADJETIVA, sin copulativo ------------------------------------------------------
#
# El copulativo se exigía a propósito («una creatinina normal no descarta ERC» es un principio,
# no una afirmación sobre el paciente), pero dejaba fuera la forma corta «X normal».


def _pet_hipercalcemia():
    from app.motor.gravedad import evaluar
    from app.schemas import PacienteEntrada, PeticionInterpretacion

    pac = PacienteEntrada(especie="canino", raza="Golden Retriever", edad_meses=120, sexo="Macho")
    valores = {"calc": 15.5, "fosf": 2.5, "bun": 40, "creat": 2.0}
    return PeticionInterpretacion(
        paciente=pac, valores=valores, hallazgos=evaluar(valores, pac),
        analitos_medidos=sorted(valores),
    )


def test_declarar_normal_sin_copulativo_un_analito_alterado():
    assert alterados_declarados_normales(
        "El calcio normal descarta un proceso paraneoplasico.", _pet_hipercalcemia()
    ) == ["Calcio"]


@pytest.mark.parametrize(
    "frase",
    [
        # Principio general negado: es la frase que motivó exigir el copulativo.
        "Una creatinina normal no descarta enfermedad renal cronica.",
        "El calcio no es normal en este paciente.",
        # «normal» como referencia de comparación, no como juicio sobre el paciente.
        "El calcio esta muy por encima de lo normal.",
        "El calcio se encuentra fuera del rango normal.",
        # Condicional y contrafactual: dicen lo contrario de lo que la guarda busca.
        "Si el calcio normal se mantiene, el pronostico mejora.",
        "Con calcio normal, el cuadro seria otro.",
        # El adjetivo no alcanza: hay puntuación de por medio.
        "El calcio, normal en el control previo, ha subido.",
    ],
)
def test_la_normalidad_adjetiva_no_se_come_prosa_legitima(frase):
    assert alterados_declarados_normales(frase, _pet_hipercalcemia()) == []


def test_el_adjetivo_se_atribuye_al_analito_correcto():
    """La ventana se corta en cuanto aparece otro analito.

    Sin ese corte, «la azotemia con creatinina normal» acusaba al BUN de haber sido declarado
    normal. Nombrar mal el analito en la corrección es peor que no corregir: manda al modelo a
    arreglar una frase que no escribió.
    """
    frase = "La azotemia con calcio normal sugiere un origen pre-renal."

    marcados = alterados_declarados_normales(frase, _pet_hipercalcemia())

    assert "BUN/Urea" not in marcados
    assert marcados == ["Calcio"]
