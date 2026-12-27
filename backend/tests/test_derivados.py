"""Hechos que el servidor calcula y entrega (PLAN_SEGURIDAD_IA_CLAUDE §Nivel 1).

La motivación está medida: en la corrida del 2026-08-07 el modelo estadió como IRIS 4 a un felino
con creatinina 3.4 mg/dL, que por la tabla es estadio 3. La tabla es aritmética pura y ya vive en
`data/ajustes_clinicos.json`; pedirle a un 4B que la aplique de memoria es regalar errores que
después hay que detectar con una guarda y corregir gastando otra llamada al Space.

`estadio_iris` es un puerto de `estadificarIris` en `frontend/src/analisis.ts`. La paridad con el
motor TS real la comprueba `test_paridad_motor.py`; aquí se fijan las decisiones del puerto.
"""

from __future__ import annotations

import json

from app.motor.derivados import (
    estadio_iris,
    hechos_derivados,
    ratio_albumina_globulina,
    ratio_na_k,
)
from app.motor.gravedad import evaluar
from app.schemas import PacienteEntrada


def _pac(especie="canino", edad=48, raza="Mestizo") -> PacienteEntrada:
    return PacienteEntrada(especie=especie, raza=raza, edad_meses=edad, sexo="Macho")


def _hallazgos(valores: dict, pac: PacienteEntrada):
    return evaluar(valores, pac)


# --- Estadiaje IRIS --------------------------------------------------------------------------

def test_la_creatinina_sola_no_escala_el_estadio():
    """Creatinina felina 3.4, sin SDMA → estadio 3.

    Es la mitad que confundió a quien redactó el informe del 2026-08-07: estadiar por creatinina
    y parar ahí. Ver el caso siguiente.
    """
    pac = _pac("felino")
    iris = estadio_iris(_hallazgos({"creat": 3.4}, pac), pac)

    assert iris is not None
    assert iris.estadio == 3


def test_el_caso_dorado_que_estaba_mal_etiquetado():
    """`erc-felino-sdma-iris4`: creatinina 3.4 **con SDMA 42** → estadio 4, no 3.

    El informe del 2026-08-07 anotó como defecto que el modelo dijera «estadio 4». Verificado el
    2026-08-09: el modelo acertaba. La SDMA de 42 supera el corte felino del estadio 3 (38) y
    escala a 4, que es lo que hace el motor validado. El caso dorado se llamaba `…iris3` y se
    renombró.

    Esta prueba existe para que el error no vuelva por la puerta de atrás: si alguien «arregla»
    la escalada por SDMA para que cuadre con el nombre viejo, falla aquí.
    """
    pac = _pac("felino")
    valores = {"creat": 3.4, "sdma": 42, "upc": 0.9}

    iris = estadio_iris(_hallazgos(valores, pac), pac)

    assert iris is not None
    assert iris.estadio == 4
    assert iris.subestadio == "proteinúrico"
    assert "SDMA" in iris.nota, "la escalada tiene que ir explicada, no aparecer sin más"


def test_un_panel_sin_azotemia_no_se_estadia():
    """La limitación DELIBERADA que documenta `ajustes_clinicos.json`: la guía IRIS estadia
    pacientes ya diagnosticados sobre muestras seriadas. Con una analítica suelta sólo se emite
    estadio si la creatinina o la SDMA salen de rango; si no, se estadiarían perros sanos.
    """
    pac = _pac("canino")
    assert estadio_iris(_hallazgos({"creat": 1.0}, pac), pac) is None
    assert estadio_iris(_hallazgos({"hct": 45.0}, pac), pac) is None


def test_la_sdma_discrepante_sube_un_estadio_y_lo_dice():
    """La escalada no puede ser silenciosa: si el estadio no coincide con lo que sugiere la
    creatinina a secas, el veterinario tiene que saber por qué."""
    pac = _pac("canino")
    iris = estadio_iris(_hallazgos({"creat": 2.0, "sdma": 40.0}, pac), pac)

    assert iris is not None
    assert iris.estadio == 3, "creatinina 2.0 es estadio 2; SDMA 40 > 35 lo sube a 3"
    assert "SDMA" in iris.nota


def test_el_subestadio_de_proteinuria_usa_los_cortes_de_la_especie():
    pac = _pac("canino")
    iris = estadio_iris(_hallazgos({"creat": 3.0, "upc": 1.2}, pac), pac)

    assert iris is not None and iris.subestadio == "proteinúrico"


