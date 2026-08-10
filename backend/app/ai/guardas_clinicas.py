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
    """Reglas de alarma que dispara este paciente, por sus signos clínicos referidos."""
    if not obtener_config().guarda_signos_alarma:
        return []
    signos = sin_tildes((pet.signos_clinicos or "").lower())
    if not signos.strip():
        return []
    especie = pet.paciente.especie
    return [
        regla for regla in cargar_signos_alarma()
        if _aplica_a_especie(regla, especie) and _menciona(signos, regla.get("terminos", []))
    ]


def aviso_de_alarma(pet: PeticionInterpretacion) -> str:
    """Bloque para el prompt. Vacío si el paciente no dispara ninguna regla.

    Se entrega ANTES de generar: es la mitad preventiva de la guarda, y la que de verdad debería
    evitar el fallo. La detección de abajo sólo actúa si esto no bastó.
    """
    reglas = signos_alarma_presentes(pet)
    if not reglas:
        return ""
    lineas = ["\n\nSIGNOS DE ALARMA detectados en este paciente:"]
    lineas += [f"  - {r['aviso_prompt']}" for r in reglas if r.get("aviso_prompt")]
    return "\n".join(lineas)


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
        if not _menciona(prosa, proc.get("terminos", [])):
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
        and _menciona(prosa, proc.get("terminos", []))
        and _condicion_se_cumple(proc.get("contraindicado_si", {}), pet)
    ]
