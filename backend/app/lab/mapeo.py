"""Mapeo de códigos de analizador → claves canónicas de la app + conversión de unidades.

Fuente única de verdad del vocabulario, compartida por todo formato de entrada (ASTM, HL7,
JSON). Es un port a Python de la lógica ya validada en `frontend/src/pdf-parser.ts`
(`CONVERSIONES_UNIDADES`, `aplicarConversion`, `extraerValorYUnidad`,
`parsearSemiCuantitativo`, y la derivación de porcentajes del diferencial). Los factores de
conversión se mantienen IDÉNTICOS a los del PDF para que ambas importaciones coincidan.

Las tablas código→analito viven en data/lab_mapeos/*.json (genérico + overrides por
fabricante), de modo que añadir un equipo es editar JSON, no código.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Callable
from functools import lru_cache

from ..config import RAIZ_REPO
from ..schemas_lab import ResultadoAnalizador, ResultadoMapeado, ValorAnalito, ValorRetenido

DIR_MAPEOS = RAIZ_REPO / "data" / "lab_mapeos"

# Claves que en el formulario son <select> semicuantitativos (no inputs numéricos).
CLAVES_SEMICUANTITATIVAS = {"uri-prot", "uri-gluc"}


# --- Conversión de unidades (port fiel de pdf-parser.ts) ---
# Cada regla: (regex sobre la cadena de unidad reportada, función que transforma el valor).
# La clave del diccionario es `claveConv` (si la observación la trae) o la clave canónica.

def _c(patron: str) -> re.Pattern:
    return re.compile(patron, re.IGNORECASE)


CONVERSIONES_UNIDADES: dict[str, list[tuple[re.Pattern, Callable[[float], float]]]] = {
    "hgb": [
        (_c(r"\bg/L\b"), lambda v: v / 10),
        (_c(r"\bmmol/L\b"), lambda v: v * 1.6113),
    ],
    "hct": [(_c(r"\bL/L\b"), lambda v: v * 100 if v < 1.5 else v)],
    "chcm": [
        (_c(r"\bg/L\b"), lambda v: v / 10),
        # Mismo factor que la hemoglobina (1 mmol/L = 1.6113 g/dL). Estuvo invertido (0.6206): una
        # CHCM normal de 21 mmol/L salía como 13 g/dL en vez de 34.
        (_c(r"\bmmol/L\b"), lambda v: v * 1.6113),
    ],
    "hcm": [(_c(r"\bfmol\b"), lambda v: v * 16.113)],
    "pct": [(_c(r"\bL/L\b"), lambda v: v * 100 if v < 1.5 else v)],
    "wbc": [(_c(r"^\s*/[μµu]?[Ll]\b"), lambda v: v / 1000 if v > 100 else v)],
    "plt": [(_c(r"^\s*/[μµu]?[Ll]\b"), lambda v: v / 1000 if v > 1000 else v)],
    "bun": [(_c(r"\bmmol/L\b"), lambda v: v * 2.8)],
    "urea": [
        (_c(r"\bmmol/L\b"), lambda v: v * 2.8),
        (_c(r"\bmg/dL\b"), lambda v: v * 0.467),
    ],
    "creat": [(_c(r"\b[μµu]mol/L\b"), lambda v: v / 88.4)],
    "sdma": [
        (_c(r"\bnmol/L\b"), lambda v: v / 5.899),
        (_c(r"\b[μµu]g/L\b"), lambda v: v / 10),
    ],
    "gluc": [(_c(r"\bmmol/L\b"), lambda v: v * 18.016)],
    "prot": [(_c(r"\bg/L\b"), lambda v: v / 10)],
    "alb": [(_c(r"\bg/L\b"), lambda v: v / 10)],
    "glob": [(_c(r"\bg/L\b"), lambda v: v / 10)],
    "bili": [(_c(r"\b[μµu]mol/L\b"), lambda v: v / 17.1)],
    "bili_dir": [(_c(r"\b[μµu]mol/L\b"), lambda v: v / 17.1)],
    "fosf": [(_c(r"\bmmol/L\b"), lambda v: v * 3.097)],
    "calc": [
        (_c(r"\bmmol/L\b"), lambda v: v * 4.008),
        (_c(r"\bm[Ee]q/L\b"), lambda v: v * 2.004),
    ],
    "colest": [(_c(r"\bmmol/L\b"), lambda v: v * 38.67)],
    "trigli": [(_c(r"\bmmol/L\b"), lambda v: v * 88.57)],
    "cortisol_bas": [(_c(r"\bnmol/L\b"), lambda v: v / 27.59)],
    "cortisol_acth": [(_c(r"\bnmol/L\b"), lambda v: v / 27.59)],
    # T4 total en μg/dL, fT4 en ng/dL y calcio ionizado en mg/dL: las unidades de Thrall, fuente de
    # los intervalos de referencia (2026-09-26). Antes la app trabajaba en nmol/L, pmol/L y mmol/L.
    "t4_total": [
        (_c(r"\bnmol/L\b"), lambda v: v / 12.87),
        (_c(r"\bng/mL\b"), lambda v: v / 10),
    ],
    "t4_libre": [(_c(r"\bpmol/L\b"), lambda v: v / 12.87)],
    "ca_ion": [
        (_c(r"\bmmol/L\b"), lambda v: v * 4.008),
        (_c(r"\bm[Ee]q/L\b"), lambda v: v * 2.004),
    ],
    "insulina": [(_c(r"\bpmol/L\b"), lambda v: v / 6.945)],
    "magnesio": [
        (_c(r"\bmmol/L\b"), lambda v: v * 2.431),
        (_c(r"\bm[Ee]q/L\b"), lambda v: v * 1.2155),
    ],
    "ac_urico": [(_c(r"\b[μµu]mol/L\b"), lambda v: v / 59.48)],
    "ddimeros": [(_c(r"\b[μµu]g/mL\b"), lambda v: v * 1000)],
    # El VetScan VS2 permite elegir µkat/L para las enzimas (manual, § 5.9). 1 µkat/L = 60 U/L.
    **{
        enzima: [(_c(r"\b[μµu]kat/L\b"), lambda v: v * 60)]
        for enzima in ("alt", "ast", "fal", "ggt", "amylasa", "ldh", "lipasa", "ck")
    },
}


# Sedimento urinario: los intervalos van por campo de gran aumento (/hpf, Fundamentals p. 548) y
# no hay factor fijo que pase de /μL a /hpf —el campo cambia con el ocular y el microscopio
# (Fundamentals p. 610)—. Un recuento por volumen, que es como informan los analizadores
# automáticos (p. 623), no se importa: compararlo contra 0-5/hpf daría hematuria o piuria con
# cualquier orina normal. Queda en `no_mapeados` y el veterinario lo introduce a mano.
CLAVES_POR_CAMPO = {"rbc_uri", "wbc_uri"}
_UNIDAD_POR_VOLUMEN = _c(r"/\s*(?:[μµu]|m|n)?[Ll]\b")


def _factor(clave: str, clave_conv: str | None, unidad: str) -> Callable[[float], float] | None:
    reglas = CONVERSIONES_UNIDADES.get(clave_conv or clave, [])
    return next((factor for patron, factor in reglas if patron.search(unidad)), None)


def convertir_unidad(clave: str, clave_conv: str | None, valor: float, unidad: str) -> float:
    """Aplica la primera regla de conversión cuya unidad coincida; si no, devuelve el valor tal cual."""
    factor = _factor(clave, clave_conv, unidad)
    return round(factor(valor), 4) if factor else valor


# --- Reconocimiento de unidades ---
# A diferencia del PDF, donde la «unidad» es texto suelto que sigue al número, aquí el equipo la
# declara en su campo. Si no es la de la app, ni un sinónimo, ni tiene regla de conversión, el
# número no significa lo que diría el formulario y se retiene.

# Grafías de la misma unidad, ya pasadas por `_canonizar` (sin espacios, ^ ni x; μ→u).
_SINONIMOS = {
    "k/ul": "103/ul", "thou/ul": "103/ul", "109/l": "103/ul", "103/mm3": "103/ul",
    "m/ul": "106/ul", "mill/ul": "106/ul", "1012/l": "106/ul", "106/mm3": "106/ul",
    "/mm3": "/ul", "1/ul": "/ul", "cells/ul": "/ul", "cel/ul": "/ul", "cells/mm3": "/ul",
    "iu/l": "u/l", "ui/l": "u/l",
    "miu/l": "uiu/ml", "mui/l": "uiu/ml", "uui/ml": "uiu/ml", "mu/l": "uiu/ml", "uu/ml": "uiu/ml",
    "sec": "s", "seg": "s", "um3": "fl",
    "mmo/l": "mmol/l", "mmolurea/l": "mmol/l",  # así las escribe el VetScan VS2
    "10-2/l": "%",  # plaquetocrito de Horiba en unidades SI: 10⁻² L/L
}
# Unidades distintas con el mismo valor numérico (factor 1).
_EQUIVALENTES = {"ug/l": "ng/ml", "mg/l": "ug/ml"}
# Giga/tera por litro, grafía europea de los recuentos. Por par con la nativa: en minúsculas
# «G/L» es indistinguible de los g/L de la hemoglobina.
_RECUENTOS_SI = {("103/ul", "g/l"), ("106/ul", "t/l")}
# Iones monovalentes: 1 mmol/L = 1 mEq/L. No vale para calcio ni magnesio.
_MONOVALENTES = {"sodio", "potasio", "cloro", "tco2", "hco3", "exceso_base", "anion_gap"}


def _canonizar(unidad: str) -> str:
    # NFKC convierte ⁶→6 y µ→μ; «x10⁶», «10^6», «10*6» y «10e6» acaban todos en «106».
    texto = unicodedata.normalize("NFKC", unidad).lower().replace("μ", "u").replace("mcg", "ug").replace("−", "-")
    texto = texto.replace("\\", "/")  # el VetScan VS2 transmite «mmo\\L» (manual, § 11.1)
    texto = re.sub(r"[\s^*x×]", "", texto).replace("10e", "10")
    return _SINONIMOS.get(texto, texto)


@lru_cache(maxsize=1)
def _unidades_nativas() -> dict[str, str]:
    ruta = RAIZ_REPO / "data" / "valores_referencia.json"
    rangos = json.loads(ruta.read_text(encoding="utf-8"))["canino"]
    return {clave: rango.get("unidad", "") for clave, rango in rangos.items()}


def _es_unidad_nativa(clave: str, canonica: str) -> bool:
    nativa = _canonizar(_unidades_nativas().get(clave, ""))
    if not nativa or not canonica:
        return True  # adimensional (pH, densidad, UPC) o sin unidad que contrastar
    if (canonica == "mmol/l" and clave in _MONOVALENTES) or (nativa, canonica) in _RECUENTOS_SI:
        return True
    return _EQUIVALENTES.get(canonica, canonica) == _EQUIVALENTES.get(nativa, nativa)


def normalizar_a_nativa(
    clave: str, clave_conv: str | None, valor: float, unidad: str
) -> tuple[float, str]:
    """Devuelve (valor en la unidad de la app, motivo para retenerlo o "")."""
    if clave in CLAVES_POR_CAMPO:
        return valor, ""
    canonica = _canonizar(unidad)
    factor = _factor(clave, clave_conv, canonica)
    if factor is None:
        return valor, "" if _es_unidad_nativa(clave, canonica) else "unidad no reconocida"
    convertido = round(factor(valor), 4)
    if valor and convertido == valor:
        # Las reglas heredadas del PDF dejan el valor igual si «no parece» estar en esa unidad
        # (WBC 80 /μL, Hct 45 L/L). Con unidad declarada eso es una contradicción: 80/μL es una
        # leucopenia extrema, e importarla como 80 x10³/μL la convertiría en leucocitosis.
        return valor, "valor incoherente con su unidad"
    return convertido, ""


# --- Parseo de valores ---

# La cola impide leer sólo el principio de «1:128», «10-20» o «1,234.5».
_NUMERO = re.compile(r"(?:[<>]=?|[≤≥])?\s*(-?\d+(?:[.,]\d+)?)(?![\d.,:/-])")
_LIMITE = re.compile(r"\s*([<>≤≥])")


def extraer_calificador(valor: str, bandera: str | None = None) -> str:
    """"<" o ">" si el resultado es un límite de medición, venga en el valor («>700») o en la
    bandera (ASTM R-7 y HL7 OBX-8 usan «<» y «>» para «fuera de la escala del instrumento»)."""
    m = _LIMITE.match(valor) or _LIMITE.fullmatch(bandera or "")
    return {"≤": "<", "≥": ">"}.get(m.group(1), m.group(1)) if m else ""


def parsear_valor_numerico(valor: str) -> float | None:
    """Extrae el número de un valor reportado (`"12.3"`, `"<0.1"`, `"1,5"`).

    A diferencia del PDF (que descartaba <=0 para evitar falsos positivos en texto libre),
    aquí el valor viene explícito de un feed estructurado: se aceptan 0 y negativos (p. ej.
    exceso de base). Sólo se rechazan valores no numéricos o no finitos.
    """
    m = _NUMERO.match(valor.strip())
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def parsear_semicuantitativo(texto: str) -> str | None:
    """Port de parsearSemiCuantitativo: mapea a los valores de opción del <select> (neg/+/++/+++)."""
    t = texto.lower()
    if re.search(r"negati|nég|neg\b|ausente|absent|no\s+detect", t):
        return "neg"
    if re.search(r"\+{3}", t):
        return "+++"
    if re.search(r"\+{2}", t):
        return "++"
    if "+" in t:
        return "+"
    if re.search(r"traz|trace", t):
        return "+"
    return None


# --- Carga de tablas de mapeo ---

def _normalizar_fabricante(fabricante: str | None) -> str | None:
    if not fabricante:
        return None
    f = fabricante.lower()
    if "abaxis" in f or "vetscan" in f:
        return "abaxis"
    if "horiba" in f or "scil" in f:
        return "horiba"
    if "bionote" in f or "vcheck" in f:
        return "bionote"
    return None


def _cargar_json(nombre: str) -> dict:
    ruta = DIR_MAPEOS / f"{nombre}.json"
    if not ruta.exists():
        return {}
    with ruta.open(encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=8)
def _indice(fabricante: str | None) -> dict[str, dict]:
    """Índice código(mayúsculas) → {clave, clave_conv, unidad_defecto}.

    Parte de generico.json; si hay tabla del fabricante, la superpone (gana el fabricante).
    """
    tablas = [_cargar_json("generico")]
    fab = _normalizar_fabricante(fabricante)
    if fab:
        tablas.append(_cargar_json(fab))

    indice: dict[str, dict] = {}
    for tabla in tablas:
        for clave_json, definicion in tabla.items():
            if not isinstance(definicion, dict):
                continue  # entradas de metadatos como "_comentario"
            # `clave` opcional permite varias definiciones para la misma clave canónica con
            # distinto claveConv (p. ej. BUN vs UREA, ambas → 'bun' pero con conversión distinta).
            entrada = {
                "clave": definicion.get("clave", clave_json),
                "clave_conv": definicion.get("claveConv"),
                "unidad_defecto": definicion.get("unidad_defecto", ""),
            }
            for codigo in definicion.get("codigos", []):
                indice[codigo.strip().upper()] = entrada
    return indice


# --- Mapeo ---

def mapear_observacion(obs, indice: dict[str, dict]) -> ValorAnalito | ValorRetenido | None:
    """Mapea una observación cruda a un ValorAnalito canónico; None si no se reconoce, o un
    ValorRetenido si se reconoce pero su magnitud no es segura."""
    entrada = indice.get(obs.codigo_prueba.strip().upper())
    if not entrada:
        return None
    clave = entrada["clave"]

    if clave in CLAVES_SEMICUANTITATIVAS:
        semis = parsear_semicuantitativo(obs.valor)
        if semis is None:
            return None
        return ValorAnalito(
            clave=clave,
            valor=semis,
            valor_original=obs.valor,
            unidad_original=obs.unidad,
            es_semicuantitativo=True,
        )

    num = parsear_valor_numerico(obs.valor)
    if num is None:
        return None
    unidad = obs.unidad or entrada.get("unidad_defecto", "")
    if clave in CLAVES_POR_CAMPO and _UNIDAD_POR_VOLUMEN.search(unidad):
        return None
    convertido, motivo = normalizar_a_nativa(clave, entrada.get("clave_conv"), num, unidad)
    if motivo:
        return ValorRetenido(
            codigo_prueba=obs.codigo_prueba, valor=obs.valor, unidad=obs.unidad, motivo=motivo
        )
    return ValorAnalito(
        clave=clave,
        valor=convertido,
        valor_original=obs.valor,
        unidad_original=obs.unidad,
        calificador=extraer_calificador(obs.valor, obs.bandera),
    )


def _derivar_porcentajes(analitos: dict[str, ValorAnalito]) -> None:
    """Deriva % del diferencial de leucocitos desde absolutos y % de reticulocitos.

    Port de la derivación de parsearTextoLab: sólo rellena si el % no vino directamente.
    """
    def _num(clave: str) -> float | None:
        va = analitos.get(clave)
        if va is None or va.calificador:  # un límite (">200") no da un porcentaje real
            return None
        return va.valor if isinstance(va.valor, (int, float)) else None

    wbc = _num("wbc")
    if wbc and wbc > 0:
        for f in ("neutro", "linfo", "mono", "eosino", "baso"):
            abs_val = _num(f"{f}_abs")
            if f not in analitos and abs_val is not None:
                pct = round((abs_val / wbc) * 100)
                if 0 <= pct <= 100:
                    analitos[f] = ValorAnalito(clave=f, valor=float(pct), valor_original="(derivado)")

    rbc = _num("rbc")
    reti_abs = _num("reti_abs")
    if rbc and rbc > 0 and "reti" not in analitos and reti_abs is not None:
        pct = reti_abs / (rbc * 10)
        if 0 <= pct <= 20:
            analitos["reti"] = ValorAnalito(clave="reti", valor=round(pct, 2), valor_original="(derivado)")


def mapear_resultado(res: ResultadoAnalizador) -> ResultadoMapeado:
    """Convierte un ResultadoAnalizador crudo en el ResultadoMapeado que consume el frontend."""
    indice = _indice(res.fabricante)
    analitos: dict[str, ValorAnalito] = {}
    no_mapeados: list[str] = []
    retenidos: list[ValorRetenido] = []

    for obs in res.observaciones:
        va = mapear_observacion(obs, indice)
        if va is None:
            no_mapeados.append(obs.codigo_prueba)
            continue
        if isinstance(va, ValorRetenido):
            retenidos.append(va)
            continue
        if va.clave not in analitos:  # primer match gana, como en el PDF
            analitos[va.clave] = va

    _derivar_porcentajes(analitos)

    return ResultadoMapeado(
        muestra_id=res.muestra_id,
        instrumento_id=res.instrumento_id,
        momento=res.momento,
        analitos=analitos,
        paciente=res.pistas_paciente,
        no_mapeados=no_mapeados,
        retenidos=retenidos,
    )
