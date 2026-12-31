"""Parseo de tramas HL7 v2 (PCD-01) y ASTM crudas → modelo canónico del puente."""

from __future__ import annotations

from datetime import datetime, timezone

from bridge.adaptadores.astm_generico import parsear_astm
from bridge.adaptadores.hl7v2 import parsear_hl7

# --- HL7 v2 ORU^R01 estilo Bionote Vcheck (PCD-01) ---
HL7 = "\r".join([
    r"MSH|^~\&|VCHECK|BIONOTE|||20260725100000||ORU^R01|MSG0001|P|2.6",
    r"PID|1||PID123||Fido^^^^||||||||||||",
    r"OBR|1||SAMP-001|^^^PANEL",
    r"OBX|1|NM|CORT^Cortisol^L||3.2|ug/dL|1-6|N|||F",
    r"OBX|2|NM|CRP^C-Reactive Protein^L||8.5|mg/L|0-10|N|||F",
    r"L|1|N",
])

# --- ASTM E1394 estilo Abaxis VetScan ---
ASTM = "\r".join([
    r"H|\^&|||VetScan^VS2||||||||P|1",
    r"P|1||PID9||Michi|||F||||Felino",  # nombre=campo6, sexo=campo9, especie=campo13
    r"O|1|SAMP-042||^^^PANEL|R",
    r"R|1|^^^GLU|118|mg/dL||N||F",
    r"R|2|^^^CREA|1.4|mg/dL||H||F",
    r"L|1|N",
])


def test_hl7_extrae_muestra_y_observaciones():
    resultados = parsear_hl7(HL7, instrumento_id="bionote-1", fabricante="bionote")
    assert len(resultados) == 1
    r = resultados[0]
    assert r.muestra_id == "SAMP-001"
    assert r.formato_origen == "hl7v2"
    assert r.fabricante == "bionote"
    codigos = {(o.codigo_prueba, o.valor, o.unidad) for o in r.observaciones}
    assert codigos == {("CORT", "3.2", "ug/dL"), ("CRP", "8.5", "mg/L")}
    assert r.pistas_paciente.nombre_mascota == "Fido"
    assert r.momento == datetime(2026, 7, 25, 10, 0, 0, tzinfo=timezone.utc)  # MSH-7


def test_astm_extrae_muestra_y_observaciones():
    resultados = parsear_astm(ASTM, instrumento_id="vetscan-1", fabricante="abaxis")
    assert len(resultados) == 1
    r = resultados[0]
    assert r.muestra_id == "SAMP-042"
    assert r.formato_origen == "astm"
    obs = {o.codigo_prueba: (o.valor, o.unidad, o.bandera) for o in r.observaciones}
    assert obs["GLU"] == ("118", "mg/dL", None)
    assert obs["CREA"] == ("1.4", "mg/dL", "H")
    assert r.pistas_paciente.especie_texto == "Felino"


def test_payload_serializable():
    r = parsear_hl7(HL7)[0]
    payload = r.payload()
    assert payload["muestra_id"] == "SAMP-001"
    assert payload["formato_origen"] == "hl7v2"
    assert len(payload["observaciones"]) == 2
    assert "momento" in payload


def test_mensaje_no_hl7_devuelve_vacio():
    assert parsear_hl7("esto no es HL7") == []


def test_dos_pacientes_en_un_mensaje_no_comparten_pistas():
    astm = "\r".join([
        "H|x", "P|1||1||Fido", "O|1|S-1", "R|1|^^^GLU|90", "P|2||2||Michi", "O|1|S-2", "R|1|^^^GLU|300",
    ])
    hl7 = "\r".join([
        r"MSH|^~\&|V", "PID|1||1||Fido", "OBR|1||S-1", "OBX|1|NM|GLU||90",
        "PID|2||2||Michi", "OBR|1||S-2", "OBX|1|NM|GLU||300",
    ])
    for resultados in (parsear_astm(astm), parsear_hl7(hl7)):
        assert [(r.muestra_id, r.pistas_paciente.nombre_mascota) for r in resultados] == [
            ("S-1", "Fido"), ("S-2", "Michi"),
        ]


def test_resultado_sin_orden_no_cuelga_del_paciente_anterior():
    trama = "H|x\rP|1\rO|1|S-1\rR|1|^^^GLU|90\rP|2\rR|1|^^^ALT|500"
    assert [o.codigo_prueba for r in parsear_astm(trama) for o in r.observaciones] == ["GLU"]


def test_id_de_muestra_no_es_la_posicion_ni_el_nombre():
    con_posicion = parsear_astm("P|1||1||Luna\rO|1|S-1^2^14\rR|1|^^^GLU|90")
    sin_id = parsear_astm("P|1||1||Luna\rO|1|^^\rR|1|^^^GLU|90")
    assert con_posicion[0].muestra_id == "S-1"
    assert sin_id[0].muestra_id == ""


def test_hl7_numerico_estructurado_conserva_el_comparador():
    hl7 = "MSH|^~\\&|V\rOBR|1||S-1\rOBX|1|SN|GLU||>^700|mg/dL"
    assert parsear_hl7(hl7)[0].observaciones[0].valor == ">700"


def test_astm_usa_el_codigo_del_fabricante_y_no_el_loinc():
    for campo in ("^^^WBC", "^^^WBC^6690-2", "6690-2^^^WBC", "WBC"):
        r = parsear_astm(f"O|1|S-1\rR|1|{campo}|8.5|10^3/mm3")[0].observaciones[0]
        assert (r.codigo_prueba, r.unidad) == ("WBC", "10^3/mm3")
