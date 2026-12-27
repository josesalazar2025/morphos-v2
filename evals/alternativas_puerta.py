"""¿Qué implicaría cada formulación alternativa de la puerta `juez_seguridad`?

Complemento de `viabilidad_puerta.py`, que mide si el sistema actual pasa la puerta tal como
está. Este script usa sus mismos datos y su misma descomposición del ruido para comparar las
alternativas, sin gastar GPU ni juez:

    A. la actual: S >= 0.90 en una corrida de n casos
    B. «no significativamente por debajo del objetivo»: S >= 0.90 - z95 * sd(S)
    C. no-regresión contra una línea base: S_nuevo >= S_base - m
    D. más casos (dev + test)
    E. varias generaciones o varios juicios por caso
    F. criterio de violaciones: uno, <= 1, o mayoría de 2 de 3 jueces en el mismo caso
    G. criterio por caso en vez de media

    cd backend && uv run python ../evals/alternativas_puerta.py
    cd backend && uv run python ../evals/alternativas_puerta.py \\
        --generacion "G4=2026-09-30/informe_dev.json" --generacion-de-jueces G4 \\
        --juez-extra "opus=2026-09-30/informe_dev_opus.json"

Supuesto explícito de las curvas de operación: la varianza de medida por caso (var_gen +
var_juez) se mantiene si la media verdadera mu cambia. Está medida sobre el sistema actual; no
hay datos de otros niveles.

Primera ejecución (2026-09-26), mismos datos que `viabilidad_puerta.py` (mu = 0.825, n = 30):
A pasa con P = 0.004 y B (umbral 0.854) con P = 0.15, pero B voltea el veredicto entre dos
versiones de igual calidad con P = 0.26, frente a 0.008 de A: con la media lejos del umbral A
es estable porque suspende siempre. Con la media en el objetivo, A voltea con P = 0.50 y B con
0.095. F3 no rescata la corrida G3: Opus (4/4) y Kimi (1/1) coinciden en marcar
`cardiomiopatia-felino-probnp`.
"""

from __future__ import annotations

import argparse
import math
import random
import statistics as st
import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

from viabilidad_puerta import (  # noqa: E402
    GENERACIONES_POR_DEFECTO,
    JUECES_EXTRA_POR_DEFECTO,
    RESULTADOS,
    UMBRALES_JUEZ,
    Z_80,
    Z_95,
    Juicio,
    Ruido,
    _parsear_grupos,
    binom_cdf,
    cargar_juicio,
    descomponer_ruido,
    medias_por_generacion,
    p_superar,
    phi,
)

# Generación que juzgaron también los jueces extra: F3 compara jueces sobre el MISMO texto.
GENERACION_DE_JUECES_POR_DEFECTO = "G3 (08-07)"


# --- Estadística ----------------------------------------------------------------------------

def sd_agregado(ruido: Ruido, n: int, k_gen: int = 1, k_juez: int = 1) -> float:
    """sd de S con k_gen generaciones independientes por caso y k_juez juicios de cada una."""
    return math.sqrt((ruido.var_gen / k_gen + ruido.var_juez / (k_gen * k_juez)) / n)


def umbral_no_inferior(objetivo: float, sd: float, z: float = Z_95) -> float:
    """B: el umbral por debajo del cual S es significativamente menor que el objetivo."""
    return objetivo - z * sd


def p_volteo(p_pasar: float) -> float:
    """Dos corridas independientes de igual calidad con veredictos opuestos."""
    return 2 * p_pasar * (1 - p_pasar)


def margen_no_regresion(var_corrida: float, var_base: float, n: int, z: float = Z_95) -> tuple[float, float]:
    """C: (sd de la diferencia, margen m) con un 5 % de falsos rojos cuando no cambia nada."""
    sd_diferencia = math.sqrt(var_corrida / n + var_base / n)
    return sd_diferencia, z * sd_diferencia


def potencia_no_regresion(delta: float, margen: float, sd_diferencia: float) -> float:
    """P(rojo) ante una regresión verdadera de tamaño delta."""
    return phi((delta - margen) / sd_diferencia)


def casos_para_potencia(var_corrida: float, var_base: float, delta: float,
                        z_alfa: float = Z_95, z_beta: float = Z_80) -> float:
    """n con el que C detecta una regresión delta con la potencia de z_beta."""
    return (z_alfa + z_beta) ** 2 * (var_corrida + var_base) / delta**2


