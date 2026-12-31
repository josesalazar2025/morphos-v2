"""Estado de conexión de los analizadores, por clínica.

El backend no alcanza la LAN de la clínica: es el puente quien informa cada pocos segundos y, en la
respuesta, recoge los «Conectar» que haya pedido el navegador. En memoria y con un solo worker, por
las mismas razones que `almacen.py`: tras un reinicio, el siguiente informe lo rellena.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from ..schemas_lab import EquipoRespuesta, EstadoEquipo

# Varias veces el intervalo del puente (5 s): perder un informe suelto no es estar caído.
CADUCIDAD_INFORME_S = 20
OLVIDO_S = 24 * 3600  # un equipo retirado de la configuración desaparece de la lista
MAX_EQUIPOS_POR_CLINICA = 50


@dataclass
class _Registro:
    visto: float
    estado: EstadoEquipo
    reconectar: bool = False


class RegistroEquipos:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._datos: dict[str, dict[str, _Registro]] = {}  # tenant → instrumento_id → registro

    def informar(self, tenant: str, equipos: list[EstadoEquipo]) -> list[str]:
        """Guarda lo que informa el puente y devuelve los equipos que debe reintentar."""
        ahora = time.monotonic()
        with self._lock:
            propios = self._datos.setdefault(tenant, {})
            pedidos = []
            for equipo in equipos:
                previo = propios.pop(equipo.instrumento_id, None)
                if previo and previo.reconectar:
                    pedidos.append(equipo.instrumento_id)
                propios[equipo.instrumento_id] = _Registro(ahora, equipo)
            vigentes = [(k, r) for k, r in propios.items() if ahora - r.visto <= OLVIDO_S]
            self._datos[tenant] = dict(vigentes[-MAX_EQUIPOS_POR_CLINICA:])
            return pedidos

    def listar(self, tenant: str) -> list[EquipoRespuesta]:
        ahora = time.monotonic()
        with self._lock:
            respuesta = []
            for registro in self._datos.get(tenant, {}).values():
                activo = ahora - registro.visto <= CADUCIDAD_INFORME_S
                datos = registro.estado.model_dump()
                if not activo:
                    datos |= {
                        "conectado": False,
                        "detalle": "El puente no responde. Revisa el ordenador de la clínica.",
                    }
                respuesta.append(EquipoRespuesta(**datos, puente_activo=activo))
            return sorted(respuesta, key=lambda e: e.instrumento_id)

    def pedir_reconexion(self, tenant: str, instrumento_id: str) -> bool | None:
        """True si el puente lo recogerá, False si está caído, None si el equipo no existe."""
        with self._lock:
            registro = self._datos.get(tenant, {}).get(instrumento_id)
            if registro is None:
                return None
            if time.monotonic() - registro.visto > CADUCIDAD_INFORME_S:
                return False
            registro.reconectar = True
            return True


equipos = RegistroEquipos()
