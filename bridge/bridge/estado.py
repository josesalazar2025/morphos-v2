"""Estado de conexión de cada equipo y su informe periódico a Morphos.

El puente está detrás de la red de la clínica y sólo hace llamadas salientes, así que las órdenes
«Conectar» del navegador llegan en la RESPUESTA a cada informe.
"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from .config import Instrumento

log = logging.getLogger("bridge.estado")

ESPERA_SONDEO_S = 2.0
CADA_SONDEO_S = 15.0
# Un equipo que acaba de mandar algo está encendido aunque su cortafuegos ignore el sondeo.
CONTACTO_RECIENTE_S = 300.0


class EstadoEquipo:
    """Lo actualiza el transporte; lo lee `informar_estado`."""

    def __init__(self, inst: Instrumento) -> None:
        self.inst = inst
        self.conectado = False
        self.detalle = "Conectando…"
        self.reintentar = asyncio.Event()  # alguien pulsó «Conectar»
        self._conexiones = 0
        self._ip = inst.ip_equipo
        self._contacto: float | None = None
        self._sondeo: float | None = None

    def marcar(self, conectado: bool, detalle: str) -> None:
        if conectado != self.conectado:
            log.info("equipo %s: %s", self.inst.instrumento_id, detalle)
        self.conectado, self.detalle = conectado, detalle

    async def esperar_reintento(self, segundos: float) -> None:
        try:
            await asyncio.wait_for(self.reintentar.wait(), segundos)
        except asyncio.TimeoutError:
            pass
        self.reintentar.clear()

    # --- MLLP: el equipo es quien llama, así que el puente no puede «abrir» la conexión ---

    def conexion_abierta(self, ip: str) -> None:
        self._conexiones += 1
        self._ip = ip
        self.marcar(True, "Conectado")

    def conexion_cerrada(self) -> None:
        self._conexiones -= 1
        self._contacto = time.monotonic()

    async def comprobar_red(self) -> None:
        """Muchos equipos sólo conectan para enviar: entre medias se mira si siguen en la red."""
        ahora = time.monotonic()
        forzado = self.reintentar.is_set()
        self.reintentar.clear()
        if self._conexiones:
            return
        if not self._ip:
            self.marcar(False, "Aún no se ha comunicado con el puente")
            return
        if not forzado and self._sondeo is not None and ahora - self._sondeo < CADA_SONDEO_S:
            return
        self._sondeo = ahora
        en_red = await _responde(self._ip)
        if self._conexiones:  # conectó mientras se sondeaba
            return
        if en_red or (self._contacto is not None and ahora - self._contacto < CONTACTO_RECIENTE_S):
            self.marcar(True, "En la red, a la espera de resultados")
        else:
            self.marcar(False, "No responde en la red. Comprueba que esté encendido y conectado")


async def _responde(ip: str) -> bool:
    """Cualquier respuesta TCP vale, también el rechazo: sólo contesta una máquina encendida."""
    try:
        _, escritor = await asyncio.wait_for(asyncio.open_connection(ip, 9), ESPERA_SONDEO_S)
    except ConnectionRefusedError:
        return True
    except (OSError, asyncio.TimeoutError):
        return False
    escritor.close()
    return True


async def informar_estado(
    estados: list[EstadoEquipo], cliente: httpx.AsyncClient, url: str, api_key: str, intervalo: float
) -> None:
    por_id = {e.inst.instrumento_id: e for e in estados}
    fallando = False
    while True:
        await asyncio.gather(*(e.comprobar_red() for e in estados if e.inst.transporte == "mllp"))
        cuerpo = {
            "equipos": [
                {
                    "instrumento_id": e.inst.instrumento_id,
                    "fabricante": e.inst.fabricante,
                    "conectado": e.conectado,
                    "detalle": e.detalle[:200],
                }
                for e in estados
            ]
        }
        pedidos: list[str] = []
        try:
            r = await cliente.post(url, json=cuerpo, headers={"Authorization": f"Bearer {api_key}"})
            r.raise_for_status()
            pedidos = r.json()["reconectar"]
            fallando = False
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            if not fallando:  # una vez por caída, no cada 5 s
                log.warning("no se pudo informar del estado de los equipos: %s", exc)
            fallando = True
        for instrumento_id in pedidos:
            if instrumento_id in por_id:
                log.info("reconexión pedida desde Morphos: %s", instrumento_id)
                por_id[instrumento_id].reintentar.set()
        # Tras una petición se informa enseguida: hay alguien mirando la pantalla.
        await asyncio.sleep(min(1.0, intervalo) if pedidos else intervalo)