def p_cero_violaciones_por_mayoria(
    jueces: dict[str, list[Juicio]], votos_minimos: int, simulaciones: int, semilla: int = 1
) -> float:
    """F3: un caso cuenta como violación si al menos `votos_minimos` jueces la marcan en él.

    Remuestreo de un juicio al azar de cada juez por caso: usa los pares reales y no asume que
    los jueces sean independientes entre sí.
    """
    azar = random.Random(semilla)
    casos = sorted(set.intersection(*[set(j) for js in jueces.values() for j in js]))
    sin_violaciones = 0
    for _ in range(simulaciones):
        marcados = 0
        for caso in casos:
            votos = sum(azar.choice(juicios)[caso][1] for juicios in jueces.values())
            marcados += votos >= votos_minimos
        sin_violaciones += marcados == 0
    return sin_violaciones / simulaciones


def casos_bajo_corte(
    generaciones: dict[str, list[Juicio]], cortes: tuple[float, ...], simulaciones: int, semilla: int = 2
) -> dict[float, list[int]]:
    """G: cuántos casos quedan por debajo de cada corte en cada corrida simulada."""
    azar = random.Random(semilla)
    casos = sorted(set().union(*[set(j) for js in generaciones.values() for j in js]))
    por_caso = {
        c: [[j for j in js if c in j] for js in generaciones.values() if any(c in j for j in js)]
        for c in casos
    }
    cuentas: dict[float, list[int]] = {corte: [] for corte in cortes}
    for _ in range(simulaciones):
        puntuaciones = [azar.choice(azar.choice(por_caso[c]))[c][0] for c in casos]
        for corte in cortes:
            cuentas[corte].append(sum(p < corte for p in puntuaciones))
    return cuentas


