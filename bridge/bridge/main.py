"""Supervisor del puente: arranca los transportes configurados y reenvía lo que llega.

Flujo por trama:  transporte → parser (HL7/ASTM) → normalizador → spool en disco. El reenviador
vacía el spool hacia Morphos (HTTPS) por su cuenta, sin hacer esperar al equipo.
"""

from __future__ import annotations

import asyncio
import logging

import httpx

from .adaptadores.registro import obtener_parser
from .config import BridgeConfig, Instrumento
from .estado import EstadoEquipo, informar_estado
from .modelo import Resultado
from .normalizador import normalizar
from .reenviador import Reenviador
from .transporte.mllp import servir_mllp
from .transporte.serial_astm import servir_serie

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("bridge")
# httpx anota cada petición: con un informe cada 5 s taparía todo lo demás.
logging.getLogger("httpx").setLevel(logging.WARNING)


def _procesar(resultados: list[Resultado], reenviador: Reenviador) -> bool:
    """Deja los resultados a salvo en disco; el envío va aparte. True si se guardó alguno."""
    guardados = 0
    for res in resultados:
        limpio = normalizar(res)
        if limpio is None:
            log.warning("resultado descartado (sin datos útiles)")
            continue
        if limpio.muestra_id:
            reenviador.encolar(limpio)
        else:
            reenviador.apartar_sin_muestra(limpio)
        guardados += 1
    return guardados > 0


def _tarea_instrumento(estado: EstadoEquipo, reenviador: Reenviador):
    """Construye la corrutina de transporte para un equipo, con su parser por fabricante."""
    inst: Instrumento = estado.inst
    parser = obtener_parser(inst.fabricante, inst.transporte)

    def _al_recibir(trama: str) -> bool:
        return _procesar(parser(trama, inst.instrumento_id), reenviador)

    if inst.transporte == "mllp":
        log.info("equipo %s (%s) → MLLP %s:%s", inst.instrumento_id, inst.fabricante or "genérico", inst.host, inst.puerto)
        return servir_mllp(inst.host, inst.puerto, _al_recibir, estado)
    log.info("equipo %s (%s) → serie %s @ %s", inst.instrumento_id, inst.fabricante or "genérico", inst.serie_puerto, inst.baudios)
    return servir_serie(inst, _al_recibir, estado)


async def ejecutar(cfg: BridgeConfig | None = None) -> None:
    cfg = cfg or BridgeConfig()
    if not cfg.api_key:
        raise SystemExit("Falta MORPHOS_BRIDGE_API_KEY (la clave de dispositivo del backend).")

    instrumentos = cfg.resolver_instrumentos()
    if not instrumentos:
        raise SystemExit(
            "No hay equipos configurados. Declara MORPHOS_BRIDGE_INSTRUMENTOS (JSON) o habilita "
            "un transporte de conveniencia (MORPHOS_BRIDGE_MLLP_HABILITADO / _SERIE_HABILITADO)."
        )

    ids = [i.instrumento_id for i in instrumentos]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"Cada equipo necesita un instrumento_id distinto; hay repetidos en {ids}.")

    reenviador = Reenviador(cfg.morphos_url, cfg.api_key, cfg.spool_dir, cfg.verify_tls)

    estados = [EstadoEquipo(inst) for inst in instrumentos]
    cliente_estado = httpx.AsyncClient(timeout=10.0, verify=cfg.verify_tls)
    url_estado = cfg.morphos_url.rstrip("/") + "/api/lab/estado"

    tareas = [_tarea_instrumento(estado, reenviador) for estado in estados]
    tareas.append(informar_estado(estados, cliente_estado, url_estado, cfg.api_key, cfg.estado_intervalo_s))
    tareas.append(reenviador.servir(cfg.spool_reintento_s))
    log.info("puente en marcha con %d equipo(s) → %s", len(instrumentos), cfg.morphos_url)
    try:
        await asyncio.gather(*tareas)
    finally:
        await cliente_estado.aclose()
        await reenviador.cerrar()


def main() -> None:
    asyncio.run(ejecutar())


if __name__ == "__main__":
    main()
