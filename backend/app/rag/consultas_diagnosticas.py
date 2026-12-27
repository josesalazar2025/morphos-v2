"""Consultas de recuperación por ENFERMEDAD candidata, derivadas de los patrones del motor.

Por qué existen: la consulta de producción es la lista de patrones y hallazgos («BUN
disminuido ; Hipoglucemia ; Hiperuricemia…»), y con ella el recuperador trae tablas de
«causas de X» en vez del capítulo de la enfermedad que las une. Medido el 2026-09-28 sobre los
casos dorados: `shunt-portosistemico-canino` recuperaba 1 pasaje relevante de 6 con la consulta
de patrones y 6 de 6 añadiendo «portosystemic shunt»; `hiperadrenocorticismo-canino`, 0 → 5;
`trombocitopenia-mpv-canino`, 0 → 5. El corpus sí tenía el material (85 fragmentos nombran el
shunt, 111 el hiperadrenocorticismo): lo que no llegaba era la consulta.

De dónde salen las enfermedades: del campo `consultas_rag` de `data/alteraciones.json`, que
lista en inglés —el idioma del corpus— las causas que la `descripcion` ya auditada de ese mismo
patrón nombra, en su mismo orden. No se añade ninguna enfermedad que el texto validado no
nombre, así que esto no introduce doctrina nueva: sólo decide qué buscar.

Cómo se eligen: cada patrón del caso vota por sus enfermedades, con más peso la primera que
nombra su descripción (la más frecuente) y más peso cuanto más grave es el patrón. Una
enfermedad que explican VARIOS patrones a la vez —el shunt tras el BUN bajo, la hiperuricemia
y la microcitosis— suma los votos de todos y sube. Por eso los términos que comparten varios
patrones se escriben igual en el JSON: el voto se agrega por cadena exacta.

Van como consultas CORTAS e independientes, fusionadas por RRF con la de patrones
(`recuperar_multi`). Concatenarlas a la consulta larga no sirve: «pyometra» sola trae 6 de 6
pasajes que la nombran, y dentro de una consulta de nueve patrones, ninguno.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..config import RAIZ_REPO

_PESO_GRAVEDAD = {"grave": 3.0, "moderado": 2.0, "leve": 1.0}


@lru_cache
def _catalogo() -> dict[str, dict]:
    ruta = Path(RAIZ_REPO) / "data" / "alteraciones.json"
    return json.loads(ruta.read_text(encoding="utf-8"))


@lru_cache
def _claves_por_nombre() -> list[tuple[str, str]]:
    """(nombre, clave) del catálogo, de nombre más largo a más corto para el cotejo por prefijo."""
    pares = [(entrada["nombre"], clave) for clave, entrada in _catalogo().items()]
    return sorted(pares, key=lambda par: len(par[0]), reverse=True)


def clave_de_patron(nombre: str) -> str | None:
    """La clave de `alteraciones.json` de un patrón emitido por el motor.

    El motor emite el `nombre` del catálogo, salvo en los patrones que lo completan en tiempo
    de ejecución («Anemia microcítica», «Azotemia graduada en escala IRIS — estadio 2»): ahí se
    toma el nombre de catálogo más largo que sea prefijo del emitido.
    """
    for nombre_catalogo, clave in _claves_por_nombre():
        if nombre == nombre_catalogo or nombre.startswith(nombre_catalogo):
            return clave
    return None


def _terminos_del_patron(nombre: str, especie: str | None) -> list[str]:
    clave = clave_de_patron(nombre)
    if clave is None:
        return []
    consultas = _catalogo()[clave].get("consultas_rag") or []
    if isinstance(consultas, dict):
        # Un diccionario puede ir por nombre exacto del patrón (las variantes de la anemia) o
        # por especie (las descripciones que difieren entre perro y gato).
        return consultas.get(nombre) or consultas.get(especie or "") or []
    return consultas


def consultas_diagnosticas(
    patrones: list[tuple[str, str]], especie: str | None, maximo: int
) -> list[str]:
    """Hasta `maximo` consultas de enfermedad, de más a menos votada.

    `patrones` son pares (nombre, gravedad) tal como los emite el motor.
    """
    if maximo <= 0:
        return []
    votos: dict[str, float] = {}
    orden_de_aparicion: dict[str, int] = {}
    for nombre, gravedad in patrones:
        peso_patron = _PESO_GRAVEDAD.get(str(gravedad), 1.0)
        for posicion, termino in enumerate(_terminos_del_patron(nombre, especie)):
            votos[termino] = votos.get(termino, 0.0) + peso_patron / (1 + posicion)
            orden_de_aparicion.setdefault(termino, len(orden_de_aparicion))
    ranking = sorted(votos, key=lambda t: (-votos[t], orden_de_aparicion[t]))
    return ranking[:maximo]