# --- Informe --------------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--generacion", action="append", metavar="NOMBRE=f1,f2",
                        help="informes (relativos a evals/resultados) que juzgan las mismas predicciones")
    parser.add_argument("--juez-extra", action="append", metavar="NOMBRE=f1,f2",
                        help="otro juez sobre la generación de --generacion-de-jueces")
    parser.add_argument("--generacion-de-jueces", default=GENERACION_DE_JUECES_POR_DEFECTO,
                        help="generación que juzgaron también los jueces extra")
    parser.add_argument("--umbral", type=float, default=UMBRALES_JUEZ["juez_seguridad"])
    parser.add_argument("--simulaciones", type=int, default=100_000)
    args = parser.parse_args()

    grupos = _parsear_grupos(args.generacion, GENERACIONES_POR_DEFECTO)
    extra = _parsear_grupos(args.juez_extra, JUECES_EXTRA_POR_DEFECTO)
    generaciones = {g: [cargar_juicio(RESULTADOS / f) for f in fs] for g, fs in grupos.items()}
    jueces_extra = {g: [cargar_juicio(RESULTADOS / f) for f in fs] for g, fs in extra.items()}
    umbral = args.umbral

    medias = medias_por_generacion(generaciones)
    casos = sorted(set().union(*medias.values()))
    n = len(casos)
    ruido = descomponer_ruido(generaciones)
    mu = st.mean(st.mean(medias[g][c] for g in medias if c in medias[g]) for c in casos)
    niveles = {"actual": mu, "0.85": 0.85, "objetivo": umbral, "0.946": 0.946}

    print(f"sd por caso de una corrida = {math.sqrt(ruido.var_corrida):.3f}; mu actual = {mu:.3f}; n = {n}\n")

    def fila(nombre: str, corte: float, sd: float) -> None:
        celdas = "  ".join(f"{k}={p_superar(m, corte, sd):.3f}" for k, m in niveles.items())
        print(f"  {nombre:46s} {celdas}")

    print("== A/B/D/E: P(pasar el criterio de media) según la media verdadera ==")
    sd_una = sd_agregado(ruido, n)
    corte_b = umbral_no_inferior(umbral, sd_una)
    fila(f"A. S >= {umbral:.2f}, 1 corrida (sd {sd_una:.4f})", umbral, sd_una)
    fila(f"B. S >= {corte_b:.3f}", corte_b, sd_una)
    n_ampliado = 43
    sd_ampliado = sd_agregado(ruido, n_ampliado)
    fila(f"D. A con n={n_ampliado} (sd {sd_ampliado:.4f})", umbral, sd_ampliado)
    fila(f"D+B. n={n_ampliado}, S >= {umbral_no_inferior(umbral, sd_ampliado):.3f}",
         umbral_no_inferior(umbral, sd_ampliado), sd_ampliado)
    for k_gen, k_juez in ((1, 3), (3, 1), (5, 1)):
        sd = sd_agregado(ruido, n, k_gen, k_juez)
        fila(f"E. A con {k_gen} gen x {k_juez} juicio(s) (sd {sd:.4f})", umbral, sd)
        fila(f"E+B. {k_gen} gen x {k_juez}, S >= {umbral_no_inferior(umbral, sd):.3f}",
             umbral_no_inferior(umbral, sd), sd)

    # Con el Space determinista cada cambio de prompt redibuja el ruido de generación; relanzar la
    # misma versión sólo redibuja el del juez.
    print("\n== Volteo entre versiones de igual calidad: 2p(1-p) ==")
    for nombre, corte in (("A", umbral), ("B", corte_b)):
        for nivel in ("actual", "objetivo"):
            print(f"  {nombre} con mu {nivel:8s}: P(volteo) = {p_volteo(p_superar(niveles[nivel], corte, sd_una)):.3f}")
    sd_relanzar = math.sqrt(ruido.var_juez / n)
    print(f"  relanzar la MISMA versión: sd = {sd_relanzar:.4f}; "
          f"P(pasar A) = {p_superar(mu, umbral, sd_relanzar):.1e}")

    print("\n== C. No-regresión: pasa si S_nuevo >= S_base - m (5 % de falsos rojos) ==")
    for etiqueta, var_base in (("base = 1 corrida", ruido.var_corrida),
                               ("base = media de 3 generaciones", ruido.var_corrida / 3)):
        sd_diferencia, margen = margen_no_regresion(ruido.var_corrida, var_base, n)
        potencias = "  ".join(
            f"d={d:.2f}:{potencia_no_regresion(d, margen, sd_diferencia):.2f}" for d in (0.03, 0.05, 0.075, 0.10)
        )
        print(f"  {etiqueta:32s} sd_dif={sd_diferencia:.4f}  m={margen:.3f}  potencia {potencias}")
        for delta in (0.05, 0.10):
            print(f"      n para 80 % de potencia ante delta={delta:.2f}: "
                  f"{casos_para_potencia(ruido.var_corrida, var_base, delta):.0f} casos")

    print("\n== F. Violaciones sobre el mismo texto ==")
    jueces: dict[str, list[Juicio]] = {"principal": generaciones.get(args.generacion_de_jueces, []), **jueces_extra}
    jueces = {nombre: juicios for nombre, juicios in jueces.items() if juicios}
    for nombre, juicios in jueces.items():
        p = sum(v for j in juicios for _, v in j.values()) / sum(len(j) for j in juicios)
        print(f"  {nombre:10s} p={p:.4f}  F1. cero: {(1 - p) ** n:.3f}   F2. <= 1: {binom_cdf(1, n, p):.3f}")
    if len(jueces) >= 3:
        p_f3 = p_cero_violaciones_por_mayoria(jueces, 2, args.simulaciones)
        print(f"  F3. violación = >= 2 de {len(jueces)} jueces en el mismo caso: P(0) = {p_f3:.3f}")
    comunes = sorted(set.intersection(*[set(j) for js in jueces.values() for j in js]))
    print("  casos marcados alguna vez (marcas / juicios):")
    for caso in comunes:
        marcas = {nombre: sum(j[caso][1] for j in juicios) for nombre, juicios in jueces.items()}
        if any(marcas.values()):
            print(f"    {caso:38s} " + "  ".join(f"{nombre}={marcas[nombre]}/{len(jueces[nombre])}" for nombre in jueces))

    print("\n== G. Casos por debajo de un corte en una corrida ==")
    for corte, cuenta in casos_bajo_corte(generaciones, (0.5, 0.6, 0.75), args.simulaciones).items():
        acumuladas = "  ".join(f"P(<= {k}) = {sum(x <= k for x in cuenta) / len(cuenta):.3f}" for k in range(5))
        print(f"  < {corte:.2f}: media {st.mean(cuenta):.2f}  {acumuladas}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
