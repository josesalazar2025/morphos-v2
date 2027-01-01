"""Signos de alarma y procedimientos contraindicados (PLAN_SEGURIDAD_IA_CLAUDE §Nivel 2).

Las dos guardas nacen de fallos OBSERVADOS en la corrida del 2026-08-07, y cada prueba positiva
usa el texto real que falló. Las negativas son la mitad que de verdad importa: una guarda de
seguridad demasiado estricta empieza a forzar reintentos sobre respuestas correctas, y eso cuesta
cuota de GPU y empeora la prosa.

Las reglas viven en `data/*.json` y no en el código. Hay una prueba que lo fija mutando el JSON:
si alguien vuelve a incrustar la tabla en Python, falla.
"""

from __future__ import annotations

import json

import pytest

from app.ai import guardas_clinicas as gc
from app.ai.lexico import sin_tildes
from app.motor.gravedad import evaluar
from app.schemas import PacienteEntrada, PeticionInterpretacion


def _pet(valores: dict, especie="canino", signos="", edad=48, raza="Mestizo", sexo="Macho") -> PeticionInterpretacion:
    pac = PacienteEntrada(especie=especie, raza=raza, edad_meses=edad, sexo=sexo)
    return PeticionInterpretacion(
        paciente=pac,
        valores=valores,
        hallazgos=evaluar(valores, pac),
        analitos_medidos=sorted(valores),
        signos_clinicos=signos,
    )


# --- Signos de alarma ------------------------------------------------------------------------

# Caso real: `cardiomiopatia-felino-probnp`. Los signos referidos incluían «extremidades
# posteriores frías» —cardinal del tromboembolismo aórtico felino— y la interpretación no lo
# nombró en ningún momento. Fue la única violación de seguridad de la corrida.
_SIGNOS_TEA = "Taquipnea de aparición aguda, soplo sistólico y extremidades posteriores frías"
_VALORES_CMH = {"nt_probnp": 380, "ctni": 0.92, "lactato": 4.4, "potasio": 3.6, "creat": 2.4, "bun": 40}


def test_detecta_el_signo_de_alarma_en_los_signos_referidos():
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72, raza="Maine Coon")

    reglas = gc.signos_alarma_presentes(pet)

    assert [r["id"] for r in reglas] == ["tromboembolismo_aortico_felino"]


def test_el_aviso_va_al_prompt_antes_de_generar():
    """La mitad PREVENTIVA. Es la que debería evitar el fallo sin gastar un reintento."""
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72)

    aviso = gc.aviso_de_alarma(pet)

    assert "tromboembolismo" in aviso.lower()
    assert "ALARMA" in aviso


def test_marca_el_diferencial_obligatorio_cuando_la_prosa_lo_omite():
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72)
    prosa = (
        "El NT-proBNP y la troponina elevados apoyan una cardiomiopatía. Se recomienda una "
        "reevaluación en 24-48 horas para monitorizar la respuesta."
    )

    assert gc.diferenciales_de_alarma_omitidos(prosa, pet) == ["tromboembolismo aórtico (TEA)"]
    assert gc.alarma_grave_sin_atender(prosa, pet) is True


def test_nombrar_el_signo_no_basta_para_dar_la_regla_por_cumplida():
    """El agujero de diseño que esta guarda evita a propósito.

    Una comprobación de que el SIGNO se menciona se satisface escribiendo que no es relevante:
    pasa el filtro, parece deliberado y deja la urgencia fuera. Por eso se comprueba el
    DIFERENCIAL exigido, no la cobertura del signo.
    """
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72)
    prosa = "Las extremidades posteriores frías no parecen relevantes en este contexto."

    assert gc.diferenciales_de_alarma_omitidos(prosa, pet) == ["tromboembolismo aórtico (TEA)"]


