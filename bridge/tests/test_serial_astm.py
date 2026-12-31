"""Receptor ASTM E1381: ACK por marco, retransmisión, registros partidos y reconexión."""

from __future__ import annotations

import asyncio
import sys
import types

from bridge.adaptadores.astm_generico import parsear_astm
from bridge.config import Instrumento
from bridge.estado import EstadoEquipo
from bridge.transporte.serial_astm import ReceptorAstm, servir_serie

ENQ, EOT, ACK, NAK, ETX, ETB = b"\x05", b"\x04", b"\x06", b"\x15", b"\x03", b"\x17"
REGISTROS = [r"H|\^&|||VetScan", "P|1||9||Michi", "O|1|S-1", "R|1|^^^GLU|118|mg/dL", "L|1|N"]


def _marco(numero: int, texto: str, fin: bytes = ETX, cierre: bytes = b"\r\n") -> bytes:
    contenido = str(numero % 8).encode() + texto.encode() + fin
    return b"\x02" + contenido + f"{sum(contenido) % 256:02X}".encode() + cierre


def _sesion(registros=REGISTROS) -> bytes:
    return ENQ + b"".join(_marco(i, r + "\r") for i, r in enumerate(registros, 1)) + EOT


def _glucosa(mensaje: str) -> str:
    return parsear_astm(mensaje)[0].observaciones[0].valor


def test_sesion_enmarcada_confirma_cada_marco_y_se_parsea():
    respuesta, mensajes = ReceptorAstm().recibir(_sesion())
    assert respuesta == ACK * (1 + len(REGISTROS))
    assert _glucosa(mensajes[0]) == "118"


def test_da_igual_como_se_troceen_los_bytes():
    receptor, mensajes = ReceptorAstm(), []
    for b in _sesion():
        mensajes += receptor.recibir(bytes([b]))[1]
    assert mensajes == ReceptorAstm().recibir(_sesion())[1]


def test_numeracion_da_la_vuelta_tras_el_marco_7():
    registros = [*REGISTROS[:3], *(f"R|{i}|^^^A{i}|{i}" for i in range(1, 13)), "L|1|N"]
    respuesta, mensajes = ReceptorAstm().recibir(_sesion(registros))
    assert NAK not in respuesta
    assert len(parsear_astm(mensajes[0])[0].observaciones) == 12


def test_marco_corrupto_se_rechaza_y_vale_la_retransmision():
    bueno = _marco(4, "R|1|^^^GLU|118|mg/dL\r")
    receptor = ReceptorAstm()
    receptor.recibir(ENQ + b"".join(_marco(i, r + "\r") for i, r in enumerate(REGISTROS[:3], 1)))
    assert receptor.recibir(bueno.replace(b"118", b"918"))[0] == NAK
    assert receptor.recibir(bueno)[0] == ACK
    assert receptor.recibir(bueno)[0] == ACK  # se perdió el ACK: se confirma sin duplicar
    _, mensajes = receptor.recibir(_marco(5, "L|1|N\r") + EOT)
    observaciones = parsear_astm(mensajes[0])[0].observaciones
    assert [o.valor for o in observaciones] == ["118"]


def test_registro_partido_con_etb_se_recompone():
    partes = _marco(1, "O|1|S-1\r") + _marco(2, "R|1|^^^GLU|11", ETB) + _marco(3, "8|mg/dL\r")
    _, mensajes = ReceptorAstm().recibir(ENQ + partes + EOT)
    assert _glucosa(mensajes[0]) == "118"


def test_registro_a_medias_nunca_entrega_un_valor_truncado():
    partes = _marco(1, "O|1|S-1\r") + _marco(2, "R|1|^^^ALT|50\r") + _marco(3, "R|2|^^^GLU|11", ETB)
    _, mensajes = ReceptorAstm().recibir(ENQ + partes + EOT)
    assert [o.codigo_prueba for o in parsear_astm(mensajes[0])[0].observaciones] == ["ALT"]


def test_marco_cerrado_solo_con_cr_se_confirma_tras_el_silencio():
    receptor = ReceptorAstm()
    assert receptor.recibir(ENQ + _marco(1, "L|1|N\r", cierre=b"\r"))[0] == ACK
    assert receptor.silencio(0.5)[0] == ACK


def test_texto_sin_enmarcar_se_emite_por_silencio():
    receptor = ReceptorAstm()
    receptor.recibir("\r".join(REGISTROS).encode())
    assert receptor.silencio(1.0)[1] == []
    assert _glucosa(receptor.silencio(2.5)[1][0]) == "118"


async def test_reconecta_y_abre_con_los_parametros_del_equipo(monkeypatch):
    """El puerto falta al arrancar, se cae a mitad y vuelve."""
    escrito, recibidos, aperturas = bytearray(), [], []
    dos_recibidos = asyncio.Event()

    class SerieFalsa:
        in_waiting = 4096

        def __init__(self, puerto, baudios, **opciones):
            aperturas.append((puerto, baudios, opciones))
            if len(aperturas) == 1:
                raise OSError("no existe")
            self._pendiente = [_sesion()]

        def read(self, _):
            if self._pendiente:
                return self._pendiente.pop()
            raise OSError("desconectado")

        def write(self, datos):
            escrito.extend(datos)

        def close(self):
            pass

    def al_recibir(mensaje):
        recibidos.append(mensaje)
        if len(recibidos) == 2:
            dos_recibidos.set()
        return True

    monkeypatch.setitem(sys.modules, "serial", types.SimpleNamespace(Serial=SerieFalsa))
    inst = Instrumento(
        transporte="serie", serie_puerto="x", baudios=19200, bits_datos=7, paridad="E", bits_parada=2
    )
    tarea = asyncio.create_task(servir_serie(inst, al_recibir, EstadoEquipo(inst), espera_reconexion_s=0.01))
    await asyncio.wait_for(dos_recibidos.wait(), 5)
    tarea.cancel()
    assert len(escrito) >= 1 + len(REGISTROS)
    assert aperturas[0] == ("x", 19200, {"bytesize": 7, "parity": "E", "stopbits": 2, "timeout": 0.5})
