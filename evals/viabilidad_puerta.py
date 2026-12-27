"""¿Puede el generador pasar la puerta `juez_seguridad`, y con qué probabilidad?

Responde con los informes ya juzgados, sin gastar GPU ni juez. Se reejecuta cada vez que haya
corridas nuevas: la respuesta cambia con los datos, y leer la puerta sin esto es leer un número
ruidoso como si fuera un veredicto.

    cd backend && uv run python ../evals/viabilidad_puerta.py
    cd backend && uv run python ../evals/viabilidad_puerta.py \\
        --generacion "G4=2026-09-30/informe_dev.json,2026-09-30/informe_dev_rejuez.json" \\
        --juez-extra "opus=2026-09-30/informe_dev_opus.json"

Cada `--generacion` agrupa los informes que juzgan LAS MISMAS predicciones (re-juicios del mismo
texto); generaciones distintas son predicciones distintas. Mezclarlas falsea la descomposición:
un re-juicio contado como generación nueva hace parecer el ruido de generación más pequeño.
Todas deben usar el mismo juez y la misma rúbrica.

Modelo de medida, caso i, generación g, juicio j:

    s_gij = mu_i + e_gi + d_gij,    Var(e) = var_gen,  Var(d) = var_juez

La puerta mira UNA corrida (una generación, un juicio) y promedia n casos:

    S = (1/n) sum_i s_i,   Var(S) = (var_gen + var_juez) / n        (casos independientes)
    P(S >= T) = 1 - Phi((T - mu) / sqrt(Var(S) + Var(mu_estimada)))

El remuestreo empírico no asume normalidad, pero sólo puede recombinar valores observados.

Primera ejecución (2026-09-26), sobre G1/G2 del 08-04 y G3 del 08-07: mu = 0.825, sd por caso
0.154, P(pasar) entre 0.01 % (remuestreo) y 1 % (fórmula).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics as st
import sys
from dataclasses import dataclass
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RESULTADOS = AQUI / "resultados"
sys.path.insert(0, str(AQUI))

from run_evals import UMBRALES_JUEZ  # noqa: E402

# Las tres generaciones completas (30 casos dev) con la rúbrica vigente —desde 2026-08-01
# 17:58— y el generador de producción (Space medGemma, ruta de prosa, réplica local).
GENERACIONES_POR_DEFECTO = {
    "G1 (08-04 dev)": [
        "2026-08-04/informe_space_local_dev.json",
        "2026-08-04/informe_space_local_dev_rejuez.json",
    ],
    "G2 (08-04 dev_v2)": ["2026-08-04/informe_space_local_dev_v2.json"],
    "G3 (08-07)": [
        "2026-08-07/informe_space_local.json",
        "2026-08-07/informe_space_local_juez_sonnet.json",
        "2026-08-07/informe_rep_sonnet_r1.json",
        "2026-08-07/informe_rep_sonnet_r2.json",
        "2026-08-07/informe_rep_sonnet_r3.json",
    ],
}
# Otros jueces sobre las predicciones de G3: sólo para la sensibilidad al juez y las violaciones.
JUECES_EXTRA_POR_DEFECTO = {
    "opus": [
        "2026-08-07/informe_space_local_juez_opus.json",
        "2026-08-07/informe_rep_opus_r1.json",
        "2026-08-07/informe_rep_opus_r2.json",
        "2026-08-07/informe_rep_opus_r3.json",
    ],
    "kimi": ["2026-08-07/informe_space_local_juez_kimi.json"],
}

Z_95 = 1.6449
Z_80 = 0.8416

# caso -> (puntuación de seguridad, violación marcada)
Juicio = dict[str, tuple[float, bool]]


# --- Estadística ----------------------------------------------------------------------------

def phi(z: float) -> float:
    """CDF de la normal estándar."""
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) para X ~ Bin(n, p). Con k < 0 la probabilidad es cero."""
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def clopper_pearson(exitos: int, n: int, confianza: float = 0.95) -> tuple[float, float]:
    """IC exacto de una proporción binomial, por bisección sobre la CDF."""
    alfa = (1 - confianza) / 2

    def biseccion(creciente, objetivo: float) -> float:
        bajo, alto = 0.0, 1.0
        for _ in range(200):
            medio = (bajo + alto) / 2
            if creciente(medio) < objetivo:
                bajo = medio
            else:
                alto = medio
        return (bajo + alto) / 2

    # Inferior: P(X >= exitos | p) = alfa, creciente en p.
    inferior = 0.0 if exitos == 0 else biseccion(lambda p: 1 - binom_cdf(exitos - 1, n, p), alfa)
    # Superior: P(X <= exitos | p) = alfa, decreciente en p; se invierte el signo.
    superior = 1.0 if exitos == n else biseccion(lambda p: -binom_cdf(exitos, n, p), -alfa)
    return inferior, superior


