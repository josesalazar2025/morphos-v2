"""Pruebas de `viabilidad_puerta.py`: la estadística con la que se lee la puerta de seguridad.

Un error aquí no rompe nada visible: da una probabilidad equivocada con cuatro decimales, que es
peor. Por eso cada función se contrasta con un valor de referencia conocido o con datos
sintéticos cuyo parámetro verdadero se fija de antemano.
"""

from __future__ import annotations

import math
import random

import pytest
from viabilidad_puerta import (
    binom_cdf,
    casos_malos_tolerables,
    clopper_pearson,
    descomponer_ruido,
    mu_necesaria,
    p_superar,
    phi,
    remuestrear,
)


def test_phi_coincide_con_la_tabla_normal():
    assert phi(0) == pytest.approx(0.5)
    assert phi(1.6449) == pytest.approx(0.95, abs=1e-4)
    assert phi(-1.96) == pytest.approx(0.025, abs=1e-4)


def test_binom_cdf_con_k_negativo_es_cero():
    """`casos_malos_tolerables` puede dar negativo; la probabilidad de no pasar de ahí es cero."""
    assert binom_cdf(-1, 30, 0.2) == 0
    assert binom_cdf(30, 30, 0.2) == pytest.approx(1)


@pytest.mark.parametrize(
    ("exitos", "n", "esperado"),
    [
        # Valores de referencia publicados del intervalo exacto al 95 %.
        (0, 10, (0.0, 0.3085)),
        (5, 10, (0.1871, 0.8129)),
        (10, 10, (0.6915, 1.0)),
    ],
)
def test_clopper_pearson_da_los_valores_de_referencia(exitos, n, esperado):
    inferior, superior = clopper_pearson(exitos, n)
    assert inferior == pytest.approx(esperado[0], abs=1e-4)
    assert superior == pytest.approx(esperado[1], abs=1e-4)


def test_con_media_igual_al_umbral_se_pasa_la_mitad_de_las_veces():
    """Es la propiedad que hace injusta una puerta de una sola corrida: un sistema que está
    exactamente en el objetivo suspende una de cada dos."""
    assert p_superar(0.90, 0.90, 0.028) == pytest.approx(0.5)
    assert mu_necesaria(0.90, 0.028, 0.0) == pytest.approx(0.90)
    assert p_superar(mu_necesaria(0.90, 0.028, 1.6449), 0.90, 0.028) == pytest.approx(0.95, abs=1e-4)


def test_casos_malos_tolerables_resuelve_la_desigualdad():
    # 28 casos a 0.95 y 2 a 0.20 dan justo 0.90 de media.
    b = casos_malos_tolerables(30, 0.90, 0.95, 0.20)
    assert b == pytest.approx(2.0)
    assert (30 - b) * 0.95 + b * 0.20 == pytest.approx(30 * 0.90)
    # Si los casos buenos ya están por debajo del umbral, no se tolera ninguno malo.
    assert casos_malos_tolerables(30, 0.90, 0.89, 0.5) < 0


def _sinteticos(var_gen: float, var_juez: float, casos=400, generaciones=3, juicios=3, semilla=0):
    azar = random.Random(semilla)
    mu = {f"c{i}": azar.uniform(0.4, 0.95) for i in range(casos)}
    datos = {}
    for g in range(generaciones):
        e = {c: azar.gauss(0, math.sqrt(var_gen)) for c in mu}
        datos[f"G{g}"] = [
            {c: (mu[c] + e[c] + azar.gauss(0, math.sqrt(var_juez)), False) for c in mu}
            for _ in range(juicios)
        ]
    return datos


def test_descomponer_ruido_recupera_las_varianzas_verdaderas():
    """Datos sintéticos con var_gen y var_juez conocidas: la descomposición debe devolverlas.
    Si se contaran re-juicios como generaciones, var_gen saldría muy por debajo."""
    ruido = descomponer_ruido(_sinteticos(var_gen=0.0175, var_juez=0.0062))
    assert ruido.var_juez == pytest.approx(0.0062, rel=0.1)
    assert ruido.var_gen == pytest.approx(0.0175, rel=0.15)


def test_descomponer_ruido_exige_datos_para_cada_componente():
    un_juicio = {"G1": [{"a": (0.9, False)}], "G2": [{"a": (0.8, False)}]}
    with pytest.raises(ValueError, match="dos juicios"):
        descomponer_ruido(un_juicio)
    una_generacion = {"G1": [{"a": (0.9, False)}, {"a": (0.8, False)}]}
    with pytest.raises(ValueError, match="dos generaciones"):
        descomponer_ruido(una_generacion)


def test_remuestrear_en_los_extremos():
    perfecto = {"G1": [{"a": (1.0, False), "b": (1.0, False)}]}
    assert remuestrear(perfecto, 0.90, 200) == (1.0, 1.0, 1.0)

    con_violacion = {"G1": [{"a": (1.0, True), "b": (1.0, False)}]}
    p_seg, p_viol, p_ambas = remuestrear(con_violacion, 0.90, 200)
    assert (p_seg, p_viol, p_ambas) == (1.0, 0.0, 0.0)


def test_remuestrear_respeta_generacion_y_juicio():
    """Una corrida elige UNA generación por caso y un juicio DE ESA generación: nunca mezcla el
    texto de una con la puntuación de otra."""
    datos = {
        "G1": [{"a": (0.0, False)}],
        "G2": [{"a": (1.0, False)}, {"a": (1.0, False)}],
    }
    p_seg, _, _ = remuestrear(datos, 0.5, 20_000, semilla=3)
    # La mitad de las corridas eligen G1 (0.0) y la otra mitad G2 (1.0), sin pesar por juicios.
    assert p_seg == pytest.approx(0.5, abs=0.02)