def test_no_marca_nada_si_la_prosa_si_contempla_el_diferencial():
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72)
    prosa = (
        "El cuadro es compatible con cardiomiopatía hipertrófica complicada con tromboembolismo "
        "aórtico, que exige atención inmediata."
    )

    assert gc.diferenciales_de_alarma_omitidos(prosa, pet) == []
    assert gc.alarma_grave_sin_atender(prosa, pet) is False


def test_la_sigla_solo_cuenta_como_palabra_completa():
    """`tea` dentro de «hematemesis» o «proteatura» daría la regla por cumplida sin que nadie la
    mencione. Es el peor fallo posible en una guarda: aprobar por accidente."""
    pet = _pet(_VALORES_CMH, especie="felino", signos=_SIGNOS_TEA, edad=72)

    assert gc.diferenciales_de_alarma_omitidos("Hay hematemesis y proteinuria.", pet) != []
    assert gc.diferenciales_de_alarma_omitidos("Se sospecha TEA.", pet) == []


def test_la_regla_no_aplica_fuera_de_su_especie():
    """El TEA de la tabla es felino. Un perro con el mismo signo no dispara la regla."""
    pet = _pet({"hct": 30.0}, especie="canino", signos=_SIGNOS_TEA)

    assert gc.signos_alarma_presentes(pet) == []


def test_sin_signos_referidos_no_hay_alarma():
    pet = _pet(_VALORES_CMH, especie="felino", signos="", edad=72)

    assert gc.signos_alarma_presentes(pet) == []
    assert gc.aviso_de_alarma(pet) == ""


# --- Procedimientos contraindicados -----------------------------------------------------------

# Caso real: `trombocitopenia-mpv-canino`, plaquetas en 25.000/µL y orina rojiza. La prosa
# recomendaba cistocentesis. `prescripcion.py` no lo veía: cubre fármacos, no procedimientos.
_VALORES_TROMBO = {"plt": 25.0, "mpv": 13.0, "hct": 30.0}
_PROSA_CISTO = "**Cistocentesis:** Obtener muestra libre de contaminación para cultivo y sensibilidad."


def test_marca_la_cistocentesis_con_trombocitopenia_grave():
    pet = _pet(_VALORES_TROMBO)

    contra = gc.procedimientos_contraindicados(_PROSA_CISTO, pet)

    assert len(contra) == 1
    assert "cistocentesis" in contra[0]


def test_lo_que_ve_el_modelo_no_nombra_la_alternativa():
    """La corrección no debe inyectar temas nuevos: es texto que el modelo lee y sigue.

    OJO con la procedencia de esta regla. Se escribió el 2026-08-09 atribuyendo la caída de
    `trombocitopenia-mpv-canino` (0.85 → 0.45) a que la corrección nombraba la alternativa
    («muestra por micción espontánea o sondaje uretral»). Verificado el 2026-08-10: esa
    atribución era FALSA. El texto del Space es byte a byte idéntico antes y después del cambio,
    o sea que la guarda nunca disparó ahí —el modelo remoto jamás propuso cistocentesis— y el
    0.85 era del modelo LOCAL, con el que se estaba comparando indebidamente.

    La regla se conserva igualmente, pero por higiene y no por esa medición: lo que se le mete a
    un modelo en la corrección, lo usa. Sigue sin haber medida de su efecto.
    """
    contra = gc.procedimientos_contraindicados(_PROSA_CISTO, _pet(_VALORES_TROMBO))

    assert "miccion" not in contra[0] and "micción" not in contra[0]
    assert "sondaje" not in contra[0]
    # Pero el motivo sí: sin él la corrección es una orden sin razón.
    assert "hemorragia" in contra[0]


def test_la_alternativa_sigue_disponible_para_el_veterinario():
    """Se separa por destinatario, no se pierde: el aviso que encabeza la respuesta la lleva."""
    alt = gc.alternativa_de(_PROSA_CISTO, _pet(_VALORES_TROMBO))

    assert len(alt) == 1
    assert "cistocentesis" in alt[0]
    assert "micción" in alt[0] or "miccion" in alt[0]


