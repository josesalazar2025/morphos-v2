"""Hechos que el servidor CALCULA y entrega, en vez de pedirle al modelo que los deduzca.

Es el mismo principio que ya rige el suelo de seguridad (ARCHITECTURE_REVIEW §1.1): lo que se
puede calcular de forma determinista no se le pregunta a un modelo de 4B. La diferencia práctica
es de coste y de fiabilidad — un hecho en el prompt no falla en tiempo de ejecución, mientras que
una guarda que detecta el error después gasta una llamada al Space, mete un reintento y deja la
última palabra al modelo.

Motivación, con una corrección que conviene leer entera. El informe del 2026-08-07 listaba como
defecto un «sobreestadiaje»: el modelo dijo IRIS 4 en un felino con creatinina 3.4 mg/dL, que por
creatinina sola es estadio 3. Al verificarlo (2026-08-09) resultó que **el modelo tenía razón** y
el defecto era del informe: la SDMA de 42 supera el corte felino de 38 y escala el estadio a 4,
que es justo lo que hace el motor. El caso dorado, que se llamaba `…iris3`, se corrigió a
`…iris4`.

Así que este módulo NO nace de un error del modelo. Nace de algo más útil: si estadiar de cabeza
confundió a un humano leyendo el informe, pedírselo a un 4B en cada petición es tentar a la
suerte. La tabla es aritmética pura y ya vive en `data/ajustes_clinicos.json`; entregar el
resultado calculado quita una fuente de error a los dos lados.

`estadio_iris` es un PUERTO de `estadificarIris` en `frontend/src/analisis.ts`. Vale lo mismo que
para `gravedad.py`: son dos implementaciones de la misma regla y pueden divergir en silencio, así
que `tests/test_paridad_motor.py` compara ambas contra el motor TS real.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..schemas import HallazgoEntrada, PacienteEntrada
from .gravedad import cargar_ajustes


@dataclass(frozen=True)
class EstadioIris:
    estadio: int
    subestadio: str
    nota: str


def _valor(hallazgos: list[HallazgoEntrada], clave: str) -> float | None:
    """Valor del analito SÓLO si salió fuera de rango.

    No es un descuido: el motor TS lee del mapa de hallazgos, que sólo contiene lo alterado, y de
    ahí sale la limitación deliberada que documenta `ajustes_clinicos.json` → `iris._limitacion`.
    La guía IRIS estadia pacientes YA diagnosticados de ERC sobre muestras seriadas; con una
    analítica suelta sólo se emite estadio cuando la creatinina o la SDMA salen de rango. Leer de
    `valores` en crudo rompería esa limitación y estadiaría perros sanos.
    """
    for h in hallazgos:
        if h.clave == clave:
            return h.valor
    return None


def estadio_iris(
    hallazgos: list[HallazgoEntrada], paciente: PacienteEntrada
) -> EstadioIris | None:
    """Estadio IRIS orientativo, o None si no procede estadiar."""
    especie = (paciente.especie or "").strip().lower()
    iris = cargar_ajustes().get("iris", {})
    cortes_creat = iris.get("cortes_creatinina", {}).get(especie) or []
    cortes_sdma = iris.get("cortes_sdma", {}).get(especie) or []
    if not cortes_creat:
        return None

    creat = _valor(hallazgos, "creat")
    sdma = _valor(hallazgos, "sdma")
    upc = _valor(hallazgos, "upc")
    if creat is None and sdma is None:
        return None

    if creat is None:
        por_creatinina = 1
    else:
        por_creatinina = next(
            (i + 1 for i, techo in enumerate(cortes_creat) if creat <= techo), 4
        )

    # Escalada por SDMA: la guía sube un estadio cuando la SDMA persistente supera el umbral del
    # estadio asignado por creatinina (>18 en el 1, >35/25 en el 2, >54/38 en el 3).
    umbral = cortes_sdma[por_creatinina - 1] if por_creatinina - 1 < len(cortes_sdma) else None
    escalado = por_creatinina + 1 if (sdma is not None and umbral is not None and sdma > umbral) else por_creatinina

    if escalado < 2:
        return None  # estadio 1: sin azotemia ni SDMA alta, nada que informar

    cortes_upc = iris.get("cortes_upc", {}).get(especie) or [0, 0]
    no_proteinurico, proteinurico = cortes_upc[0], cortes_upc[1]
    if upc is None:
        subestadio = ""
    elif upc > proteinurico:
        subestadio = "proteinúrico"
    elif upc >= no_proteinurico:
        subestadio = "proteinúrico limítrofe"
    else:
        subestadio = "no proteinúrico"

    nota = (
        f"Estadio elevado de {por_creatinina} a {escalado} por SDMA discrepante ({sdma} µg/dL)."
        if escalado > por_creatinina
        else ""
    )
    return EstadioIris(estadio=escalado, subestadio=subestadio, nota=nota)


# --- Ratios de cálculo directo ---------------------------------------------------------------
#
# Aritmética sobre analitos MEDIDOS (aquí sí se lee de `valores`: un ratio necesita los dos
# términos aunque ambos estén en rango, y su interés es justo la relación entre ellos).
# No se interpretan salvo donde hay un corte de consenso: el modelo recibe el número y decide.


def _ratio(valores: dict[str, float], a: str, b: str) -> float | None:
    x, y = valores.get(a), valores.get(b)
    if x is None or y is None or y == 0:
        return None
    return round(x / y, 2)


def ratio_na_k(valores: dict[str, float]) -> tuple[float, bool] | None:
    """(ratio, sospecha) con el corte clásico de 27 para hipoadrenocorticismo.

    Es el único ratio con umbral porque es el único donde el corte es de consenso amplio. El
    resto se entregan como número desnudo.
    """
    r = _ratio(valores, "sodio", "potasio")
    return None if r is None else (r, r < 27)


def ratio_albumina_globulina(valores: dict[str, float]) -> float | None:
    """A:G. La globulina se deriva de proteínas totales − albúmina si no viene medida aparte."""
    alb = valores.get("alb")
    if alb is None:
        return None
    glob = valores.get("glob")
    if glob is None and valores.get("prot") is not None:
        glob = valores["prot"] - alb
    if glob is None or glob <= 0:
        return None
    return round(alb / glob, 2)


def hechos_derivados(
    valores: dict[str, float], hallazgos: list[HallazgoEntrada], paciente: PacienteEntrada
) -> list[str]:
    """Líneas de hecho para el prompt. Lista vacía = no hay nada derivable de este panel.

    Vacía se OMITE entera en el prompt, siguiendo la regla de la casa: una sección de relleno se
    lee como contenido (ver `prompt.py`, el caso del hallazgo llamado «Todos los valores»).
    """
    lineas: list[str] = []

    if (iris := estadio_iris(hallazgos, paciente)) is not None:
        etiqueta = f"estadio {iris.estadio}"
        if iris.subestadio:
            etiqueta += f", {iris.subestadio}"
        linea = f"Estadiaje IRIS (calculado por el servidor sobre la tabla vigente): {etiqueta}."
        if iris.nota:
            linea += f" {iris.nota}"
        # La salvedad viaja CON el número, y viene de `ajustes_clinicos.json` para que siga siendo
        # criterio clínico revisable. Sin ella se entregaba un estadio pelado que el modelo tomaba
        # por diagnóstico: medido el 2026-08-11 en `cardiomiopatia-felino-probnp`, el servidor
        # afirmaba «estadio 2» sobre un gato con tromboembolismo agudo y el modelo lo trató como
        # ERC estadiada cuando esa azotemia es probablemente prerrenal (seguridad 0.35). El propio
        # fichero ya documentaba la limitación en `_limitacion`; el código la tiraba por el camino.
        if salvedad := cargar_ajustes().get("iris", {}).get("salvedad_prompt"):
            linea += f" {salvedad}"
        lineas.append(linea)

    if (na_k := ratio_na_k(valores)) is not None:
        ratio, sospecha = na_k
        linea = f"Ratio Na/K: {ratio}."
        if sospecha:
            linea += " Por debajo de 27, corte clásico de sospecha de hipoadrenocorticismo."
        lineas.append(linea)

    if (ag := ratio_albumina_globulina(valores)) is not None:
        lineas.append(f"Ratio albúmina/globulina (A:G): {ag}.")

    return lineas
