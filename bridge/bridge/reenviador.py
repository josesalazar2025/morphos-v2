"""Reenviador HTTPS: envía resultados a POST /api/lab/ingesta con fiabilidad.

- Cola en disco (spool): `encolar` sólo escribe el fichero, así que al volver el resultado ya está
  a salvo y se le puede confirmar al equipo. Una única tarea (`servir`) vacía la cola en orden de
  llegada, y si Morphos no responde se detiene hasta la siguiente vuelta.
- Reintentos con backoff exponencial ante errores de red.
- Idempotencia: el almacén del backend descarta una corrida idéntica a otra ya recibida, así que
  un reenvío no duplica.
- Un resultado sin ID de muestra no se envía (nadie podría emparejarlo sin riesgo de asignarlo a
  otro paciente): se aparta a `.sin_muestra`.
- Códigos no recuperables por reintento inmediato: 401/403/503 se dejan en spool (se
  reintentan al re-drenar); 422 (payload inválido) se aparta a `.rechazado` para no repetir.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

from .modelo import Resultado

log = logging.getLogger("bridge.reenviador")


class Reenviador:
    def __init__(
        self,
        morphos_url: str,
        api_key: str,
        spool_dir: str,
        verify_tls: bool = True,
        max_reintentos: int = 5,
        cliente: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._url = morphos_url.rstrip("/") + "/api/lab/ingesta"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._spool = Path(spool_dir)
        self._spool.mkdir(parents=True, exist_ok=True)
        self._max = max_reintentos
        self._hay_nuevos = asyncio.Event()
        self._cliente = cliente or httpx.AsyncClient(timeout=15.0, verify=verify_tls)

    async def cerrar(self) -> None:
        await self._cliente.aclose()

    def _escribir(self, res: Resultado, extension: str) -> Path:
        # El prefijo temporal hace que el orden alfabético del spool sea el de llegada.
        mensaje_id = f"{time.time_ns()}-{uuid.uuid4().hex}"
        ruta = self._spool / f"{mensaje_id}{extension}"
        temporal = ruta.with_suffix(".tmp")
        cuerpo = {"mensaje_id": mensaje_id, "payload": res.payload()}
        # fsync + rename: tras confirmar al equipo, ni un corte de luz puede dejarlo a medias.
        with temporal.open("w", encoding="utf-8") as f:
            f.write(json.dumps(cuerpo, ensure_ascii=False))
            f.flush()
            os.fsync(f.fileno())
        temporal.replace(ruta)
        return ruta

    def encolar(self, res: Resultado) -> None:
        self._escribir(res, ".json")
        self._hay_nuevos.set()

    async def servir(self, intervalo: float) -> None:
        """Vacía el spool al llegar algo nuevo y, como mucho, cada `intervalo` segundos."""
        while True:
            self._hay_nuevos.clear()
            try:
                await self.drenar_spool()
            except Exception:  # noqa: BLE001
                log.exception("fallo drenando spool")
            try:
                await asyncio.wait_for(self._hay_nuevos.wait(), intervalo)
            except asyncio.TimeoutError:
                pass

    def apartar_sin_muestra(self, res: Resultado) -> None:
        """Conserva en disco un resultado sin ID. Para recuperarlo: rellenar `muestra_id` y
        renombrar el fichero a `.json`; el siguiente drenado lo envía."""
        ruta = self._escribir(res, ".sin_muestra")
        log.warning("resultado de %s sin ID de muestra; apartado en %s", res.instrumento_id, ruta)

    async def drenar_spool(self) -> None:
        for ruta in sorted(self._spool.glob("*.json")):
            if not await self._intentar(ruta):
                return  # Morphos no responde: el resto fallaría igual

    async def _intentar(self, ruta: Path) -> bool:
        """Envía un fichero del spool. False si no tiene sentido seguir con los demás."""
        try:
            cuerpo = json.loads(ruta.read_text(encoding="utf-8"))
            payload = cuerpo["payload"]
        except (OSError, json.JSONDecodeError, KeyError):
            log.warning("spool ilegible, se aparta: %s", ruta.name)
            ruta.rename(ruta.with_suffix(".rechazado"))
            return True

        espera = 1.0
        sin_red = False
        for intento in range(1, self._max + 1):
            try:
                r = await self._cliente.post(self._url, json=payload, headers=self._headers)
                sin_red = False
                if r.status_code == 200:
                    ruta.unlink(missing_ok=True)
                    log.info("ingesta OK muestra=%s", payload.get("muestra_id"))
                    return True
                if r.status_code == 422:
                    log.warning("payload rechazado (422), se aparta: %s", ruta.name)
                    ruta.rename(ruta.with_suffix(".rechazado"))
                    return True
                if r.status_code in (401, 403, 503):
                    log.warning("ingesta %s (auth/config); queda en spool para reintentar", r.status_code)
                    return False
                log.warning("respuesta inesperada %s: %s", r.status_code, r.text[:200])
            except httpx.HTTPError as exc:
                sin_red = True
                log.warning("error de red (intento %s/%s): %s", intento, self._max, exc)
            await asyncio.sleep(espera)
            espera = min(espera * 2, 30)
        log.warning("agotados los reintentos; queda en spool: %s", ruta.name)
        return not sin_red  # un 5xx puede ser cosa de este mensaje: no bloquea a los demás
