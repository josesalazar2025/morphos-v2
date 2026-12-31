"""Almacén en proceso de resultados de analizador, emparejados por clínica e ID de muestra.

La clave es (tenant, muestra): dos clínicas pueden usar el mismo ID sin pisarse, y las lecturas
exigen el tenant. Cada muestra guarda todas sus corridas y se fusionan AL LEER, ordenadas por
`momento`: así la hematología y la química de una misma muestra conviven, y un reenvío atrasado
del puente no tapa un valor más nuevo.

Fusionar tiene un riesgo propio: hay clínicas que reutilizan los números de muestra cada día. Por
eso no se mezclan corridas con nombres de mascota distintos ni recibidas con más de
`VENTANA_FUSION_SEGUNDOS` de diferencia; ahí la recién recibida sustituye a la anterior.

Deliberadamente NO es SQLite: HF Spaces tiene disco efímero, un único worker de uvicorn, y
los resultados son de vida corta (se emparejan con el formulario en minutos). Un dict con
TTL + tope LRU es la primitiva correcta. Clave normalizada (trim + minúsculas) en lectura y
escritura. Si algún día se añaden workers, este almacén deja de ser correcto y hay que
moverlo a SQLite/caché compartida (ver `lab_persistir` en config).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime

from ..schemas_lab import PacientePistas, ResultadoMapeado, ValorAnalito

log = logging.getLogger("morphos.lab")

TTL_SEGUNDOS = 24 * 3600
VENTANA_FUSION_SEGUNDOS = 12 * 3600
MAX_ENTRADAS = 500  # por clínica: la ráfaga de una no desaloja los resultados de otra

Clave = tuple[str, str]


def _clave(tenant: str, muestra_id: str) -> Clave:
    return tenant, muestra_id.strip().lower()


def _nombre(res: ResultadoMapeado) -> str:
    return ((res.paciente and res.paciente.nombre_mascota) or "").strip().casefold()


def _momento(res: ResultadoMapeado) -> datetime:
    # Un `momento` sin zona no es comparable con uno que sí la trae.
    return res.momento if res.momento.tzinfo else res.momento.replace(tzinfo=UTC)


def _fusionar(corridas: list[ResultadoMapeado]) -> ResultadoMapeado:
    """Une las corridas de una muestra; por analito gana la de `momento` más reciente."""
    ordenadas = sorted(corridas, key=_momento)
    analitos: dict[str, ValorAnalito] = {}
    paciente: dict[str, str] = {}
    for corrida in ordenadas:
        analitos.update(corrida.analitos)
        if corrida.paciente:
            paciente.update(corrida.paciente.model_dump(exclude_none=True))
    return ordenadas[-1].model_copy(
        update={
            "instrumento_id": ", ".join(dict.fromkeys(c.instrumento_id for c in ordenadas)),
            "analitos": analitos,
            "paciente": PacientePistas(**paciente) if paciente else None,
            "no_mapeados": list(dict.fromkeys(cod for c in ordenadas for cod in c.no_mapeados)),
            "retenidos": [
                r for i, c in enumerate(ordenadas) for r in c.retenidos
                if not any(r in previa.retenidos for previa in ordenadas[:i])
            ],
        }
    )


class AlmacenResultados:
    def __init__(self, ttl: int = TTL_SEGUNDOS, max_entradas: int = MAX_ENTRADAS) -> None:
        self._ttl = ttl
        self._max = max_entradas
        self._lock = threading.Lock()
        # clave → corridas (instante_monotónico, resultado) en orden de llegada. OrderedDict
        # para desalojo LRU.
        self._datos: OrderedDict[Clave, list[tuple[float, ResultadoMapeado]]] = OrderedDict()

    def guardar(self, res: ResultadoMapeado) -> None:
        with self._lock:
            ahora = time.monotonic()
            clave = _clave(res.tenant, res.muestra_id)
            corridas = [
                (t, r) for t, r in self._datos.get(clave, [])
                if ahora - t <= VENTANA_FUSION_SEGUNDOS and r != res  # `r == res`: reenvío
            ]
            nombre = _nombre(res)
            if nombre and any(_nombre(r) not in ("", nombre) for _, r in corridas):
                log.warning("ID de muestra reutilizado con otro paciente: se descarta lo anterior")
                corridas = []
            self._datos[clave] = [*corridas, (ahora, res)]
            self._datos.move_to_end(clave)
            self._barrer_locked()
            propias = [k for k in self._datos if k[0] == res.tenant]
            for k in propias[: max(0, len(propias) - self._max)]:
                del self._datos[k]  # desaloja las más antiguas de ESA clínica

    def obtener(self, muestra_id: str, tenant: str) -> ResultadoMapeado | None:
        """Resultado de ESE tenant, o None. Un ID de otra clínica se comporta como inexistente.

        El tenant es obligatorio a propósito: si fuera opcional, olvidarlo en una llamada nueva
        devolvería datos de todas las clínicas en silencio, que es justo el fallo que esto cierra.
        """
        with self._lock:
            self._barrer_locked()
            corridas = self._datos.get(_clave(tenant, muestra_id))
            return _fusionar([r for _, r in corridas]) if corridas else None

    def pendientes(self, tenant: str) -> list[ResultadoMapeado]:
        """Cola de ESE tenant, más recientes primero."""
        with self._lock:
            self._barrer_locked()
            return [
                _fusionar([r for _, r in corridas])
                for (dueno, _), corridas in reversed(self._datos.items())
                if dueno == tenant
            ]

    def _barrer_locked(self) -> None:
        ahora = time.monotonic()
        expiradas = [k for k, corridas in self._datos.items() if ahora - corridas[-1][0] > self._ttl]
        for k in expiradas:
            del self._datos[k]


# Singleton de módulo importado por routers/lab.py.
almacen = AlmacenResultados()
