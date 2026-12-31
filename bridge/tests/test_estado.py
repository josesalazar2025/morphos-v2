"""Estado de los equipos: detección, informe a Morphos y «Conectar»."""

from __future__ import annotations

import asyncio
import json
import sys
import types

import httpx

from bridge import estado as modulo
from bridge.config import BridgeConfig, Instrumento
from bridge.estado import EstadoEquipo, informar_estado
from bridge.transporte.serial_astm import servir_serie


async def test_conectar_reabre_el_puerto_sin_esperar(monkeypatch):
    """Extremo a extremo en el puente: la orden viene en la respuesta y el informe siguiente ya
    dice «conectado», aunque el reintento automático tardase una hora."""
    enchufado = False
    informes: list[bool] = []
    conectado = asyncio.Event()

    class SerieFalsa:
        in_waiting = 0

        def __init__(self, *_, **__):
            if not enchufado:
                raise OSError("no existe")

        def read(self, _):
            import time

            time.sleep(0.01)
            return b""

        def close(self):
            pass

    def morphos(req):
        nonlocal enchufado
        [equipo] = json.loads(req.content)["equipos"]
        informes.append(equipo["conectado"])
        if equipo["conectado"]:
            conectado.set()
        if len(informes) == 2:
            enchufado = True
            return httpx.Response(200, json={"reconectar": ["vs2", "desconocido"]})
        return httpx.Response(200, json={"reconectar": []})

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=SerieFalsa))
    estado = EstadoEquipo(Instrumento(instrumento_id="vs2", transporte="serie"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(morphos)) as cliente:
        tareas = [
            asyncio.create_task(servir_serie(estado.inst, lambda _: True, estado, espera_reconexion_s=3600)),
            asyncio.create_task(informar_estado([estado], cliente, "http://x", "k", 0.02)),
        ]
        await asyncio.wait_for(conectado.wait(), 5)
        for tarea in tareas:
            tarea.cancel()
        await asyncio.gather(*tareas, return_exceptions=True)
    assert informes[:2] == [False, False]


async def test_mllp_distingue_encendido_apagado_y_nunca_visto(monkeypatch):
    responde = False
    sondeos = []

    async def sondear(ip):
        sondeos.append(ip)
        return responde

    monkeypatch.setattr(modulo, "_responde", sondear)
    estado = EstadoEquipo(Instrumento())
    await estado.comprobar_red()
    assert not estado.conectado and sondeos == []  # sin IP no hay a quién preguntar

    estado.conexion_abierta("10.0.0.5")
    assert estado.conectado
    estado.conexion_cerrada()
    await estado.comprobar_red()
    assert estado.conectado  # acaba de hablar, aunque no conteste al sondeo

    estado._contacto -= modulo.CONTACTO_RECIENTE_S + 1
    await estado.comprobar_red()
    assert estado.conectado and len(sondeos) == 1  # no se sondea en cada informe
    estado.reintentar.set()
    await estado.comprobar_red()
    assert not estado.conectado and len(sondeos) == 2  # «Conectar» sí fuerza el sondeo

    responde = True
    estado.reintentar.set()
    await estado.comprobar_red()
    assert estado.conectado


async def test_un_rechazo_tcp_cuenta_como_encendido():
    assert await modulo._responde("127.0.0.1") is True


async def test_morphos_caido_no_detiene_los_informes():
    intentos = 0
    seguir = asyncio.Event()

    def caido(_):
        nonlocal intentos
        intentos += 1
        if intentos == 3:
            seguir.set()
        return httpx.Response(502) if intentos % 2 else httpx.Response(200, text="no es json")

    async with httpx.AsyncClient(transport=httpx.MockTransport(caido)) as cliente:
        tarea = asyncio.create_task(informar_estado([], cliente, "http://x", "k", 0.01))
        await asyncio.wait_for(seguir.wait(), 5)
        tarea.cancel()


def test_los_dos_transportes_de_conveniencia_no_comparten_id():
    cfg = BridgeConfig(_env_file=None, mllp_habilitado=True, serie_habilitado=True)
    assert [i.instrumento_id for i in cfg.resolver_instrumentos()] == ["analizador-1", "analizador-1-serie"]