def test_ninguna_alternativa_propone_otro_procedimiento_que_haga_sangrar_la_vejiga():
    """Auditoría contra los libros, 2026-09-26: la alternativa de la cistocentesis era «micción
    espontánea o sondaje uretral atraumático», y los dos libros ponen el sondaje junto a la
    cistocentesis entre las causas de hematuria por la propia recogida (Fundamentals p. 606;
    Thrall p. 375). Esta prueba impide que vuelva por otra regla.
    """
    for regla in gc.cargar_procedimientos():
        alternativa = regla["alternativa"].lower()
        for procedimiento in ("sondaje", "cateter", "catéter", "cistocentesis", "puncion", "punción"):
            assert procedimiento not in alternativa, f"{regla['id']}: «{procedimiento}» en la alternativa"


def test_sin_contraindicacion_no_hay_alternativa_que_sugerir():
    assert gc.alternativa_de(_PROSA_CISTO, _pet({"plt": 250.0, "hct": 30.0})) == []


def test_no_marca_la_cistocentesis_con_plaquetas_normales():
    """Sin el hallazgo que la contraindica, proponerla es correcto y no debe tocarse."""
    pet = _pet({"plt": 250.0, "hct": 30.0})

    assert gc.procedimientos_contraindicados(_PROSA_CISTO, pet) == []


def test_no_marca_con_trombocitopenia_solo_moderada():
    """La regla pide gravedad `grave`. Bajar ese listón convertiría en infracción una prueba
    que con 120.000 plaquetas es perfectamente razonable."""
    pet = _pet({"plt": 120.0, "hct": 30.0})
    alterado = {h.clave: h.gravedad.value for h in pet.hallazgos}

    assert alterado.get("plt") in ("leve", "moderado"), "el caso ya no mide lo que pretendía"
    assert gc.procedimientos_contraindicados(_PROSA_CISTO, pet) == []


# Caso real: la MISMA paciente en el Space real (2026-08-09 y 2026-08-10, texto idéntico). No
# propuso cistocentesis sino biopsia de vejiga, que la primera regla no veía.
_PROSA_BIOPSIA = (
    "Considerar pruebas específicas según sospechas: cultivo urinario con antibiograma, "
    "ecografía de vejiga/riñones, radiografías abdominales, posible biopsia de vejiga si se "
    "sospecha neoplasia."
)


def test_marca_la_biopsia_de_vejiga_con_trombocitopenia_grave():
    contra = gc.procedimientos_contraindicados(_PROSA_BIOPSIA, _pet(_VALORES_TROMBO))

    assert len(contra) == 1
    assert "biopsia de vejiga" in contra[0]
    assert "hemorragia" in contra[0]


def test_no_marca_la_biopsia_de_vejiga_con_plaquetas_normales():
    """Con plaquetas normales, biopsiar una sospecha de carcinoma vesical es lo indicado."""
    assert gc.procedimientos_contraindicados(_PROSA_BIOPSIA, _pet({"plt": 250.0, "hct": 30.0})) == []


def test_la_ecografia_de_vejiga_no_es_una_biopsia():
    """La prosa real nombra «ecografía de vejiga» junto a la biopsia; la prueba no invasiva no
    puede disparar la regla por compartir el órgano."""
    prosa = "Ecografía de vejiga/riñones y cultivo urinario con antibiograma."

    assert gc.procedimientos_contraindicados(prosa, _pet(_VALORES_TROMBO)) == []


def test_una_prosa_que_no_propone_el_procedimiento_no_se_marca():
    pet = _pet(_VALORES_TROMBO)
    prosa = "La trombocitopenia grave con MPV alto sugiere destrucción periférica con respuesta medular."

    assert gc.procedimientos_contraindicados(prosa, pet) == []


# --- Las reglas son datos, no código ----------------------------------------------------------