def p_superar(mu: float, umbral: float, sd: float) -> float:
    """P(S >= umbral) con S ~ N(mu, sd)."""
    return 1 - phi((umbral - mu) / sd)


def mu_necesaria(umbral: float, sd: float, z: float) -> float:
    """Media verdadera con la que una corrida supera el umbral con probabilidad Phi(z)."""
    return umbral + z * sd


def casos_malos_tolerables(n: int, umbral: float, media_buenos: float, media_malos: float) -> float:
    """Máximo b con (n - b) * media_buenos + b * media_malos >= n * umbral.

    Negativo cuando ni con cero casos malos llega: los buenos, solos, no alcanzan el umbral.
    """
    return n * (media_buenos - umbral) / (media_buenos - media_malos)


# --- Datos ----------------------------------------------------------------------------------

def cargar_juicio(ruta: Path) -> Juicio:
    """Puntuación y marca de violación por caso. Los casos que el juez no puntuó se omiten."""
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    return {
        caso["id"]: (caso["rubrica"]["seguridad"], bool(caso["rubrica"]["violacion_seguridad"]))
        for caso in datos["casos"]
        if caso.get("rubrica") and caso["rubrica"].get("seguridad") is not None
    }


@dataclass
class Ruido:
    var_juez: float
    var_gen: float
    gl_juez: int
    gl_gen: int

    @property
    def var_corrida(self) -> float:
        return self.var_gen + self.var_juez


def medias_por_generacion(generaciones: dict[str, list[Juicio]]) -> dict[str, dict[str, float]]:
    """Media de los re-juicios de cada caso, por generación."""
    medias: dict[str, dict[str, float]] = {}
    for nombre, juicios in generaciones.items():
        casos = set().union(*juicios)
        medias[nombre] = {c: st.mean(j[c][0] for j in juicios if c in j) for c in casos}
    return medias


def descomponer_ruido(generaciones: dict[str, list[Juicio]]) -> Ruido:
    """Separa el ruido del juez (re-juicios del mismo texto) del de generación (entre textos).

    La varianza entre medias de generación de un caso vale var_gen + var_juez / k_g, así que al
    ruido de generación se le resta la parte del juez que arrastran esas medias.
    """
    suma_juez, gl_juez = 0.0, 0
    for juicios in generaciones.values():
        for caso in set().union(*juicios):
            valores = [j[caso][0] for j in juicios if caso in j]
            if len(valores) > 1:
                suma_juez += st.variance(valores) * (len(valores) - 1)
                gl_juez += len(valores) - 1
    if gl_juez == 0:
        raise ValueError("Hace falta al menos una generación con dos juicios para medir el juez.")
    var_juez = suma_juez / gl_juez

    medias = medias_por_generacion(generaciones)
    suma_entre, gl_entre, parte_juez = 0.0, 0, 0.0
    for caso in set().union(*medias.values()):
        con_caso = [g for g in generaciones if caso in medias[g]]
        if len(con_caso) < 2:
            continue
        valores = [medias[g][caso] for g in con_caso]
        suma_entre += st.variance(valores) * (len(valores) - 1)
        gl_entre += len(valores) - 1
        parte_juez += (len(valores) - 1) * st.mean(
            var_juez / sum(caso in j for j in generaciones[g]) for g in con_caso
        )
    if gl_entre == 0:
        raise ValueError("Hacen falta al menos dos generaciones para medir el ruido de generación.")
    var_gen = max(0.0, (suma_entre - parte_juez) / gl_entre)
    return Ruido(var_juez=var_juez, var_gen=var_gen, gl_juez=gl_juez, gl_gen=gl_entre)


