"""Pruebas de la capa de mapeo de analizadores (lab/mapeo.py).

Verifican: código de fabricante → clave canónica, PARIDAD de las conversiones de unidad con
pdf-parser.ts, semicuantitativos, derivación del diferencial, y recogida de no reconocidos.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.lab import mapeo
from app.schemas_lab import ObservacionAnalizador, ResultadoAnalizador


def _resultado(observaciones, fabricante=None, muestra="M-1"):
    return ResultadoAnalizador(
        muestra_id=muestra,
        instrumento_id="test-1",
        fabricante=fabricante,
        observaciones=observaciones,
        momento=datetime(2026, 7, 25, tzinfo=UTC),
        formato_origen="json",
    )


def _obs(codigo, valor, unidad=""):
    return ObservacionAnalizador(codigo_prueba=codigo, valor=valor, unidad=unidad)


# --- Conversión de unidades: paridad con pdf-parser.ts ---

@pytest.mark.parametrize(
    "clave, clave_conv, valor, unidad, esperado",
    [
        ("gluc", None, 5.0, "mmol/L", round(5.0 * 18.016, 4)),
        ("creat", None, 88.4, "umol/L", 1.0),
        ("creat", None, 176.8, "µmol/L", 2.0),
        ("bun", "urea", 10.0, "mmol/L", 28.0),
        ("bun", "urea", 50.0, "mg/dL", round(50.0 * 0.467, 4)),
        ("bun", "bun", 5.0, "mmol/L", 14.0),
        ("bili", None, 17.1, "umol/L", 1.0),
        ("calc", None, 2.0, "mmol/L", round(2.0 * 4.008, 4)),
        ("colest", None, 5.0, "mmol/L", round(5.0 * 38.67, 4)),
        ("t4_total", None, 2.0, "ug/dL", 2.0),  # unidad nativa (la de Thrall) → sin cambio
        ("t4_total", None, 25.74, "nmol/L", 2.0),
        ("t4_libre", None, 25.74, "pmol/L", 2.0),
        ("ca_ion", None, 1.25, "mmol/L", round(1.25 * 4.008, 4)),
        ("hgb", None, 150.0, "g/L", 15.0),
        ("gluc", None, 90.0, "mg/dL", 90.0),  # unidad nativa → sin cambio
        ("gluc", None, 90.0, "", 90.0),  # sin unidad → sin cambio
    ],
)
def test_conversion_unidad(clave, clave_conv, valor, unidad, esperado):
    assert mapeo.convertir_unidad(clave, clave_conv, valor, unidad) == esperado


# --- Parseo de valores ---

@pytest.mark.parametrize(
    "entrada, esperado",
    [("12.3", 12.3), ("1,5", 1.5), ("<0.1", 0.1), (">1000", 1000.0), ("  7 ", 7.0), ("NEG", None), ("", None)],
)
def test_parsear_valor_numerico(entrada, esperado):
    assert mapeo.parsear_valor_numerico(entrada) == esperado


def test_valor_negativo_aceptado():
    # Exceso de base puede ser negativo: NO se descarta (a diferencia del PDF).
    assert mapeo.parsear_valor_numerico("-3.5") == -3.5


@pytest.mark.parametrize(
    "entrada, esperado",
    [("+++", "+++"), ("++", "++"), ("+", "+"), ("Negativo", "neg"), ("trazas", "+"), ("25", None)],
)
def test_parsear_semicuantitativo(entrada, esperado):
    assert mapeo.parsear_semicuantitativo(entrada) == esperado


# --- Mapeo de resultados completos ---

def test_mapeo_panel_bioquimico():
    res = _resultado([
        _obs("GLU", "5.0", "mmol/L"),
        _obs("CREA", "1.2", "mg/dL"),
        _obs("ALB", "3.1", "g/dL"),
    ])
    mapeado = mapeo.mapear_resultado(res)
    assert set(mapeado.analitos) == {"gluc", "creat", "alb"}
    assert mapeado.analitos["gluc"].valor == round(5.0 * 18.016, 4)
    assert mapeado.analitos["creat"].valor == 1.2
    assert mapeado.no_mapeados == []


def test_semicuantitativo_orina():
    res = _resultado([_obs("UPRO", "+++")])
    mapeado = mapeo.mapear_resultado(res)
    assert mapeado.analitos["uri-prot"].valor == "+++"
    assert mapeado.analitos["uri-prot"].es_semicuantitativo is True


def test_derivacion_diferencial_desde_absolutos():
    # WBC 10, neutrófilos # 7 → neutro% derivado = 70
    res = _resultado([_obs("WBC", "10", "x10^3/uL"), _obs("NEU#", "7", "x10^3/uL")])
    mapeado = mapeo.mapear_resultado(res)
    assert mapeado.analitos["neutro"].valor == 70.0
    assert mapeado.analitos["neutro"].valor_original == "(derivado)"


def test_codigo_desconocido_va_a_no_mapeados():
    res = _resultado([_obs("XYZ_RARO", "1.0"), _obs("GLU", "90", "mg/dL")])
    mapeado = mapeo.mapear_resultado(res)
    assert "XYZ_RARO" in mapeado.no_mapeados
    assert "gluc" in mapeado.analitos


def test_primer_match_gana():
    res = _resultado([_obs("GLU", "90", "mg/dL"), _obs("GLUCOSA", "120", "mg/dL")])
    mapeado = mapeo.mapear_resultado(res)
    assert mapeado.analitos["gluc"].valor == 90.0  # el primero gana, como en el PDF


def test_vendor_bionote_codigos_especificos():
    res = _resultado([_obs("CPL", "150"), _obs("CORTISOL", "3.0", "ug/dL")], fabricante="bionote")
    m = mapeo.mapear_resultado(res)
    assert "pli" in m.analitos and "cortisol_bas" in m.analitos
    assert m.no_mapeados == []


def test_vendor_bionote_t4_en_ugdl_ya_es_la_unidad_nativa():
    # Bionote reporta T4 en ug/dL, que desde el 2026-09-26 es la unidad de la app (la de Thrall):
    # sin unidad explícita, unidad_defecto no debe convertirlo.
    res = _resultado([_obs("T4", "2.0")], fabricante="bionote")
    m = mapeo.mapear_resultado(res)
    assert m.analitos["t4_total"].valor == 2.0


def test_vendor_horiba_diferencial_3partes():
    res = _resultado([_obs("GRA%", "65", "%"), _obs("MID%", "5", "%"), _obs("LY%", "30", "%")], fabricante="horiba")
    m = mapeo.mapear_resultado(res)
    assert m.analitos["neutro"].valor == 65.0
    assert m.analitos["mono"].valor == 5.0  # MID ≈ monocitos (sólo en la tabla de Horiba)
    assert m.analitos["linfo"].valor == 30.0


def test_pistas_paciente_se_propagan():
    res = ResultadoAnalizador(
        muestra_id="M-9",
        instrumento_id="test-1",
        observaciones=[_obs("GLU", "90", "mg/dL")],
        momento=datetime(2026, 7, 25, tzinfo=UTC),
        pistas_paciente={"especie_texto": "Canino", "nombre_mascota": "Fido"},
    )
    mapeado = mapeo.mapear_resultado(res)
    assert mapeado.paciente.especie_texto == "Canino"


# --- Sedimento urinario: por campo de gran aumento, nunca por volumen ---

@pytest.mark.parametrize("unidad", ["", "/hpf", "/HPF", "cel/campo"])
def test_el_sedimento_por_campo_se_importa_tal_cual(unidad):
    """Sin unidad se asume la del intervalo (/hpf, Fundamentals p. 548)."""
    res = mapeo.mapear_resultado(_resultado([_obs("URBC", "12", unidad), _obs("UWBC", "3", unidad)]))

    assert res.analitos["rbc_uri"].valor == 12
    assert res.analitos["wbc_uri"].valor == 3


@pytest.mark.parametrize("unidad", ["/uL", "/μL", "/µL", "cells/uL", "/mL", "/L"])
def test_el_sedimento_por_volumen_no_se_importa(unidad):
    """Un analizador automático informa por volumen (Fundamentals p. 623) y no hay factor fijo a
    /hpf (p. 610). 20 eritrocitos/μL es una orina normal; importado como 20/hpf sería hematuria."""
    res = mapeo.mapear_resultado(_resultado([_obs("URBC", "20", unidad), _obs("UWBC", "20", unidad)]))

    assert "rbc_uri" not in res.analitos and "wbc_uri" not in res.analitos
    assert res.no_mapeados == ["URBC", "UWBC"]


def test_la_regla_de_volumen_no_toca_otros_recuentos():
    """Las plaquetas en /μL se siguen convirtiendo: la exclusión es sólo del sedimento."""
    res = mapeo.mapear_resultado(_resultado([_obs("PLT", "250000", "/uL")]))

    assert res.analitos["plt"].valor == 250


# --- Unidades declaradas por el equipo ---

@pytest.mark.parametrize(
    "codigo, valor, unidad, clave, esperado",
    [
        ("WBC", "8.5", "10*3/uL", "wbc", 8.5),  # UCUM, la grafía de HL7
        ("WBC", "8.5", "x10³/µL", "wbc", 8.5),
        ("WBC", "8.5", "10^9/L", "wbc", 8.5),
        ("WBC", "8.5", "G/L", "wbc", 8.5),
        ("WBC", "8500", "cells/uL", "wbc", 8.5),
        ("RBC", "6.1", "10E6/uL", "rbc", 6.1),
        ("HGB", "150", "G/L", "hgb", 15.0),
        ("NA", "145", "mmol/L", "sodio", 145.0),
        ("ALT", "50", "IU/L", "alt", 50.0),
        ("CRP", "12", "ug/mL", "crp", 12.0),
    ],
)
def test_reconoce_las_grafias_de_la_misma_unidad(codigo, valor, unidad, clave, esperado):
    m = mapeo.mapear_resultado(_resultado([_obs(codigo, valor, unidad)]))
    assert m.retenidos == []
    assert m.analitos[clave].valor == esperado


@pytest.mark.parametrize(
    "codigo, valor, unidad",
    [
        ("CREA", "1.2", "banana"),
        ("CRP", "1.2", "mg/dL"),  # 12 mg/L
        ("WBC", "80", "/uL"),  # leucopenia extrema: como 80 x10³/μL sería leucocitosis
        ("HCT", "45", "L/L"),
    ],
)
def test_una_magnitud_dudosa_se_retiene_y_no_se_importa(codigo, valor, unidad):
    m = mapeo.mapear_resultado(_resultado([_obs(codigo, valor, unidad)]))
    assert m.analitos == {} and m.no_mapeados == []
    assert [(r.codigo_prueba, r.valor, r.unidad) for r in m.retenidos] == [(codigo, valor, unidad)]


def test_toda_unidad_por_defecto_es_utilizable():
    """Una `unidad_defecto` mal escrita en las tablas retendría siempre ese analito."""
    for fabricante in (None, "abaxis", "horiba", "bionote"):
        for codigo, e in mapeo._indice(fabricante).items():
            if e["clave"] in mapeo.CLAVES_SEMICUANTITATIVAS:
                continue
            _, motivo = mapeo.normalizar_a_nativa(e["clave"], e["clave_conv"], 5000.0, e["unidad_defecto"])
            assert motivo == "", (fabricante, codigo, e)


# --- Límites de medición ---

@pytest.mark.parametrize(
    "valor, bandera, esperado",
    [(">700", None, ">"), ("<= 5", None, "<"), ("≥5", None, ">"), ("700", ">", ">"), ("90", "H", ""), ("90", None, "")],
)
def test_calificador(valor, bandera, esperado):
    assert mapeo.extraer_calificador(valor, bandera) == esperado


def test_un_limite_conserva_el_signo_y_no_deriva_porcentajes():
    m = mapeo.mapear_resultado(_resultado([_obs("WBC", ">200", "10^3/uL"), _obs("NEU#", "150", "10^3/uL")]))
    assert (m.analitos["wbc"].valor, m.analitos["wbc"].calificador) == (200.0, ">")
    assert "neutro" not in m.analitos


@pytest.mark.parametrize("valor", ["1:128", "10-20", "1,234.5"])
def test_no_lee_solo_el_principio_de_un_valor_compuesto(valor):
    assert mapeo.parsear_valor_numerico(valor) is None


# --- Equipos piloto: unidades de su documentación ---

@pytest.mark.parametrize(
    "codigo, clave, comun, si, unidad_si",
    [
        ("ALB", "alb", 6.5, "65", "g/L"),
        ("TP", "prot", 14.0, "140", "g/L"),
        ("GLOB", "glob", 11.0, "110", "g/L"),
        ("BUN", "bun", 180.0, "64.3", "mmol urea/L"),
        ("CA", "calc", 16.0, "4.0", "mmo\\L"),  # la barra invertida es del propio equipo
        ("CHOL", "colest", 520.0, "13.5", "mmol/L"),
        ("CRE", "creat", 20.0, "1768", "umol/L"),
        ("GLU", "gluc", 700.0, "38.9", "mmol/L"),
        ("MG", "magnesio", 8.0, "3.29", "mmol/L"),
        ("PHOS", "fosf", 20.0, "6.46", "mmol/L"),
        ("T4", "t4_total", 8.0, "103", "nmol/L"),
        ("TBIL", "bili", 30.0, "513", "umol/L"),
        ("UA", "ac_urico", 25.0, "1488", "umol/L"),
    ],
)
def test_vetscan_vs2_tabla_c2(codigo, clave, comun, si, unidad_si):
    """Manual del VS2, tabla C-2: el mismo límite superior en unidades comunes y SI. Comprueba los
    factores contra el fabricante. Sin unidad se asumen las comunes, que son las de fábrica."""
    en_si = mapeo.mapear_resultado(_resultado([_obs(codigo, si, unidad_si)], fabricante="abaxis"))
    assert en_si.analitos[clave].valor == pytest.approx(comun, rel=0.01)
    sin_unidad = mapeo.mapear_resultado(_resultado([_obs(codigo, str(comun))], fabricante="abaxis"))
    assert sin_unidad.analitos[clave].valor == comun


@pytest.mark.parametrize(
    "codigo, clave, estandar, mmol, internacional, esperado",
    [
        # Manual ABX Micros ES60, tabla 6-1 («Standard» es el de fábrica).
        ("WBC", "wbc", ("8.5", "10³/mm³"), ("8.5", "10⁹/L"), ("8.5", "10⁹/L"), 8.5),
        ("GRA#", "neutro_abs", ("5", "10³/mm³"), ("5", "10⁹/L"), ("5", "10⁹/L"), 5.0),
        ("RBC", "rbc", ("7", "10⁶/mm³"), ("7", "10¹²/L"), ("7", "10¹²/L"), 7.0),
        ("HGB", "hgb", ("15", "g/dL"), ("9.31", "mmol/L"), ("150", "g/L"), 15.0),
        ("HCT", "hct", ("45", "%"), ("0.45", "l/L"), ("0.45", "l/L"), 45.0),
        ("MCV", "vcm", ("66", "µm³"), ("66", "fl"), ("66", "fl"), 66.0),
        ("MCH", "hcm", ("24", "pg"), ("1.49", "fmol"), ("24", "pg"), 24.0),
        ("MCHC", "chcm", ("34", "g/dL"), ("21.1", "mmol/L"), ("340", "g/L"), 34.0),
        ("PLT", "plt", ("300", "10³/mm³"), ("300", "10⁹/L"), ("300", "10⁹/L"), 300.0),
        ("PCT", "pct", ("0.3", "%"), ("0.3", "10⁻²/L"), ("0.3", "10⁻²/L"), 0.3),
    ],
)
def test_horiba_sistemas_de_unidades(codigo, clave, estandar, mmol, internacional, esperado):
    for valor, unidad in (estandar, mmol, internacional):
        m = mapeo.mapear_resultado(_resultado([_obs(codigo, valor, unidad)], fabricante="horiba"))
        assert m.analitos[clave].valor == pytest.approx(esperado, rel=0.01), unidad


@pytest.mark.parametrize(
    "codigo, clave, valor, unidad, esperado",
    [
        ("D-DIMER", "ddimeros", "0.3", "ug/ml", 300.0),
        ("SAA", "saa", "10", "ug/ml", 10.0),
        ("CRP", "crp", "20", "mg/L", 20.0),
        ("CPL", "pli", "200", "ng/ml", 200.0),
        ("CORTISOL", "cortisol_bas", "3", "ug/dl", 3.0),
        ("T4", "t4_total", "2", "ug/dl", 2.0),
        ("CTSH", "tsh", "0.5", "ng/ml", 0.5),
        ("P4", "progesterona", "5", "ng/mL", 5.0),
        ("NT-PROBNP", "nt_probnp", "900", "pmol/L", 900.0),
        ("TNI", "ctni", "0.1", "ng/ml", 0.1),
        ("SDMA", "sdma", "14", "ug/dL", 14.0),
    ],
)
def test_vcheck_unidades_del_catalogo(codigo, clave, valor, unidad, esperado):
    """Catálogo Vcheck EN rev. 9.1. Con la unidad escrita y sin ella tiene que dar lo mismo."""
    for u in (unidad, ""):
        m = mapeo.mapear_resultado(_resultado([_obs(codigo, valor, u)], fabricante="bionote"))
        assert m.analitos[clave].valor == pytest.approx(esperado)


def test_enzimas_en_microkatal():
    m = mapeo.mapear_resultado(_resultado([_obs("ALT", "1.5", "ukat/L")], fabricante="abaxis"))
    assert m.analitos["alt"].valor == 90.0