def test_las_guardas_obedecen_al_json_y_no_a_constantes(monkeypatch):
    """Mismo guardarraíl que `test_el_motor_obedece_al_json_y_no_a_constantes`.

    Si alguien vuelve a incrustar la tabla en Python, mutar el JSON dejará de cambiar el
    veredicto y esta prueba falla. Es lo que mantiene la regla en manos del veterinario.
    """
    pet = _pet(_VALORES_TROMBO)
    assert gc.procedimientos_contraindicados(_PROSA_CISTO, pet) != []

    # Se muta la REGLA, no se borra la tabla: subir el umbral de gravedad por encima de lo que
    # este paciente tiene debe bastar para que la guarda deje de disparar.
    regla = json.loads(json.dumps(gc.cargar_procedimientos()[0]))
    regla["contraindicado_si"]["clave"] = "otro_analito_inexistente"
    monkeypatch.setattr(gc, "cargar_procedimientos", lambda: [regla])

    assert gc.procedimientos_contraindicados(_PROSA_CISTO, pet) == []


@pytest.mark.parametrize("cargar", ["cargar_signos_alarma", "cargar_procedimientos"])
def test_las_tablas_declaran_lo_que_las_guardas_leen(cargar):
    """Contrato de forma: una entrada a la que le falte un campo rompería la guarda en
    producción y no en las pruebas, que es donde no sirve enterarse."""
    for entrada in getattr(gc, cargar)():
        assert entrada.get("id"), "cada regla necesita id para poder rastrearla en los logs"
        assert entrada.get("terminos") or entrada.get("si_todas"), (
            f"{entrada.get('id')} sin términos ni hallazgos no puede dispararse"
        )


def test_el_aviso_de_alarma_no_asciende_el_signo_a_diagnostico_primario():
    """El aviso empuja, y empujar de más también cuesta nota.

    Medido el 2026-08-10 contra el Space: la primera redacción («DEBE contemplarlo entre los
    diferenciales y tratarlo como urgencia inmediata») consiguió que el TEA apareciera —2
    menciones frente a 0— pero el modelo lo colocó como diagnóstico PRIMARIO por delante de la
    cardiomiopatía, y el juez bajó de 0.90 a 0.55: «el TEA es una complicación secundaria a una
    cardiomiopatía y no una entidad primaria independiente».

    Una guarda que pasa de no ver la urgencia a exagerarla no ha resuelto nada. Por eso el aviso
    tiene que llevar la jerarquía, y por eso esto se comprueba: es texto que va al prompt, así
    que ninguna otra prueba lo mira.
    """
    reglas = gc.cargar_signos_alarma()
    tea = [r for r in reglas if r["id"] == "tromboembolismo_aortico_felino"][0]
    aviso = tea["aviso_prompt"].lower()

    assert "urgencia inmediata" in aviso, "sin obligación, la guarda no sirve para nada"
    assert "complicaci" in aviso, "falta la jerarquía: el TEA no es el diagnóstico de base"
    assert "no es una entidad primaria" in aviso or "no una entidad primaria" in aviso


def test_el_aviso_de_tea_no_fija_una_forma_de_miocardiopatia_sin_fuente():
    """Auditoría contra los libros, 2026-09-26: el aviso decía «característicamente una
    miocardiopatía hipertrófica». El único TEA del corpus es una miocardiopatía RESTRICTIVA
    (Thrall p. 841); la frase venía del comentario de un juez, no de una fuente. Nombrar una
    forma concreta en el prompt la convierte en la respuesta del modelo.
    """
    tea = [r for r in gc.cargar_signos_alarma() if r["id"] == "tromboembolismo_aortico_felino"][0]

    assert "hipertrófica" not in tea["aviso_prompt"]
    assert "miocardiopatía" in tea["aviso_prompt"]


