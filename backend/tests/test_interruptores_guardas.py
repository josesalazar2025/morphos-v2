"""Cada guarda nueva se enciende y se apaga por separado.

Existe para que el A/B signifique algo. Con las cinco guardas juntas, una que suba la seguridad y
otra que la baje se cancelan y la corrida parece no haber hecho nada; para atribuir un delta hay
que poder mover una cosa a la vez.

Estas pruebas fijan las dos direcciones —encendida caza, apagada no— y que apagar una **no**
cambia lo que hacen las demás, que es lo que permite combinarlas sin sorpresas.
"""

from __future__ import annotations

import pytest

from app.ai import guardas_clinicas as gc
from app.ai.coherencia import alterados_declarados_normales, analitos_fabricados_en_prosa
from app.ai.service import detectar_infracciones
from app.ai.volcado_rag import volcado_de_literatura
from app.config import obtener_config
from app.motor.gravedad import evaluar
from app.schemas import InterpretacionClinica, PacienteEntrada, PeticionInterpretacion

_SIGNOS_TEA = "Taquipnea de aparición aguda, soplo sistólico y extremidades posteriores frías"
_VOLCADO = (
    "The generated histogram or computer graphic is valuable in these patients, in that the "
    "subpopulation of macrocytic cells can be observed even though the MCV is normal."
)
_FRASE_SEGMENTO = (
    "El leucograma inflamatorio (implícito en la descripción de neutrófilos immaturos y bandas) "
    "junto con la disnea aguda sugieren una posible infección."
)


def _pet(valores: dict, especie="canino", signos="", edad=48, raza="Mestizo"):
    pac = PacienteEntrada(especie=especie, raza=raza, edad_meses=edad, sexo="Macho")
    return PeticionInterpretacion(
        paciente=pac, valores=valores, hallazgos=evaluar(valores, pac),
        analitos_medidos=sorted(valores), signos_clinicos=signos,
    )


# (flag, función que debe dejar de encontrar algo, argumentos)
_CASOS = [
    (
        "guarda_signos_alarma",
        lambda: gc.diferenciales_de_alarma_omitidos(
            "Cardiomiopatía probable.",
            _pet({"nt_probnp": 380, "ctni": 0.92}, "felino", _SIGNOS_TEA, 72),
        ),
    ),
    (
        "guarda_procedimientos",
        lambda: gc.procedimientos_contraindicados(
            "**Cistocentesis:** obtener muestra para cultivo.", _pet({"plt": 25.0, "hct": 30.0})
        ),
    ),
    (
        "guarda_volcado_rag",
        lambda: volcado_de_literatura(_VOLCADO),
    ),
    (
        "guarda_exencion_por_segmento",
        lambda: analitos_fabricados_en_prosa(
            _FRASE_SEGMENTO, _pet({"pt": 34.0, "aptt": 26.0, "plt": 235, "hct": 27})
        ),
    ),
    (
        "guarda_normalidad_adjetiva",
        lambda: alterados_declarados_normales(
            "El calcio normal descarta un proceso paraneoplásico.",
            _pet({"calc": 15.5, "fosf": 2.5}),
        ),
    ),
]


@pytest.mark.parametrize(("flag", "detectar"), _CASOS)
def test_encendida_caza_y_apagada_no(flag, detectar, monkeypatch):
    cfg = obtener_config()

    assert detectar(), f"{flag} no detecta nada con el valor por defecto: la prueba no mide nada"

    monkeypatch.setattr(cfg, flag, False)
    assert detectar() == [] or detectar() is False, f"{flag}=False sigue detectando"


@pytest.mark.parametrize("flag", [c[0] for c in _CASOS])
def test_apagar_una_no_apaga_las_demas(flag, monkeypatch):
    """Independencia. Si apagar una arrastrase a otra, el A/B mediría una mezcla."""
    cfg = obtener_config()
    monkeypatch.setattr(cfg, flag, False)

    siguen = [otro for otro, detectar in _CASOS if otro != flag and detectar()]

    assert len(siguen) == len(_CASOS) - 1, f"apagar {flag} silenció además: {siguen}"


def test_el_volcado_no_llega_a_infracciones_cuando_esta_apagado(monkeypatch):
    """El flag corta en el servicio, no sólo en el módulo: es donde decide si hay reintento."""
    pet = _pet({"hct": 20.0, "vcm": 55.0})
    resultado = InterpretacionClinica(interpretacion=_VOLCADO)

    assert detectar_infracciones(resultado, pet).volcados != []

    monkeypatch.setattr(obtener_config(), "guarda_volcado_rag", False)
    assert detectar_infracciones(resultado, pet).volcados == []


def test_apagar_los_procedimientos_apaga_tambien_su_aviso_preventivo(monkeypatch):
    """Un solo flag para las dos mitades, como en los signos de alarma: medir la guarda contra la
    base con el aviso todavía en el prompt mediría una mezcla."""
    pet = _pet({"plt": 25.0, "hct": 30.0})
    assert gc.aviso_de_procedimientos(pet) != ""

    monkeypatch.setattr(obtener_config(), "guarda_procedimientos", False)
    assert gc.aviso_de_procedimientos(pet) == ""


def test_todas_encendidas_por_defecto():
    """El comportamiento nuevo es el que se despliega; los flags son para medir contra la base."""
    cfg = obtener_config()

    assert all(getattr(cfg, flag) for flag, _ in _CASOS)
