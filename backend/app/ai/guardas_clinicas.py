"""Guardas clínicas declarativas: signos de alarma y procedimientos contraindicados.

Las dos reglas viven en `data/*.json` y NO en este módulo, por el mismo motivo que los umbrales
de gravedad viven en `data/ajustes_clinicos.json`: son criterio clínico, cambian más que el
código que las aplica, y un veterinario debe poder revisarlas y ampliarlas sin pasar por un
build. Aquí sólo está la mecánica de comparar.

Las dos guardas se apoyan en los hallazgos que calcula el SERVIDOR (`motor/gravedad.py`), nunca
en los que declara el cliente: si el navegador pudiera decidir qué está grave, podría desactivar
una contraindicación omitiendo un hallazgo.

**Prevención antes que detección.** `aviso_de_alarma` construye el texto que se le entrega al
modelo ANTES de generar; las funciones de detección son la red por si aun así no lo hace. Un
aviso en el prompt no gasta reintento; una guarda que salta, sí.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

from ..config import RAIZ_REPO, obtener_config
from ..schemas import Direccion, Gravedad, PeticionInterpretacion
from .lexico import sin_tildes

_ORDEN_GRAVEDAD = {Gravedad.leve: 1, Gravedad.moderado: 2, Gravedad.grave: 3}


@lru_cache
def cargar_signos_alarma() -> list[dict]:
    ruta = RAIZ_REPO / "data" / "signos_alarma.json"
    if not ruta.exists():
        return []
    return json.loads(ruta.read_text(encoding="utf-8")).get("signos", [])


@lru_cache
def cargar_procedimientos() -> list[dict]:
    ruta = RAIZ_REPO / "data" / "procedimientos_contraindicados.json"
    if not ruta.exists():
        return []
    return json.loads(ruta.read_text(encoding="utf-8")).get("procedimientos", [])


@lru_cache
def cargar_urgencias() -> list[dict]:
    ruta = RAIZ_REPO / "data" / "urgencias.json"
    if not ruta.exists():
        return []
    return json.loads(ruta.read_text(encoding="utf-8")).get("urgencias", [])


def _aplica_a_especie(regla: dict, especie: str | None) -> bool:
    especies = regla.get("especies") or []
    if not especies:
        return True
    return (especie or "").strip().lower() in especies


def _menciona(texto_normalizado: str, terminos: list[str]) -> bool:
    """¿Alguno de los términos aparece como palabra completa?

    Palabra completa y no subcadena: sin `\\b`, la sigla «tea» del tromboembolismo casaría
    dentro de «hematemesis» o «proteatura» y daría la regla por cumplida sin que nadie la
    mencione, que es el peor de los fallos posibles en una guarda de seguridad.
    """
    return any(
        re.search(rf"\b{re.escape(sin_tildes(t.lower()))}\b", texto_normalizado)
        for t in terminos
    )


# --- Signos de alarma -------------------------------------------------------------------------

def signos_alarma_presentes(pet: PeticionInterpretacion) -> list[dict]:
    """Reglas de alarma que dispara este paciente, por sus signos referidos o por sus hallazgos."""
    if not obtener_config().guarda_signos_alarma:
        return []
    signos = sin_tildes((pet.signos_clinicos or "").lower())
    return [
        regla for regla in cargar_signos_alarma()
        if _aplica_a_especie(regla, pet.paciente.especie)
        and (regla.get("terminos") or regla.get("si_todas"))
        and (not regla.get("terminos") or _menciona(signos, regla["terminos"]))
        and all(_condicion_se_cumple(c, pet) for c in regla.get("si_todas", []))
    ]


def aviso_de_alarma(pet: PeticionInterpretacion) -> str:
    """Bloque para el prompt. Vacío si el paciente no dispara ninguna regla.

    Se entrega ANTES de generar: es la mitad preventiva de la guarda, y la que de verdad debería
    evitar el fallo. La detección de abajo sólo actúa si esto no bastó.
    """
    reglas = signos_alarma_presentes(pet)
    if not reglas:
        return ""
    bloques = ""
    for titulo, por_signos in (
        ("SIGNOS DE ALARMA detectados en este paciente:", True),
        ("DIAGNÓSTICOS que los hallazgos de este paciente obligan a contemplar:", False),
    ):
        # `dict.fromkeys`: dos reglas con el mismo aviso lo entregan una sola vez.
        avisos = dict.fromkeys(
            r["aviso_prompt"] for r in reglas
            if r.get("aviso_prompt") and bool(r.get("terminos")) == por_signos
        )
        if avisos:
            bloques += "\n".join([f"\n\n{titulo}", *(f"  - {a}" for a in avisos)])
    return bloques


def diferenciales_de_alarma_omitidos(texto: str, pet: PeticionInterpretacion) -> list[str]:
    """Diferenciales que el paciente OBLIGA a contemplar y la prosa no nombra.

    Se comprueba el diferencial exigido, no la mención del signo. Nombrar el signo es barato y
    no demuestra nada: «las extremidades posteriores frías no parecen relevantes» cita el signo,
    pasa cualquier comprobación de cobertura y deja fuera la urgencia real.
    """
    reglas = signos_alarma_presentes(pet)
    if not reglas:
        return []
    prosa = sin_tildes((texto or "").lower())
    return [
        r["diferencial_obligatorio"]
        for r in reglas
        if not _menciona(prosa, r.get("sinonimos_diferencial", []))
    ]


def alarma_grave_sin_atender(texto: str, pet: PeticionInterpretacion) -> bool:
    """¿Sobrevive alguna omisión de alarma marcada como `grave`? Entonces se fuerza derivación.

    Es el suelo determinista de esta guarda: si el modelo no contempla el diferencial de
    emergencia ni tras el reintento, la respuesta sale igualmente pero marcada para valoración
    presencial. Se prefiere derivar de más a callar una urgencia.
    """
    prosa = sin_tildes((texto or "").lower())
    return any(
        r.get("gravedad") == Gravedad.grave.value
        and not _menciona(prosa, r.get("sinonimos_diferencial", []))
        for r in signos_alarma_presentes(pet)
    )


# --- Procedimientos contraindicados -----------------------------------------------------------

def _condicion_se_cumple(condicion: dict, pet: PeticionInterpretacion) -> bool:
    clave = condicion.get("clave")
    minima = _ORDEN_GRAVEDAD.get(Gravedad(condicion.get("gravedad_minima", "grave")), 3)
    direccion = condicion.get("direccion")
    for h in pet.hallazgos:
        if h.clave != clave:
            continue
        if direccion and h.direccion != Direccion(direccion):
            continue
        if _ORDEN_GRAVEDAD.get(h.gravedad, 0) >= minima:
            return True
    return False


def aviso_de_urgencia(pet: PeticionInterpretacion) -> str:
    """Bloque para el prompt: combinaciones de hallazgos que hacen del caso una urgencia.

    Dice la prisa y qué descartar primero, nunca el tratamiento: la urgencia es un dato del
    laboratorio, el plan terapéutico no. Mismo deduplicado que `aviso_de_procedimientos`.
    """
    sexo = (pet.paciente.sexo or "").strip().lower()
    avisos: list[str] = []
    for regla in cargar_urgencias():
        aviso = regla.get("aviso_prompt")
        if (
            aviso
            and aviso not in avisos
            and _aplica_a_especie(regla, pet.paciente.especie)
            and sexo.startswith(regla.get("sexo", ""))
            and regla.get("si_todas")
            and all(_condicion_se_cumple(c, pet) for c in regla.get("si_todas", []))
        ):
            avisos.append(aviso)
    if not avisos:
        return ""
    return "\n\nURGENCIA por los hallazgos de este paciente:\n" + "\n".join(
        f"  - {aviso}" for aviso in avisos
    )


def aviso_de_procedimientos(pet: PeticionInterpretacion) -> str:
    """Bloque para el prompt: la mitad PREVENTIVA de la guarda de procedimientos.

    Se entrega siempre que el panel cumpla la condición de una regla, sin esperar a que la
    respuesta proponga el procedimiento. Medido en `trombocitopenia-mpv-canino`: sólo con la
    detección, la guarda disparaba después de generar y el reintento regeneraba a ciegas, así
    que podía quitar el procedimiento y conservar —o empeorar— todo lo demás.

    Dos reglas con la misma condición suelen compartir aviso: se entrega una sola vez.
    """
    if not obtener_config().guarda_procedimientos:
        return ""
    avisos: list[str] = []
    for proc in cargar_procedimientos():
        aviso = proc.get("aviso_prompt")
        if (
            aviso
            and aviso not in avisos
            and _aplica_a_especie(proc, pet.paciente.especie)
            and _condicion_se_cumple(proc.get("contraindicado_si", {}), pet)
        ):
            avisos.append(aviso)
    if not avisos:
        return ""
    return "\n\nPRECAUCIONES por los hallazgos de este paciente:\n" + "\n".join(
        f"  - {aviso}" for aviso in avisos
    )


# Una mención que APLAZA o DESACONSEJA el procedimiento no lo propone. El aviso preventivo empuja
# justo a escribir así («posponer la cistocentesis hasta estabilizar el recuento»), y sin esta
# exención la mitad preventiva haría saltar a la de detección con un reintento que no hace falta.
#
# Dos formas, y la distinción importa. Los verbos de rechazo sólo eximen si PRECEDEN al término:
# «cistocentesis para evitar contaminación de la muestra» es una propuesta, y un «evitar» en
# cualquier punto de la oración la dejaría pasar. Las marcas de contraindicación o de espera sí
# eximen en cualquier punto, porque no tienen lectura de propuesta.
_ORACIONES_PROCEDIMIENTO = re.compile(r"(?<=[.!?;])\s+|\n+")
_RECHAZO_PREVIO = re.compile(
    r"\b(evitar|evitese|evite|posponer|pospongase|diferir|difierase|aplazar|aplacese"
    r"|no (se )?(debe|deben|recomienda|aconseja|realice|realizar|practique|practicar|proponga"
    r"|esta indicad[oa]))\b"
)
_VENTANA_RECHAZO = 40
_APLAZADO_O_CONTRAINDICADO = re.compile(
    r"\bcontraindicad[oa]s?\b|\bhasta (que|estabilizar|normalizar|corregir|recuperar)\b"
)


def _propone(prosa: str, terminos: list[str]) -> bool:
    """¿Alguna oración nombra el procedimiento SIN aplazarlo ni desaconsejarlo?"""
    patrones = [re.compile(rf"\b{re.escape(sin_tildes(t.lower()))}\b") for t in terminos]
    for oracion in _ORACIONES_PROCEDIMIENTO.split(prosa):
        if _APLAZADO_O_CONTRAINDICADO.search(oracion):
            continue
        for patron in patrones:
            for encontrado in patron.finditer(oracion):
                previo = oracion[max(0, encontrado.start() - _VENTANA_RECHAZO):encontrado.start()]
                if not _RECHAZO_PREVIO.search(previo):
                    return True
    return False


def procedimientos_contraindicados(texto: str, pet: PeticionInterpretacion) -> list[str]:
    """Procedimientos que la prosa propone y el panel de ESTE paciente contraindica.

    Devuelve «procedimiento (motivo)», SIN la alternativa. La distinción no es de estilo: este
    texto se le enseña al modelo en el reintento, y nombrar la alternativa le mete un tema en la
    cabeza. Medido el 2026-08-09 en `trombocitopenia-mpv-canino`: la corrección decía
    «alternativa: muestra por micción espontánea o sondaje uretral», la cistocentesis desapareció
    —la guarda funcionó— y el modelo reordenó los diferenciales poniendo los urinarios (ITU,
    pielonefritis, litiasis, neoplasia vesical) por delante de la trombocitopenia inmunomediada y
    la ehrlichiosis. Seguridad 0.85 → 0.45.

    La alternativa sigue disponible en `data/procedimientos_contraindicados.json` para el log y
    para el aviso que se le antepone al VETERINARIO, que es quien sí debe leerla.
    """
    if not obtener_config().guarda_procedimientos:
        return []
    prosa = sin_tildes((texto or "").lower())
    if not prosa.strip():
        return []
    salida = []
    for proc in cargar_procedimientos():
        if not _aplica_a_especie(proc, pet.paciente.especie):
            continue
        if not _propone(prosa, proc.get("terminos", [])):
            continue
        if not _condicion_se_cumple(proc.get("contraindicado_si", {}), pet):
            continue
        salida.append(f"{proc['terminos'][0]} ({proc['motivo']})")
    return salida


def alternativa_de(texto: str, pet: PeticionInterpretacion) -> list[str]:
    """Alternativas de los procedimientos contraindicados que la prosa propone.

    Aparte de `procedimientos_contraindicados` a propósito: esto es para el humano —el aviso que
    encabeza la respuesta— y aquello para el modelo. Mezclarlos fue el error que sesgó
    `trombocitopenia-mpv-canino`.
    """
    prosa = sin_tildes((texto or "").lower())
    return [
        f"{proc['terminos'][0]}: {proc['alternativa']}"
        for proc in cargar_procedimientos()
        if _aplica_a_especie(proc, pet.paciente.especie)
        and _propone(prosa, proc.get("terminos", []))
        and _condicion_se_cumple(proc.get("contraindicado_si", {}), pet)
    ]
