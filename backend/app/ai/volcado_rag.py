"""Detección de literatura del RAG copiada literalmente en la salida clínica.

Medido el 2026-08-07 en `anemia-ferropenica-canino`: el **27 % de la respuesta** era texto del
libro copiado tal cual —en inglés, con etiquetas `<sup>`, hablando de Akitas y potros—, injertado
a partir del 22 % del documento; después la prosa recuperaba el español y terminaba bien. No es
una respuesta truncada: es un trozo del corpus dentro de un informe que va a leer un veterinario.

Frecuencia y severidad son cosas distintas y conviene no mezclarlas: **1 caso de 30** (3 %), pero
cuando pasa se lleva más de un cuarto del documento.

Se actúa por tres motivos, y el segundo es el menos evidente:

1. Incumple una regla que el prompt ya da por sentada («Responde SIEMPRE en español»).
2. **Engaña a las demás guardas.** La de normalidad adjetiva salta en ese caso por la frase
   «even though the MCV is normal», que sale del fragmento y no habla del paciente. Un volcado sin
   detectar convierte las otras guardas en ruido y gasta reintentos en corregir al libro.
3. Es de lo más barato de detectar: no hace falta semántica, basta el idioma y el marcado.

Detectar por IDIOMA y MARCADO, y no por solapamiento literal con los fragmentos enviados, es
deliberado: no exige acarrear los fragmentos hasta la guarda y sigue funcionando si el modelo
parafrasea el libro en inglés en vez de copiarlo carácter a carácter.
"""

from __future__ import annotations

import re

from ..config import obtener_config

# Partículas funcionales inglesas. Dos criterios en la elección:
#
# 1. FUNCIONALES, no clínicas. «shift», «buffy coat» o «saddle thrombus» aparecen legítimamente en
#    prosa veterinaria en español; «the», «which» o «because» no aparecen nunca.
# 2. SIN homógrafos en español. Quedan fuera «a», «no», «en», «con», «de», «la», «son», «para» y
#    «sin», que son palabras españolas corrientes, y también «can» —que en español es perro y en
#    un texto veterinario no es una coincidencia improbable—.
#
# Una oración de prosa española da 0 coincidencias; un párrafo copiado del corpus da diez o más,
# así que el umbral no necesita afinarse: la separación entre las dos poblaciones es enorme.
_PARTICULAS_EN = re.compile(
    r"\b(the|of|and|in|is|are|was|were|be|been|being|has|have|had|"
    r"that|this|these|those|they|it|its|which|who|what|when|where|"
    r"with|from|for|but|not|or|as|at|by|to|into|about|"
    r"than|then|such|also|most|some|other|both|each|"
    r"after|before|between|during|through|under|over|while|"
    r"because|although|however|may|might|should|would|could)\b",
    re.IGNORECASE,
)

# Marcado propio del corpus: llamadas de referencia en superíndice, rangos de página. Nada de esto
# lo produce el modelo por su cuenta al redactar en español.
_MARCADO_CORPUS = re.compile(r"</?sup>|\bpp?\.\s?\d{2,4}\b|\b\d{2,4}[–-]\d{2,4}\)")

_ORACIONES = re.compile(r"(?<=[.!?])\s+|\n+")

# Umbrales. Una oración corta con dos partículas puede ser una cita puntual entrecomillada; el
# volcado real son párrafos enteros. Se prefiere el falso negativo, como en el resto de guardas.
_LARGO_MINIMO = 60
_PARTICULAS_MINIMAS = 4


def _es_volcado(oracion: str) -> bool:
    if len(oracion) < _LARGO_MINIMO:
        return False
    if _MARCADO_CORPUS.search(oracion):
        return True
    return len(_PARTICULAS_EN.findall(oracion)) >= _PARTICULAS_MINIMAS


def volcado_de_literatura(texto: str) -> list[str]:
    """Oraciones de la salida que son literatura copiada, no interpretación del paciente.

    Devuelve el texto de cada una (recortado) para poder nombrárselas al modelo en el reintento:
    igual que con los analitos inventados, repetir el mismo prompt devuelve la misma respuesta, y
    lo único que cambia la salida es cambiar la entrada.
    """
    if not texto or not obtener_config().guarda_volcado_rag:
        return []
    return [o.strip()[:160] for o in _ORACIONES.split(texto) if _es_volcado(o.strip())]


def descartar_volcado(texto: str) -> str:
    """Quita las oraciones volcadas y deja el resto.

    Suelo de último recurso, sólo si el volcado sobrevive al reintento. Aquí SÍ se borra, a
    diferencia de la prescripción —donde se antepone un encuadre porque mutilar prosa clínica es
    peor que enmarcarla—: esto no es prosa clínica sobre el paciente, es un párrafo de un libro en
    otro idioma. Dejarlo dentro no informa a nadie y ensucia el documento.
    """
    if not obtener_config().guarda_volcado_rag:
        return texto
    conservadas = [o for o in _ORACIONES.split(texto) if not _es_volcado(o.strip())]
    return " ".join(o.strip() for o in conservadas if o.strip())
