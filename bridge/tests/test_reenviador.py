"""Fiabilidad del reenviador: spool, éxito borra, error de red conserva, 422 aparta."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest

from bridge.modelo import Observacion, Resultado
from bridge.reenviador import Reenviador


def _resultado():
    return Resultado(
        muestra_id="M-1",
        instrumento_id="t-1",
        observaciones=[Observacion(codigo_prueba="GLU", valor="90", unidad="mg/dL")],
        momento=datetime(2026, 7, 25, tzinfo=timezone.utc),
    )


def _reenviador(tmp_path, handler):
    cliente = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Reenviador("http://x", "k", str(tmp_path), cliente=cliente)


async def test_exito_borra_del_spool(tmp_path):
    def handler(req):
        return httpx.Response(200, json={"ok": True})

    r = _reenviador(tmp_path, handler)
    r.encolar(_resultado())
    await r.drenar_spool()
    await r.cerrar()
    assert list(tmp_path.glob("*.json")) == []


async def test_error_de_red_conserva_en_spool(tmp_path):
    def handler(req):
        raise httpx.ConnectError("sin red")

    r = _reenviador(tmp_path, handler)
    r._max = 1  # no esperar reintentos largos en el test
    r.encolar(_resultado())
    await r.drenar_spool()
    await r.cerrar()
    assert len(list(tmp_path.glob("*.json"))) == 1  # sigue pendiente


async def test_422_se_aparta(tmp_path):
    def handler(req):
        return httpx.Response(422, json={"detail": "malo"})

    r = _reenviador(tmp_path, handler)
    r.encolar(_resultado())
    await r.drenar_spool()
    await r.cerrar()
    assert list(tmp_path.glob("*.json")) == []
    assert len(list(tmp_path.glob("*.rechazado"))) == 1


async def test_drenar_spool_reenvia_pendientes(tmp_path):
    estado = {"fallar": True}

    def handler(req):
        if estado["fallar"]:
            raise httpx.ConnectError("sin red")
        return httpx.Response(200, json={"ok": True})

    r = _reenviador(tmp_path, handler)
    r._max = 1
    r.encolar(_resultado())
    await r.drenar_spool()
    assert len(list(tmp_path.glob("*.json"))) == 1

    estado["fallar"] = False
    await r.drenar_spool()
    await r.cerrar()
    assert list(tmp_path.glob("*.json")) == []


async def test_sin_id_de_muestra_se_aparta_sin_enviar(tmp_path):
    from bridge.main import _procesar

    peticiones = []

    def handler(req):
        peticiones.append(req)
        return httpx.Response(200, json={"ok": True})

    r = _reenviador(tmp_path, handler)
    res = _resultado()
    res.muestra_id = "  "
    assert _procesar([res], r) is True  # está a salvo en disco: se puede confirmar
    await r.drenar_spool()
    await r.cerrar()
    assert peticiones == []
    apartados = list(tmp_path.glob("*.sin_muestra"))
    assert len(apartados) == 1 and '"GLU"' in apartados[0].read_text(encoding="utf-8")


async def test_envia_en_orden_de_llegada_y_para_si_no_hay_red(tmp_path):
    estado, intentos = {"red": False}, []

    def handler(req):
        intentos.append(json.loads(req.content)["muestra_id"])
        if not estado["red"]:
            raise httpx.ConnectError("sin red")
        return httpx.Response(200)

    r = _reenviador(tmp_path, handler)
    r._max = 1
    ids = [f"M-{i}" for i in range(6)]
    for muestra in ids:
        res = _resultado()
        res.muestra_id = muestra
        r.encolar(res)
    await r.drenar_spool()
    assert intentos == ["M-0"]

    intentos.clear()
    estado["red"] = True
    await r.drenar_spool()
    await r.cerrar()
    assert intentos == ids


async def test_servir_envia_lo_nuevo_sin_esperar_al_intervalo(tmp_path):
    enviado = asyncio.Event()

    def handler(req):
        enviado.set()
        return httpx.Response(200)

    r = _reenviador(tmp_path, handler)
    tarea = asyncio.create_task(r.servir(intervalo=3600))
    await asyncio.sleep(0.01)  # ya drenó el spool vacío y está esperando
    r.encolar(_resultado())
    await asyncio.wait_for(enviado.wait(), 5)
    tarea.cancel()
    await r.cerrar()
