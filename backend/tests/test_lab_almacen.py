"""El almacén no pierde ni mezcla resultados: varias máquinas, varias clínicas, IDs reutilizados."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app import db
from app.lab import almacen as modulo
from app.lab.almacen import AlmacenResultados
from app.schemas_lab import (
    PacientePistas,
    ResultadoAnalizador,
    ResultadoMapeado,
    ValorAnalito,
    ValorRetenido,
)

T0 = datetime(2026, 7, 25, 10, tzinfo=UTC)


def _res(valores, *, tenant="a", muestra="S-1", equipo="q-1", minuto=0, nombre=None, sin_mapear=()):
    return ResultadoMapeado(
        tenant=tenant,
        muestra_id=muestra,
        instrumento_id=equipo,
        momento=T0 + timedelta(minutes=minuto),
        analitos={k: ValorAnalito(clave=k, valor=v) for k, v in valores.items()},
        paciente=PacientePistas(nombre_mascota=nombre) if nombre else None,
        no_mapeados=list(sin_mapear),
    )


def _valores(almacen, muestra="S-1", tenant="a"):
    res = almacen.obtener(muestra, tenant)
    return {k: v.valor for k, v in res.analitos.items()} if res else None


def test_dos_equipos_con_la_misma_muestra_se_fusionan():
    a = AlmacenResultados()
    a.guardar(_res({"hct": 20.0}, equipo="hema", nombre="Fido", sin_mapear=["X"]))
    a.guardar(_res({"gluc": 90.0}, equipo="quim", minuto=1, sin_mapear=["X", "Y"]))
    res = a.obtener("s-1", "a")
    assert _valores(a) == {"hct": 20.0, "gluc": 90.0}
    assert res.instrumento_id == "hema, quim"
    assert res.paciente.nombre_mascota == "Fido"
    assert res.no_mapeados == ["X", "Y"]
    assert len(a.pendientes("a")) == 1


def test_gana_el_momento_mas_reciente_aunque_llegue_antes():
    a = AlmacenResultados()
    a.guardar(_res({"gluc": 300.0}, minuto=30))
    a.guardar(_res({"gluc": 90.0}, minuto=0))
    assert _valores(a) == {"gluc": 300.0}


def test_momento_sin_zona_no_rompe_la_fusion():
    a = AlmacenResultados()
    a.guardar(_res({"gluc": 90.0}))
    a.guardar(_res({"alt": 50.0}).model_copy(update={"momento": datetime(2026, 7, 25, 11)}))
    assert _valores(a) == {"gluc": 90.0, "alt": 50.0}


def test_otra_clinica_con_el_mismo_id_no_pisa_ni_desaloja():
    a = AlmacenResultados(max_entradas=2)
    a.guardar(_res({"gluc": 90.0}))
    for i in range(1, 5):
        a.guardar(_res({"alt": 50.0}, tenant="b", muestra=f"S-{i}"))
    assert _valores(a) == {"gluc": 90.0}
    assert len(a.pendientes("b")) == 2


def test_id_reutilizado_no_mezcla_pacientes(monkeypatch):
    a = AlmacenResultados()
    a.guardar(_res({"hct": 20.0}, nombre="Fido"))
    a.guardar(_res({"gluc": 90.0}, nombre="Michi", minuto=5))
    assert _valores(a) == {"gluc": 90.0}

    reloj = [0.0]
    monkeypatch.setattr(modulo.time, "monotonic", lambda: reloj[0])
    b = AlmacenResultados()
    b.guardar(_res({"hct": 20.0}))
    reloj[0] = modulo.VENTANA_FUSION_SEGUNDOS + 1
    b.guardar(_res({"gluc": 90.0}))
    assert _valores(b) == {"gluc": 90.0}


def test_persistencia_separa_clinicas_y_recarga_en_orden_de_llegada():
    db.inicializar_db()
    for tenant, muestra in (("a", "PER-1"), ("b", "PER-1"), ("a", "PER-2")):
        res = _res({"gluc": 90.0}, tenant=tenant, muestra=muestra)
        db.guardar_resultado_lab(tenant, muestra, res.momento.isoformat(), res.model_dump_json())
    cargados = [ResultadoMapeado.model_validate_json(p) for p in db.cargar_resultados_lab()]
    propios = [(r.tenant, r.muestra_id) for r in cargados if r.muestra_id.startswith("PER-")]
    assert propios == [("a", "PER-1"), ("b", "PER-1"), ("a", "PER-2")]


def test_id_de_muestra_en_blanco_se_rechaza():
    with pytest.raises(ValidationError):
        ResultadoAnalizador(
            muestra_id="   ", instrumento_id="q", momento=T0,
            observaciones=[{"codigo_prueba": "GLU", "valor": "90"}],
        )


def test_los_retenidos_sobreviven_a_la_fusion_sin_repetirse():
    retenido = ValorRetenido(codigo_prueba="MG", valor="0.8", unidad="mmol/L", motivo="x")
    a = AlmacenResultados()
    a.guardar(_res({"hct": 20.0}).model_copy(update={"retenidos": [retenido]}))
    a.guardar(_res({"gluc": 90.0}, minuto=1).model_copy(update={"retenidos": [retenido]}))
    assert a.obtener("S-1", "a").retenidos == [retenido]