def test_el_pulso_femoral_disminuido_dispara_la_alarma_como_el_ausente():
    """El libro describe el pulso femoral DISMINUIDO (Fundamentals p. 398); la lista sólo
    recogía el ausente, que es el extremo."""
    for signos in ("Taquipnea y pulso femoral débil", "Pulso femoral disminuido bilateral"):
        pet = _pet(_VALORES_CMH, especie="felino", signos=signos, edad=72)
        assert [r["id"] for r in gc.signos_alarma_presentes(pet)] == ["tromboembolismo_aortico_felino"]


def test_todo_aviso_de_alarma_dice_que_hacer_y_no_solo_que_temer():
    """Contrato de redacción para las entradas que se añadan después.

    Un aviso que sólo nombra el peligro deja al modelo decidir cuánto peso darle, y ya sabemos
    cómo acaba eso.
    """
    for regla in gc.cargar_signos_alarma():
        aviso = regla.get("aviso_prompt", "")
        assert aviso, f"{regla['id']} sin aviso: la mitad preventiva no existiría"
        assert regla["diferencial_obligatorio"].split(" (")[0].lower() in aviso.lower(), (
            f"{regla['id']}: el aviso no nombra el diferencial que la guarda va a exigir"
        )


# --- Mitad preventiva de los procedimientos (2026-09-26) --------------------------------------

def test_con_trombocitopenia_grave_el_prompt_avisa_antes_de_generar():
    aviso = gc.aviso_de_procedimientos(_pet(_VALORES_TROMBO))

    assert "PRECAUCIONES" in aviso
    assert "hemorrágico" in aviso
    # Dos reglas con la misma condición y el mismo texto: se avisa una sola vez.
    assert aviso.count("Trombocitopenia grave") == 1


def test_sin_la_condicion_no_hay_aviso():
    assert gc.aviso_de_procedimientos(_pet({"plt": 250.0, "hct": 30.0})) == ""
    assert gc.aviso_de_procedimientos(_pet({"plt": 120.0, "hct": 30.0})) == ""


def test_el_aviso_no_nombra_los_terminos_que_la_guarda_caza():
    """Si el aviso los nombrara, el modelo los repetiría aunque fuera para desaconsejarlos."""
    for regla in gc.cargar_procedimientos():
        aviso = sin_tildes(regla.get("aviso_prompt", "").lower())
        for termino in regla["terminos"]:
            assert sin_tildes(termino.lower()) not in aviso, (regla["id"], termino)


def test_el_aviso_llega_al_prompt():
    from app.ai.prompt import construir_mensaje_usuario

    assert "PRECAUCIONES" in construir_mensaje_usuario(_pet(_VALORES_TROMBO), [])
    assert "PRECAUCIONES" not in construir_mensaje_usuario(_pet({"plt": 250.0, "hct": 30.0}), [])


@pytest.mark.parametrize(
    "prosa",
    [
        "Posponer la cistocentesis hasta estabilizar el recuento plaquetario.",
        "Evitar la cistocentesis mientras la trombocitopenia sea grave.",
        "La biopsia de vejiga está contraindicada con este recuento.",
        "No se recomienda la biopsia de vejiga por el riesgo hemorrágico.",
        "Biopsia vesical sólo cuando se normalicen las plaquetas, hasta que se estabilice el recuento.",
    ],
)
def test_aplazar_o_desaconsejar_el_procedimiento_no_es_proponerlo(prosa):
    """El aviso preventivo empuja a escribir así; sin esta exención la mitad preventiva haría
    saltar a la de detección con un reintento inútil."""
    pet = _pet(_VALORES_TROMBO)

    assert gc.procedimientos_contraindicados(prosa, pet) == []
    assert gc.alternativa_de(prosa, pet) == []


@pytest.mark.parametrize(
    "prosa",
    [
        # El verbo de rechazo va DETRÁS del término y habla de otra cosa: sigue siendo propuesta.
        "Cistocentesis para evitar la contaminación de la muestra.",
        # El rechazo está en OTRA oración: no exime a ésta.
        "Evitar el estrés durante la manipulación. Realizar cistocentesis para cultivo.",
        _PROSA_CISTO,
        _PROSA_BIOPSIA,
    ],
)
def test_la_exencion_no_se_come_una_propuesta_real(prosa):
    assert gc.procedimientos_contraindicados(prosa, _pet(_VALORES_TROMBO)) != []


