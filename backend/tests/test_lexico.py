"""Léxico de analitos: lo que cuenta como mención en la cobertura y en las guardas.

Medido el 2026-09-26 sobre las predicciones guardadas: el modelo escribía «eosinofilia»,
«basofilia», «pCO₂» e «hipoxemia» y la cobertura los daba por omitidos, porque el léxico no
conocía esas formas. `eosinofilia-parasitaria-canino` salía en 0.43 y
`insuficiencia-respiratoria-canino` en 0.40 con respuestas que sí los nombraban.
"""

from __future__ import annotations

import pytest

from app.ai.coherencia import analitos_fabricados_en_prosa
from app.ai.lexico import SOLO_MENCION, claves_mencionadas, sin_tildes, terminos_especificos
from app.motor.gravedad import evaluar
from app.schemas import PacienteEntrada, PeticionInterpretacion


def test_subindices_y_superindices_pasan_a_digitos():
    assert sin_tildes("pCO₂ y HCO₃⁻, 10³/μL") == "pco2 y hco3⁻, 103/μl"


@pytest.mark.parametrize(
    ("frase", "clave"),
    [
        ("Eosinofilia marcada.", "eosino_abs"),
        ("Eosinofilia marcada.", "eosino"),
        ("Hay basofilia.", "baso_abs"),
        ("La pCO₂ está elevada.", "pco2"),
        ("Presenta hipercapnia.", "pco2"),
        ("HCO₃⁻ bajo.", "hco3"),
        ("Hipoxemia moderada.", "po2"),
        ("Hematuria activa.", "rbc_uri"),
        ("Piuria leve.", "wbc_uri"),
        ("Hipomagnesemia grave.", "magnesio"),
        ("Hipocloremia.", "cloro"),
        ("Hiperlactatemia.", "lactato"),
        ("Hipertrigliceridemia.", "trigli"),
        ("Hipocolesterolemia.", "colest"),
        ("Linfocitosis persistente.", "linfo_abs"),
    ],
)
def test_la_alteracion_cuenta_como_mencion_del_analito(frase, clave):
    assert claves_mencionadas(frase, {clave}) == {clave}


def test_hipocolesterolemia_no_se_confunde_con_colesterolemia_por_subcadena():
    """Antes sólo casaba «colesterolemia»: con límites de palabra, la forma «hipo-» no entraba."""
    assert claves_mencionadas("hipocolesterolemia", {"colest"}) == {"colest"}


def test_los_signos_clinicos_no_entran_en_la_guarda():
    """«hematuria» o «hipoxemia» pueden ser signos referidos: la guarda no debe tratarlos como
    afirmación de un analito medido."""
    especificos = terminos_especificos()
    for clave, terminos in SOLO_MENCION.items():
        assert not set(terminos) & especificos.get(clave, frozenset()), clave


def _pet(valores: dict) -> PeticionInterpretacion:
    paciente = PacienteEntrada(especie="canino", raza="Mestizo", edad_meses=60, sexo="Macho")
    return PeticionInterpretacion(
        paciente=paciente, valores=valores, hallazgos=evaluar(valores, paciente),
        analitos_medidos=sorted(valores),
    )


def test_la_guarda_marca_una_eosinofilia_sobre_un_panel_sin_leucograma():
    pet = _pet({"calc": 15.5, "fosf": 2.5})
    assert analitos_fabricados_en_prosa("El hemograma muestra eosinofilia.", pet)


def test_la_guarda_no_marca_la_eosinofilia_que_el_panel_sostiene():
    """Porcentaje sin medir pero absoluto alto: el término lo respalda el absoluto."""
    pet = _pet({"eosino_abs": 4.2, "wbc": 18.5})
    assert analitos_fabricados_en_prosa("Hay una eosinofilia marcada.", pet) == []


def test_la_guarda_no_marca_una_hematuria_referida_sin_sedimento():
    pet = _pet({"plt": 25, "hct": 34})
    assert analitos_fabricados_en_prosa("El paciente presenta hematuria.", pet) == []
