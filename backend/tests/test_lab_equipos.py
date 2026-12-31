"""Indicador de equipos: el puente informa, el navegador consulta y pide reconectar."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import obtener_config
from app.lab import equipos as modulo
from app.lab.equipos import equipos
from app.main import app

CLAVES = {"a": "clave-de-a", "b": "clave-de-b"}


@pytest.fixture
def cliente(monkeypatch):
    cfg = obtener_config()
    monkeypatch.setattr(cfg, "lab_api_keys", [f"clinica-{k}:{v}" for k, v in CLAVES.items()])
    monkeypatch.setattr(cfg, "registro_allowlist", ["equipos-a@example.com=clinica-a"])
    equipos._datos.clear()
    with TestClient(app) as c:
        yield c
    equipos._datos.clear()


@pytest.fixture
def reloj(monkeypatch):
    instante = [1000.0]
    monkeypatch.setattr(modulo.time, "monotonic", lambda: instante[0])
    return instante


def _sesion(cliente):
    datos = {"nombre": "V", "apellido": "V", "email": "equipos-a@example.com", "password": "clave-segura-1"}
    r = cliente.post("/api/auth/registro", json=datos)
    if r.status_code == 409:
        r = cliente.post("/api/auth/login", json=datos)
    assert r.status_code == 200, r.text
    return {"X-CSRF-Token": r.json()["csrf"]}


def _informar(cliente, clinica="a", equipo="vcheck-1", conectado=False):
    r = cliente.post(
        "/api/lab/estado",
        json={"equipos": [{"instrumento_id": equipo, "conectado": conectado, "detalle": "x"}]},
        headers={"Authorization": f"Bearer {CLAVES[clinica]}"},
    )
    assert r.status_code == 200, r.text
    return r.json()["reconectar"]


def _pedir(cliente, csrf, equipo="vcheck-1"):
    return cliente.post("/api/lab/reconectar", json={"instrumento_id": equipo}, headers=csrf).status_code


def test_la_peticion_llega_al_puente_una_sola_vez(cliente):
    csrf = _sesion(cliente)
    assert _informar(cliente) == []
    assert _pedir(cliente, csrf) == 202
    assert _informar(cliente, conectado=True) == ["vcheck-1"]
    assert _informar(cliente, conectado=True) == []
    [equipo] = cliente.get("/api/lab/equipos").json()
    assert equipo["conectado"] is True and equipo["puente_activo"] is True


def test_cada_clinica_solo_ve_y_toca_lo_suyo(cliente):
    csrf = _sesion(cliente)
    _informar(cliente, "b", "equipo-de-b")
    assert cliente.get("/api/lab/equipos").json() == []
    assert _pedir(cliente, csrf, "equipo-de-b") == 404
    assert _informar(cliente, "b", "equipo-de-b") == []


def test_un_puente_callado_deja_sus_equipos_sin_conexion(cliente, reloj):
    csrf = _sesion(cliente)
    _informar(cliente, conectado=True)
    reloj[0] += modulo.CADUCIDAD_INFORME_S + 1
    [equipo] = cliente.get("/api/lab/equipos").json()
    assert equipo["conectado"] is False and equipo["puente_activo"] is False
    assert _pedir(cliente, csrf) == 409


def test_un_equipo_retirado_se_olvida(cliente, reloj):
    _informar(cliente, equipo="viejo")
    reloj[0] += modulo.OLVIDO_S + 1
    _informar(cliente, equipo="nuevo")
    assert [e.instrumento_id for e in equipos.listar("clinica-a")] == ["nuevo"]


def test_autenticacion(cliente):
    assert cliente.get("/api/lab/equipos").status_code == 401
    assert cliente.post("/api/lab/estado", json={"equipos": []}).status_code == 401
    _sesion(cliente)
    assert _pedir(cliente, {}) == 403  # sin CSRF
