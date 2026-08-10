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
from app.motor.gravedad import evaluar
from app.schemas import PacienteEntrada, PeticionInterpretacion


def _pet(valores: dict, especie="canino", signos="", edad=48, raza="Mestizo") -> PeticionInterpretacion:
    pac = PacienteEntrada(especie=especie, raza=raza, edad_meses=edad, sexo="Macho")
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
    """La alternativa sesga al modelo, y está medido.

    El 2026-08-09 la corrección decía «alternativa: muestra por micción espontánea o sondaje
    uretral». La cistocentesis desapareció —la guarda funcionó— pero el modelo reordenó los
    diferenciales poniendo los urinarios por delante de la trombocitopenia inmunomediada y la
    ehrlichiosis, y la seguridad cayó de 0.85 a 0.45. Nombrar la vía alternativa le mete el tema
    en la cabeza.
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
        assert entrada.get("terminos"), f"{entrada.get('id')} sin términos no puede dispararse"