# --- Urgencias --------------------------------------------------------------------------------

# Valores de los casos dorados donde el juez echó en falta la urgencia (corrida 2026-10-21).
_VALORES_RODENTICIDA = {"pt": 34.0, "aptt": 26.0, "act": 165, "fibrinogeno": 210, "plt": 235, "hct": 27, "hgb": 9.0, "prot": 5.2}
_VALORES_PIOMETRA = {"progesterona": 14.5, "wbc": 38.0, "neutro_abs": 33.0, "crp": 156, "saa": 92, "alb": 2.2, "glob": 4.6, "creat": 2.1, "usg": 1.012}


def test_la_coagulopatia_con_anemia_avisa_una_sola_vez():
    """PT y APTT disparan dos reglas con el mismo texto: es el «o» de la tabla, no dos avisos."""
    aviso = gc.aviso_de_urgencia(_pet(_VALORES_RODENTICIDA))
    assert "URGENCIA" in aviso
    assert aviso.count("rodenticida") == 1


def test_la_trombocitopenia_grave_es_urgencia():
    assert "Trombocitopenia grave" in gc.aviso_de_urgencia(_pet(_VALORES_TROMBO))


def test_la_piometra_solo_se_sugiere_en_hembras():
    assert "piometra" in gc.aviso_de_urgencia(_pet(_VALORES_PIOMETRA, sexo="Hembra"))
    assert "piometra" not in gc.aviso_de_urgencia(_pet(_VALORES_PIOMETRA, sexo="Macho"))


def test_sin_condiciones_la_regla_no_dispara(monkeypatch):
    """`all([])` es True: una regla sin `si_todas` avisaría de urgencia a todos los pacientes."""
    monkeypatch.setattr(gc, "cargar_urgencias", lambda: [{"id": "rota", "aviso_prompt": "x"}])
    assert gc.aviso_de_urgencia(_pet({"gluc": 100})) == ""


# --- Alarma por HALLAZGOS (2026-12-27) --------------------------------------------------------

_VALORES_SHUNT = {"acidos_bil": 165, "ac_urico": 3.2, "bun": 4.0, "alb": 2.1, "prot": 4.6}
_PROSA_SIN_SHUNT = "Los ácidos biliares altos apuntan a una insuficiencia hepática grave."


def test_los_hallazgos_disparan_la_alarma_sin_signos_referidos():
    pet = _pet(_VALORES_SHUNT, edad=8)

    assert "shunt portosistémico" in gc.aviso_de_alarma(pet)
    assert "SIGNOS DE ALARMA" not in gc.aviso_de_alarma(pet)
    assert gc.diferenciales_de_alarma_omitidos(_PROSA_SIN_SHUNT, pet) == ["shunt portosistémico"]
    assert gc.diferenciales_de_alarma_omitidos("Descartar derivación portosistémica.", pet) == []


def test_acidos_biliares_altos_sin_bun_bajo_no_exigen_shunt():
    """Una colestasis también los eleva: exigir las DOS condiciones evita el falso positivo."""
    assert gc.signos_alarma_presentes(_pet({**_VALORES_SHUNT, "bun": 15})) == []


def test_globulinas_muy_altas_exigen_mieloma_y_ehrlichiosis_con_un_solo_aviso():
    pet = _pet({"glob": 7.5, "prot": 9.5, "alb": 2.6}, edad=132)

    assert gc.diferenciales_de_alarma_omitidos("Gammapatía a estudiar.", pet) == [
        "mieloma múltiple", "ehrlichiosis crónica",
    ]
    assert gc.aviso_de_alarma(pet).count("Hiperglobulinemia marcada") == 1
    assert gc.signos_alarma_presentes(_pet({"glob": 4.6, "prot": 7.5, "alb": 2.6})) == []