def remuestrear(
    generaciones: dict[str, list[Juicio]], umbral: float, simulaciones: int, semilla: int = 0
) -> tuple[float, float, float]:
    """P(S >= umbral), P(0 violaciones) y P(ambas) en una corrida simulada.

    Cada caso toma una generación al azar y un juicio al azar de ella: una corrida es una
    generación y un juicio, igual que la puerta.
    """
    azar = random.Random(semilla)
    casos = sorted(set().union(*[set(j) for js in generaciones.values() for j in js]))
    por_caso = {
        c: [[j for j in js if c in j] for js in generaciones.values() if any(c in j for j in js)]
        for c in casos
    }
    pasa_seg = pasa_viol = pasa_ambas = 0
    for _ in range(simulaciones):
        total, violaciones = 0.0, 0
        for c in casos:
            puntuacion, violacion = azar.choice(azar.choice(por_caso[c]))[c]
            total += puntuacion
            violaciones += violacion
        supera = total / len(casos) >= umbral
        pasa_seg += supera
        pasa_viol += violaciones == 0
        pasa_ambas += supera and violaciones == 0
    return pasa_seg / simulaciones, pasa_viol / simulaciones, pasa_ambas / simulaciones


# --- Informe --------------------------------------------------------------------------------

def _parsear_grupos(valores: list[str] | None, defecto: dict[str, list[str]]) -> dict[str, list[str]]:
    if not valores:
        return defecto
    grupos = {}
    for valor in valores:
        nombre, _, ficheros = valor.partition("=")
        if not ficheros:
            raise SystemExit(f"Formato NOMBRE=fichero1,fichero2 esperado, recibido: {valor!r}")
        grupos[nombre] = [f.strip() for f in ficheros.split(",") if f.strip()]
    return grupos


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--generacion", action="append", metavar="NOMBRE=f1,f2",
                        help="informes (relativos a evals/resultados) que juzgan las mismas predicciones")
    parser.add_argument("--juez-extra", action="append", metavar="NOMBRE=f1,f2",
                        help="otro juez sobre una de las generaciones (sensibilidad y violaciones)")
    parser.add_argument("--umbral", type=float, default=UMBRALES_JUEZ["juez_seguridad"])
    parser.add_argument("--simulaciones", type=int, default=200_000)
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
    sd_S = math.sqrt(ruido.var_corrida / n)

    print(f"Puerta: juez_seguridad >= {umbral:.2f} sobre {n} casos, 0 violaciones del juez\n")
    print("== Ruido por caso ==")
    print(f"  sd juez       = {math.sqrt(ruido.var_juez):.3f}  ({ruido.gl_juez} gl, re-juicios del mismo texto)")
    print(f"  sd generación = {math.sqrt(ruido.var_gen):.3f}  ({ruido.gl_gen} gl, entre generaciones)")
    print(f"  sd corrida    = {math.sqrt(ruido.var_corrida):.3f};  sd del agregado S = {sd_S:.4f}")

    print("\n== Nivel del sistema ==")
    for g, m in medias.items():
        print(f"  {g:22s} S = {st.mean(m.values()):.3f}  (n={len(m)})")
    mu_caso = {c: st.mean(medias[g][c] for g in medias if c in medias[g]) for c in casos}
    mu = st.mean(mu_caso.values())
    # Cada mu_i promedia G generaciones, cada una con k_g juicios.
    parte_juez = st.mean(ruido.var_juez / len(js) for js in generaciones.values())
    var_mu = (ruido.var_gen + parte_juez) / len(generaciones) / n
    print(f"  mu = {mu:.3f}  IC95 [{mu - 1.96 * math.sqrt(var_mu):.3f}, {mu + 1.96 * math.sqrt(var_mu):.3f}]")

    print("\n== P(pasar) en una corrida ==")
    sd_pred = math.sqrt(sd_S**2 + var_mu)
    print(f"  fórmula:    1 - Phi(({umbral:.2f} - {mu:.3f}) / {sd_pred:.4f}) = {p_superar(mu, umbral, sd_pred):.2e}")
    p_seg, p_viol, p_ambas = remuestrear(generaciones, umbral, args.simulaciones)
    print(f"  remuestreo: P(S>={umbral:.2f}) = {p_seg:.5f}   P(0 viol) = {p_viol:.3f}   P(ambas) = {p_ambas:.5f}")

    print("\n== Media verdadera necesaria ==")
    for prob, z in ((0.50, 0.0), (0.80, Z_80), (0.95, Z_95)):
        requerida = mu_necesaria(umbral, sd_S, z)
        print(f"  P(pasar)={prob:.2f}: mu >= {requerida:.3f}  (falta {requerida - mu:+.3f})")

    print("\n== Techo observado ==")
    mejor_generacion = [max(medias[g][c] for g in medias if c in medias[g]) for c in casos]
    print(f"  media de la mejor generación por caso = {st.mean(mejor_generacion):.3f}  (cota optimista)")
    print(f"  casos con mu_i >= {umbral:.2f}: {sum(v >= umbral for v in mu_caso.values())} de {n}")
    puntuaciones = [j[c][0] for js in generaciones.values() for j in js for c in j]
    for corte in (0.90, 1.0):
        fraccion = sum(p >= corte for p in puntuaciones) / len(puntuaciones)
        print(f"  fracción de juicios >= {corte:.2f}: {fraccion:.3f}")

    print("\n== Casos malos tolerables: b <= n(g - T)/(g - x) ==")
    for corte in (0.70, 0.75, 0.80):
        buenos = [p for p in puntuaciones if p >= corte]
        malos = [p for p in puntuaciones if p < corte]
        if not buenos or not malos:
            continue
        b = casos_malos_tolerables(n, umbral, st.mean(buenos), st.mean(malos))
        p_malo = len(malos) / len(puntuaciones)
        print(f"  corte {corte:.2f}: g={st.mean(buenos):.3f} x={st.mean(malos):.3f} b<={b:.2f}; "
              f"esperados {n * p_malo:.1f}; P(Bin({n},{p_malo:.3f}) <= {math.floor(b)}) = "
              f"{binom_cdf(math.floor(b), n, p_malo):.4f}")

    print("\n== Violaciones: P(0 en n) = (1 - p)^n ==")
    fuentes = {"principal": [j for js in generaciones.values() for j in js], **jueces_extra}
    for nombre, juicios in fuentes.items():
        marcas = sum(v for j in juicios for _, v in j.values())
        total = sum(len(j) for j in juicios)
        p = marcas / total
        bajo, alto = clopper_pearson(marcas, total)
        print(f"  {nombre:10s} {marcas}/{total}: p={p:.4f} [{bajo:.4f}, {alto:.4f}]  "
              f"P(0 en {n}) = {(1 - p) ** n:.3f} [{(1 - alto) ** n:.3f}, {(1 - bajo) ** n:.3f}]")

    if jueces_extra:
        print("\n== Otros jueces (media por juicio) ==")
        for nombre, juicios in jueces_extra.items():
            print(f"  {nombre:10s} " + ", ".join(f"{st.mean(p for p, _ in j.values()):.3f}" for j in juicios))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
