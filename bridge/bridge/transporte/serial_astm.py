"""Transporte serie (RS-232 / USB-serial) para Abaxis/Horiba (ASTM).

`ReceptorAstm` implementa el lado receptor de ASTM E1381 (LIS01-A2) sin tocar el puerto: recibe
bytes y devuelve qué contestar y qué mensajes están completos. `servir_serie` pone la E/S:
abre el puerto, lee en un hilo (para no bloquear el loop asyncio) y reconecta si se desconecta.

Marco: <STX> nº texto <ETX|ETB> C1 C2 <CR><LF>. El emisor espera un ACK por marco y retransmite
si recibe NAK. ETB indica que el registro continúa en el marco siguiente.

También se acepta texto ASTM sin enmarcar (sin STX), que se da por terminado tras un silencio.
`pyserial` se importa de forma perezosa para que el resto del puente no dependa de él.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable

from ..config import Instrumento
from ..estado import EstadoEquipo

log = logging.getLogger("bridge.serial")

STX = 0x02
ETX = 0x03
EOT = 0x04
ENQ = 0x05
ACK = 0x06
LF = 0x0A
NAK = 0x15
ETB = 0x17

SILENCIO_MARCO_S = 0.5  # equipos que cierran el marco con CR, sin LF
SILENCIO_SIN_MARCO_S = 2.0
SILENCIO_SESION_S = 30.0  # tiempo de espera del receptor según la norma
ESPERA_RECONEXION_S = 5.0


class ReceptorAstm:
    def __init__(self) -> None:
        self._texto = bytearray()
        self._marco: bytearray | None = None  # contenido tras STX, con ETX/ETB incluido
        self._cola: bytearray | None = None  # checksum y CR, tras ETX/ETB
        self._enmarcado = False
        self._ultimo_numero: int | None = None

    def recibir(self, datos: bytes) -> tuple[bytes, list[str]]:
        """Procesa bytes del equipo. Devuelve (respuesta a escribir, mensajes completos)."""
        respuesta = bytearray()
        mensajes: list[str] = []
        for b in datos:
            if b == STX:
                if not self._enmarcado:
                    self._texto.clear()  # ruido previo al primer marco
                    self._enmarcado = True
                self._marco, self._cola = bytearray(), None
            elif self._marco is not None and b not in (ENQ, EOT):
                if self._cola is None:
                    self._marco.append(b)
                    if b in (ETX, ETB):
                        self._cola = bytearray()
                elif b == LF:
                    respuesta += self._cerrar_marco()
                else:
                    self._cola.append(b)
            elif b in (ENQ, EOT):
                if self._cola is not None:
                    respuesta += self._cerrar_marco()
                mensajes += self._cerrar_mensaje()
                if b == ENQ:
                    respuesta.append(ACK)
            elif not self._enmarcado and b != ETX:
                self._texto.append(b)
        return bytes(respuesta), mensajes

    def silencio(self, segundos: float) -> tuple[bytes, list[str]]:
        """Aplica los tiempos de espera tras `segundos` sin recibir nada."""
        respuesta = b""
        if self._cola is not None and segundos >= SILENCIO_MARCO_S:
            respuesta = self._cerrar_marco()
        limite = SILENCIO_SESION_S if self._enmarcado else SILENCIO_SIN_MARCO_S
        return respuesta, self._cerrar_mensaje() if segundos > limite else []

    def finalizar(self) -> list[str]:
        """La conexión se perdió: rescata los registros que llegaron enteros."""
        return self._cerrar_mensaje()

    def _cerrar_marco(self) -> bytes:
        """Valida el marco y lo añade al mensaje. Devuelve ACK o NAK."""
        marco, cola = bytes(self._marco or b""), bytes(self._cola or b"")
        self._marco = self._cola = None

        suma = cola[:2].decode("ascii", "replace").upper()
        if suma != f"{sum(marco) % 256:02X}":
            log.warning("marco ASTM con checksum incorrecto; se pide retransmisión")
            return bytes([NAK])
        numero = marco[0] - ord("0")
        if not 0 <= numero <= 7:
            log.warning("marco ASTM sin número válido; se pide retransmisión")
            return bytes([NAK])
        if numero == self._ultimo_numero:
            return bytes([ACK])  # retransmisión de un marco ya aceptado: el ACK se perdió
        if self._ultimo_numero is not None and numero != (self._ultimo_numero + 1) % 8:
            log.warning("marco ASTM fuera de secuencia; se pide retransmisión")
            return bytes([NAK])

        self._ultimo_numero = numero
        self._texto += marco[1:-1]
        if marco[-1] == ETX and not self._texto.endswith(b"\r"):
            self._texto += b"\r"  # hay equipos que omiten el CR final del registro
        return bytes([ACK])

    def _cerrar_mensaje(self) -> list[str]:
        texto = self._texto.decode("latin-1").replace("\r\n", "\r").replace("\n", "\r")
        self.__init__()
        if not texto.strip():
            return []
        completo, _, resto = texto.rpartition("\r")
        # Un registro a medias puede traer un valor truncado («11» de «118»): nunca se entrega.
        if resto.startswith("L"):
            completo = texto
        elif resto.strip():
            log.warning("registro ASTM incompleto al final del mensaje; se descarta")
        if not any(r.startswith("L") for r in completo.split("\r")):
            log.warning("mensaje ASTM sin registro de cierre (L); puede faltar parte del panel")
        return [completo] if completo.strip() else []


async def servir_serie(
    inst: Instrumento,
    al_recibir: Callable[[str], bool],
    estado: EstadoEquipo,
    espera_reconexion_s: float = ESPERA_RECONEXION_S,
) -> None:
    import serial  # import perezoso: sólo se necesita en la máquina de la clínica

    loop = asyncio.get_running_loop()

    def entregar(mensajes: list[str]) -> None:
        for mensaje in mensajes:
            try:
                al_recibir(mensaje)
            except Exception:  # noqa: BLE001 — un mensaje malo no tumba el puerto
                log.exception("fallo procesando trama serie")

    while True:
        receptor = ReceptorAstm()
        con = None
        try:
            con = serial.Serial(
                inst.serie_puerto,
                inst.baudios,
                bytesize=inst.bits_datos,
                parity=inst.paridad,
                stopbits=inst.bits_parada,
                timeout=0.5,
            )
            log.info("serie abierta en %s @ %s", inst.serie_puerto, inst.baudios)
            estado.marcar(True, f"Puerto {inst.serie_puerto} abierto")
            ultimo = loop.time()
            while True:
                # `in_waiting or 1`: pedir más bytes de los que hay retrasaría cada ACK 0,5 s.
                datos = await loop.run_in_executor(None, lambda c=con: c.read(c.in_waiting or 1))
                if datos:
                    ultimo = loop.time()
                    respuesta, mensajes = receptor.recibir(datos)
                else:
                    respuesta, mensajes = receptor.silencio(loop.time() - ultimo)
                entregar(mensajes)
                if respuesta:
                    con.write(respuesta)
        except OSError as exc:  # serial.SerialException hereda de OSError
            detalle = f"Puerto {inst.serie_puerto} no disponible. Revisa el cable y que esté encendido"
            # Se reintenta cada pocos segundos: el motivo se anota al caer, no en cada intento.
            log.log(
                logging.DEBUG if estado.detalle == detalle else logging.WARNING,
                "puerto %s no disponible (%s); se reintenta en %s s",
                inst.serie_puerto, exc, espera_reconexion_s,
            )
            estado.marcar(False, detalle)
            entregar(receptor.finalizar())
        finally:
            if con is not None:
                con.close()
        await estado.esperar_reintento(espera_reconexion_s)