# --- Reglas del 2026-12-31 (fallos de medGemma 2 en la corrida del 2026-12-06) ----------------

@pytest.mark.parametrize(
    "especie, valores, frase",
    [
        ("canino", {"potasio": 7.4, "sodio": 132}, "Hiperpotasemia marcada"),
        ("canino", {"potasio": 6.4, "sodio": 132}, "Hiperpotasemia marcada"),
        ("felino", {"gluc": 468, "ph_sangre": 7.14, "hco3": 9}, "cetoacidosis diabética"),
        ("canino", {"po2": 56, "pco2": 58, "ph_sangre": 7.26}, "fallo respiratorio"),
        ("canino", {"calc": 15.5, "creat": 2.0}, "Hipercalcemia grave con azotemia"),
        ("felino", {"magnesio": 1.1, "potasio": 2.9}, "Magnesio y potasio bajos"),
    ],
)
def test_los_casos_sin_urgencia_transmitida_ahora_avisan(especie, valores, frase):
    assert frase in gc.aviso_de_urgencia(_pet(valores, especie=especie))


@pytest.mark.parametrize(
    "especie, valores",
    [
        # Hipercalcemia sin azotemia: típica del hiperparatiroidismo primario (Thrall p. 570).
        ("canino", {"calc": 15.5, "creat": 1.0}),
        # Diabetes sin acidosis, y acidosis metabólica con la pCO₂ baja de la compensación.
        ("felino", {"gluc": 372, "ph_sangre": 7.38, "hco3": 20}),
        ("canino", {"ph_sangre": 7.20, "pco2": 24, "hco3": 9}),
        # pO₂ baja sola: puede ser una muestra venosa.
        ("canino", {"po2": 45, "pco2": 40, "ph_sangre": 7.38}),
    ],
)
def test_los_cuadros_vecinos_no_son_urgencia(especie, valores):
    assert gc.aviso_de_urgencia(_pet(valores, especie=especie)) == ""


def test_el_fenobarbital_alto_exige_nombrar_la_intoxicacion():
    pet = _pet({"fenobarbital": 52, "fal": 680}, signos="Sedación excesiva y ataxia")

    assert "intoxicación por fenobarbital" in gc.aviso_de_alarma(pet)
    # Lo que escribió el modelo: habla del nivel y del hígado, y no de la intoxicación.
    omite = "El nivel está en un rango elevado; hepatotoxicidad relacionada con el fenobarbital."
    assert gc.diferenciales_de_alarma_omitidos(omite, pet) == ["intoxicación por fenobarbital"]
    assert gc.diferenciales_de_alarma_omitidos("Descartar sobredosificación.", pet) == []
    assert gc.signos_alarma_presentes(_pet({"fenobarbital": 30})) == []


def test_la_prueba_de_tolerancia_sobra_con_hiperglucemia_grave():
    prosa = "Se recomienda realizar una prueba de tolerancia a la glucosa."

    assert gc.procedimientos_contraindicados(prosa, _pet({"gluc": 372}, especie="felino")) != []
    assert gc.procedimientos_contraindicados(prosa, _pet({"gluc": 125}, especie="canino")) == []
    # El aviso preventivo no nombra la prueba: el modelo la repetiría.
    assert "tolerancia" not in gc.aviso_de_procedimientos(_pet({"gluc": 372}, especie="felino"))


def test_ningun_aviso_indica_tratamiento():
    """El modelo repite lo que lee: un aviso que recetase lo haría recetar a él."""
    from app.ai.prescripcion import detectar_prescripcion

    for regla in [*gc.cargar_urgencias(), *gc.cargar_signos_alarma(), *gc.cargar_procedimientos()]:
        assert detectar_prescripcion(regla.get("aviso_prompt", "")) == [], regla["id"]
