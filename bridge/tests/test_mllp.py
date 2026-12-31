"""El ACK HL7 dice la verdad: AA guardado, AE no se pudo guardar, AR sin resultados."""

from __future__ import annotations

import asyncio
import socket

import httpx

from bridge.adaptadores.hl7v2 import parsear_hl7
from bridge.config import Instrumento
from bridge.estado import EstadoEquipo
from bridge.main import _procesar
from bridge.reenviador import Reenviador
from bridge.transporte.mllp import servir_mllp

CABECERA = r"MSH|^~\&|VCHECK|B|||20260725100000||ORU^R01|MSG-7|P|2.6"
VALIDO = CABECERA + "\rOBR|1||S-1\rOBX|1|NM|CRP^x||8|mg/L"


async def _enviar(mensaje: str, al_recibir) -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]
    servidor = asyncio.create_task(servir_mllp("127.0.0.1", puerto, al_recibir, EstadoEquipo(Instrumento())))
    await asyncio.sleep(0.05)
    lector, escritor = await asyncio.open_connection("127.0.0.1", puerto)
    escritor.write(b"\x0b" + mensaje.encode() + b"\x1c\r")
    respuesta = await asyncio.wait_for(lector.readuntil(b"\x1c\r"), 5)
    escritor.close()
    await asyncio.sleep(0.01)
    servidor.cancel()
    return next(s for s in respuesta.decode().split("\r") if s.startswith("MSA"))


async def test_ack_segun_lo_que_paso(tmp_path):
    def sin_red(_):
        raise httpx.ConnectError("sin red")

    r = Reenviador("http://x", "k", str(tmp_path), cliente=httpx.AsyncClient(transport=httpx.MockTransport(sin_red)))

    def al_recibir(trama):
        return _procesar(parsear_hl7(trama), r)

    # Sin red también es AA: está en disco y se reenviará.
    assert await _enviar(VALIDO, al_recibir) == "MSA|AA|MSG-7"
    assert len(list(tmp_path.glob("*.json"))) == 1
    assert await _enviar(CABECERA, al_recibir) == "MSA|AR|MSG-7"

    def disco_lleno(_):
        raise OSError("disco lleno")

    assert await _enviar(VALIDO, disco_lleno) == "MSA|AE|MSG-7"
    await r.cerrar()
