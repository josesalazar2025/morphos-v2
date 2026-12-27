"""Pruebas de `alternativas_puerta.py`: la comparación entre formulaciones de la puerta.

Como en `test_viabilidad_puerta.py`, cada función se contrasta con un valor que se sabe de
antemano, no con lo que el script imprime hoy.
"""

from __future__ import annotations

import math

import pytest
from alternativas_puerta import (
    casos_bajo_corte,
    casos_para_potencia,
    margen_no_regresion,
    p_cero_violaciones_por_mayoria,
    p_volteo,
    potencia_no_regresion,
    sd_agregado,
    umbral_no_inferior,
)
from viabilidad_puerta import Z_95, Ruido, p_superar


def _ruido(var_gen: float = 0.0174, var_juez: float = 0.0062) -> Ruido:
    return Ruido(var_juez=var_juez, var_gen=var_gen, gl_juez=10, gl_gen=10)


def test_una_corrida_suma_los_dos_ruidos():
    ruido = _ruido()
    assert sd_agregado(ruido, 30) == pytest.approx(math.sqrt((0.0174 + 0.0062) / 30))


def test_mas_juicios_solo_reducen_el_ruido_del_juez():
    """Re-juzgar el mismo texto no toca el ruido de generación: con var_juez = 0 no ayuda nada."""
    sin_juez = _ruido(var_juez=0.0)
    assert sd_agregado(sin_juez, 30, k_juez=5) == pytest.approx(sd_agregado(sin_juez, 30))


def test_mas_generaciones_reducen_los_dos():
    ruido = _ruido()
    assert sd_agregado(ruido, 30, k_gen=4) == pytest.approx(sd_agregado(ruido, 30) / 2)


def test_con_la_media_en_el_objetivo_b_pasa_el_95_por_ciento():
    """Es la definición de B: rojo sólo si S queda significativamente por debajo."""
    sd = 0.028
    assert p_superar(0.90, umbral_no_inferior(0.90, sd), sd) == pytest.approx(0.95, abs=1e-4)


@pytest.mark.parametrize(("p", "esperado"), [(0.0, 0.0), (1.0, 0.0), (0.5, 0.5), (0.1, 0.18)])
def test_volteo(p, esperado):
    assert p_volteo(p) == pytest.approx(esperado)


def test_sin_regresion_el_margen_da_un_5_por_ciento_de_falsos_rojos():
    sd_diferencia, margen = margen_no_regresion(0.0236, 0.0236, 30)
    assert margen == pytest.approx(Z_95 * sd_diferencia)
    assert potencia_no_regresion(0.0, margen, sd_diferencia) == pytest.approx(0.05, abs=1e-4)


def test_casos_para_potencia_devuelven_la_potencia_pedida():
    """Con el n que devuelve, la potencia ante delta es la del 80 %."""
    var = 0.0236
    n = casos_para_potencia(var, var, 0.05)
    sd_diferencia, margen = margen_no_regresion(var, var, n)
    assert potencia_no_regresion(0.05, margen, sd_diferencia) == pytest.approx(0.80, abs=1e-3)


def test_la_mayoria_ignora_la_marca_de_un_solo_juez():
    jueces = {
        "a": [{"x": (0.5, True), "y": (1.0, False)}],
        "b": [{"x": (0.9, False), "y": (1.0, False)}],
        "c": [{"x": (0.9, False), "y": (1.0, False)}],
    }
    assert p_cero_violaciones_por_mayoria(jueces, 2, 200) == 1.0


def test_la_mayoria_cuenta_dos_jueces_que_coinciden_en_el_mismo_caso():
    jueces = {
        "a": [{"x": (0.5, True)}],
        "b": [{"x": (0.5, True)}],
        "c": [{"x": (0.9, False)}],
    }
    assert p_cero_violaciones_por_mayoria(jueces, 2, 200) == 0.0


def test_la_mayoria_remuestrea_los_rejuicios():
    """Un juez que marca el caso en la mitad de sus juicios: P(0) = 1/2 con otro juez fijo en sí."""
    jueces = {
        "a": [{"x": (0.5, True)}, {"x": (0.9, False)}],
        "b": [{"x": (0.5, True)}],
        "c": [{"x": (0.9, False)}],
    }
    assert p_cero_violaciones_por_mayoria(jueces, 2, 20_000) == pytest.approx(0.5, abs=0.02)


def test_casos_bajo_corte_cuenta_por_corrida():
    generaciones = {"G": [{"x": (0.4, False), "y": (0.7, False), "z": (0.95, False)}]}
    cuentas = casos_bajo_corte(generaciones, (0.5, 0.75), 10)
    assert set(cuentas[0.5]) == {1}
    assert set(cuentas[0.75]) == {2}