def test_una_especie_sin_tabla_no_se_estadia():
    """Falla cerrado: sin cortes para la especie no se inventa un estadio."""
    pac = PacienteEntrada(especie=None, raza=None, edad_meses=48, sexo=None)

    assert estadio_iris([], pac) is None


# --- Ratios ----------------------------------------------------------------------------------

def test_el_ratio_na_k_marca_el_corte_clasico():
    assert ratio_na_k({"sodio": 140.0, "potasio": 4.0}) == (35.0, False)
    ratio, sospecha = ratio_na_k({"sodio": 130.0, "potasio": 6.5})
    assert sospecha is True and ratio == 20.0


def test_los_ratios_faltan_en_silencio_si_falta_un_termino():
    """Nada de rellenar: media línea de dato inventado se lee como dato."""
    assert ratio_na_k({"sodio": 140.0}) is None
    assert ratio_albumina_globulina({"prot": 6.0}) is None


def test_el_ag_deriva_la_globulina_de_las_proteinas_totales():
    """La globulina no siempre viene medida aparte; restarla es aritmética, no interpretación."""
    assert ratio_albumina_globulina({"alb": 3.0, "prot": 6.0}) == 1.0
    # Si viene medida, manda la medida.
    assert ratio_albumina_globulina({"alb": 3.0, "prot": 6.0, "glob": 2.0}) == 1.5


def test_no_se_divide_por_cero():
    assert ratio_na_k({"sodio": 140.0, "potasio": 0.0}) is None
    assert ratio_albumina_globulina({"alb": 6.0, "prot": 6.0}) is None


# --- Composición del bloque -------------------------------------------------------------------

def test_un_panel_sin_nada_derivable_no_produce_bloque():
    """Vacío se omite entero. Una sección de relleno se lee como contenido: es la misma regla
    que hizo subir `normal-canino` de 0.30 a 0.85 cuando se quitaron las líneas de relleno."""
    pac = _pac("canino")
    valores = {"hct": 45.0}

    assert hechos_derivados(valores, _hallazgos(valores, pac), pac) == []


def test_el_bloque_reune_lo_que_si_se_puede_calcular():
    pac = _pac("felino")
    valores = {"creat": 3.4, "sodio": 140.0, "potasio": 4.0, "alb": 3.0, "prot": 6.0}

    hechos = hechos_derivados(valores, _hallazgos(valores, pac), pac)

    assert any("IRIS" in h and "estadio 3" in h for h in hechos)
    assert any("Na/K" in h for h in hechos)
    assert any("A:G" in h for h in hechos)


def test_el_estadio_iris_no_viaja_sin_su_salvedad():
    """Un número sin su precondición se lee como diagnóstico.

    Medido el 2026-08-11 en `cardiomiopatia-felino-probnp`: el servidor entregaba «estadio 2» a
    secas —bajo un encabezado que además decía «no lo contradigas»— sobre un gato con
    tromboembolismo aórtico agudo. El modelo lo trató como ERC estadiada cuando esa azotemia es
    probablemente prerrenal por hipoperfusión, y el juez lo puntuó 0.35: «tratándola como
    enfermedad renal crónica estadiada por IRIS».

    Lo irónico es que `ajustes_clinicos.json` ya documentaba la limitación en `_limitacion`; el
    código calculaba el número y la tiraba por el camino. Esta prueba impide que vuelva a
    perderse.
    """
    pac = _pac("felino")
    valores = {"creat": 2.4, "bun": 40}

    hechos = hechos_derivados(valores, _hallazgos(valores, pac), pac)
    linea_iris = next(h for h in hechos if "IRIS" in h)

    assert "estadio 2" in linea_iris
    assert "ORIENTATIVO" in linea_iris
    assert "prerrenal" in linea_iris, "sin la causa a descartar, la salvedad no dice qué hacer"


def test_la_salvedad_sale_del_json_y_no_del_codigo(monkeypatch):
    """Es criterio clínico: un veterinario debe poder reescribirla sin tocar Python."""
    from app.motor import derivados

    ajustes = json.loads(json.dumps(derivados.cargar_ajustes()))
    ajustes["iris"]["salvedad_prompt"] = "SALVEDAD DE PRUEBA."
    monkeypatch.setattr(derivados, "cargar_ajustes", lambda: ajustes)

    pac = _pac("felino")
    valores = {"creat": 2.4, "bun": 40}
    linea_iris = next(h for h in hechos_derivados(valores, _hallazgos(valores, pac), pac) if "IRIS" in h)

    assert "SALVEDAD DE PRUEBA." in linea_iris
