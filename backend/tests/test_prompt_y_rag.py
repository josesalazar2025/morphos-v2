"""Pruebas del constructor de prompt y la degradación sin-RAG del recuperador."""

from __future__ import annotations

import pytest

from app.ai.prompt import SISTEMA, construir_mensaje_usuario
from app.rag.retriever import Fragmento, construir_consulta
from app.schemas import PeticionInterpretacion


def _peticion():
    return PeticionInterpretacion(
        paciente={"especie": "canino", "raza": "Labrador", "edad_meses": 96, "sexo": "Macho"},
        hallazgos=[
            {"clave": "hct", "nombre": "Hematocrito", "valor": 25, "unidad": "%", "direccion": "bajo", "gravedad": "moderado"},
        ],
        patrones=[
            {"nombre": "Anemia microcítica", "descripcion": "Parámetros eritrocitarios disminuidos.", "gravedad": "moderado", "parametros": ["hct"]},
        ],
        signos_clinicos="Letargia y mucosas pálidas",
    )


def test_sistema_exige_espanol_y_derivacion():
    assert "español" in SISTEMA.lower()
    assert "requiere_derivacion" in SISTEMA


def test_mensaje_incluye_paciente_hallazgos_y_patrones():
    msg = construir_mensaje_usuario(_peticion(), [])
    assert "canino" in msg
    assert "Hematocrito" in msg
    assert "Anemia microcítica" in msg
    assert "Letargia" in msg


def test_mensaje_incluye_bloque_rag_con_cita():
    frag = Fragmento(
        texto="La anemia ferropénica cursa con microcitosis e hipocromía.",
        libro="Thrall Veterinary Hematology", edicion="3.ª ed.", capitulo="Anemia", pagina="210", score=0.1,
    )
    msg = construir_mensaje_usuario(_peticion(), [frag])
    assert "Literatura recuperada" in msg
    assert "Thrall" in msg and "p. 210" in msg


def test_panel_normal_no_mete_lineas_de_relleno():
    """Regresión del 2026-07-28: con «Todos los valores dentro de rangos de referencia» y
    «Ninguno detectado…» en el prompt, qwen2.5:14b devolvió un hallazgo llamado literalmente
    «Todos los valores» (alto · leve) sobre una glucosa en rango. Los bloques vacíos se omiten.
    """
    pet = PeticionInterpretacion(
        paciente={"especie": "canino", "raza": "Labrador", "edad_meses": 36, "sexo": "Macho"},
        signos_clinicos="Chequeo rutinario, asintomático",
    )
    msg = construir_mensaje_usuario(pet, [])
    assert "Todos los valores" not in msg
    assert "Ninguno detectado" not in msg
    assert "Hallazgos de laboratorio" not in msg
    assert "ningún valor fuera de rango" in msg
    # Un panel normal no debe pedir diferenciales: eso es pedir que se invente patología.
    assert "NO inventes" in msg


def test_caso_con_hallazgos_sigue_pidiendo_diferenciales():
    msg = construir_mensaje_usuario(_peticion(), [])
    assert "Hallazgos de laboratorio" in msg
    assert "diferenciales ordenados por probabilidad" in msg


def test_la_instruccion_final_exige_nombrar_cada_analito_alterado():
    """2026-10-21: la prosa dejaba caer analitos alterados enteros (cobertura 0.86→0.76). La
    lista va en la instrucción final, por nombre y sin cifra."""
    msg = construir_mensaje_usuario(_peticion(), [])
    instruccion = msg.rsplit("\n\n", 1)[-1]
    assert "NOMBRAR" in instruccion and "Hematocrito" in instruccion
    assert "25" not in instruccion


def test_construir_consulta_combina_terminos():
    q = construir_consulta(["Anemia microcítica"], ["Hematocrito"])
    assert "Anemia microcítica" in q and "Hematocrito" in q


def test_construir_consultas_separa_una_por_patron():
    """La consulta única promediaba patrones sin literatura común en un solo embedding."""
    from app.rag.retriever import construir_consultas

    qs = construir_consultas(
        ["Anemia regenerativa", "Azotemia renal"], ["Hematocrito", "Creatinina"]
    )
    assert qs[:2] == ["Anemia regenerativa", "Azotemia renal"]
    assert "Hematocrito" in qs[-1] and "Creatinina" in qs[-1]


def test_construir_consultas_sin_patrones_degrada_a_una():
    from app.rag.retriever import construir_consultas

    assert construir_consultas([], ["Hematocrito", "Creatinina"]) == ["Hematocrito ; Creatinina"]


def test_construir_consultas_no_repite_terminos():
    from app.rag.retriever import construir_consultas

    assert construir_consultas(["Anemia"], ["anemia"]) == ["Anemia"]


@pytest.fixture
def modo_rag(monkeypatch, request):
    """Fija el modo de recuperación por entorno, invalidando la config cacheada a la ida y a la
    vuelta. `unica` = defecto antiguo; `multi` = una consulta por patrón; `diagnosticas` =
    consulta de patrones + consultas por enfermedad candidata."""
    from app.config import obtener_config

    monkeypatch.setenv("MORPHOS_RAG_MULTICONSULTA", "1" if request.param == "multi" else "0")
    monkeypatch.setenv(
        "MORPHOS_RAG_CONSULTAS_DIAGNOSTICAS", "1" if request.param.startswith("diag") else "0"
    )
    monkeypatch.setenv(
        "MORPHOS_RAG_MODO_DIAGNOSTICO", "rrf" if request.param == "diag_rrf" else "huecos"
    )
    obtener_config.cache_clear()
    yield request.param
    monkeypatch.undo()
    obtener_config.cache_clear()


@pytest.mark.parametrize("modo_rag", ["unica", "multi", "diag_rrf", "diag_huecos"], indirect=True)
def test_recuperar_para_caso_elige_las_consultas_segun_la_bandera(monkeypatch, modo_rag):
    """Con las dos banderas apagadas se recupera con la consulta CONCATENADA. Delegar el caso
    en `recuperar_multi` sin más lo dejaría recuperando sólo por el primer patrón. Con las
    consultas diagnósticas, la concatenada va PRIMERO y detrás las enfermedades que la
    descripción auditada del patrón nombra («Anemia microcítica» → ferropenia, …)."""
    from app.rag import retriever

    vistas: dict[str, object] = {}

    def _anotar(clave):
        def _registrar(consulta, **_k):
            vistas[clave] = consulta
            return []

        return _registrar

    monkeypatch.setattr(retriever, "recuperar", _anotar("unica"))
    monkeypatch.setattr(retriever, "recuperar_multi", _anotar("multi"))
    monkeypatch.setattr(
        retriever, "_recuperar_con_huecos",
        lambda base, enfermedades, *_a: vistas.update(huecos=[base, *enfermedades]) or [],
    )

    retriever.recuperar_para_caso([("Anemia microcítica", "moderado")], ["Hematocrito"], "canino")

    if modo_rag == "unica":
        assert vistas == {"unica": "Anemia microcítica ; Hematocrito"}
    elif modo_rag == "multi":
        assert vistas == {"multi": ["Anemia microcítica", "Hematocrito"]}
    else:
        consultas = vistas["multi" if modo_rag == "diag_rrf" else "huecos"]
        assert consultas[0] == "Anemia microcítica ; Hematocrito"
        assert consultas[1] == "iron deficiency anemia chronic blood loss"
        assert "unica" not in vistas


async def test_el_servicio_recupera_con_los_patrones_y_su_gravedad(monkeypatch):
    """El voto de las consultas diagnósticas pesa por gravedad: si el servicio no la pasara,
    un patrón grave contaría igual que uno leve."""
    from app.ai import service
    from app.ai.base import ErrorModelo

    vistas: dict[str, object] = {}

    def _registrar(patrones, hallazgos, especie):
        vistas.update(patrones=patrones, hallazgos=hallazgos, especie=especie)
        return []

    monkeypatch.setattr(service, "recuperar_para_caso", _registrar)

    class ClienteQueNoResponde:
        nombre = "medgemma"
        prosa = False
        modelo = "medgemma:test"

        async def interpretar(self, *_a, **_k):
            raise ErrorModelo("no importa: sólo se mira la recuperación", reintentable=False)

    monkeypatch.setattr(service, "_crear_cliente", lambda *_: ClienteQueNoResponde())
    with pytest.raises(ErrorModelo):
        await service.interpretar(_peticion())

    assert vistas["patrones"] == [("Anemia microcítica", "moderado")]
    assert vistas["hallazgos"] == ["Hematocrito"]
    assert vistas["especie"] == "canino"


def test_recuperar_degrada_sin_indice(monkeypatch):
    # Contrato de degradación: sin recursos RAG (deps ausentes o índice no construido),
    # recuperar devuelve [] sin lanzar. Se fuerza vía monkeypatch para no depender de si
    # existe un índice real en el entorno de pruebas.
    import app.rag.retriever as R

    monkeypatch.setattr(R, "_cargar_recursos", lambda: None)
    assert R.recuperar("anemia ferropénica", especie="canino") == []


def _frags(n: int, largo: int = 600):
    from app.rag.retriever import Fragmento

    return [
        Fragmento(texto="x" * largo, libro=f"Libro {i}", edicion="1.ª ed.",
                  capitulo="", pagina=str(i), score=1.0 - i / 100)
        for i in range(n)
    ]


def test_presupuesto_recorta_manteniendo_los_mejor_rankeados():
    """El Space reparte 2048 tokens entre el razonamiento que descarta y la respuesta: pasarle
    los 6 fragmentos cortaba la interpretación a mitad de frase."""
    from app.ai.service import recortar_a_presupuesto

    recortados = recortar_a_presupuesto(_frags(6), 1800)
    assert len(recortados) == 3
    assert [f.libro for f in recortados] == ["Libro 0", "Libro 1", "Libro 2"]


def test_presupuesto_nunca_deja_la_respuesta_sin_literatura():
    from app.ai.service import recortar_a_presupuesto

    assert len(recortar_a_presupuesto(_frags(4), 10)) == 1


def test_presupuesto_desactivado_no_recorta():
    from app.ai.service import recortar_a_presupuesto

    assert len(recortar_a_presupuesto(_frags(6), 0)) == 6


# --- Bloque de panel completo (2026-08-04) ---

def test_el_panel_nombra_lo_medido_en_rango_y_cierra_la_lista():
    """`hallazgos` sólo trae lo alterado, así que sin esto el modelo no distingue «no se midió»
    de «se midió y salió normal» y rellena el hueco (leucograma inventado, corrida 2026-08-04)."""
    pet = _peticion().model_copy(update={"analitos_medidos": ["hct", "plt", "gluc"]})
    msg = construir_mensaje_usuario(pet, [])
    assert "DENTRO de rango" in msg
    assert "Plaquetas" in msg and "Glucosa" in msg
    assert "Hematocrito (Hct)" not in msg, "el alterado ya va en su propio bloque"
    assert "panel COMPLETO" in msg


def test_sin_analitos_medidos_el_bloque_desaparece_entero():
    """Cliente antiguo: anunciar un «panel completo» vacío sería peor que no decir nada, y el
    relleno se lee como contenido (mismo motivo que test_panel_normal_no_mete_lineas_de_relleno)."""
    msg = construir_mensaje_usuario(_peticion(), [])
    assert "DENTRO de rango" not in msg
    assert "panel COMPLETO" not in msg


def test_el_panel_sin_ninguno_en_rango_conserva_el_cierre():
    """Todo lo medido salió alterado: no hay lista que enseñar, pero sí que decir que no hay más."""
    pet = _peticion().model_copy(update={"analitos_medidos": ["hct"]})
    msg = construir_mensaje_usuario(pet, [])
    assert "DENTRO de rango" not in msg
    assert "panel COMPLETO" in msg


def _etiologias_de_anemia() -> dict[str, str]:
    import json
    from pathlib import Path

    ruta = Path(__file__).resolve().parents[2] / "data" / "alteraciones.json"
    return json.loads(ruta.read_text(encoding="utf-8"))["anemia"]["etiologias"]


def _peticion_anemia(nombre_patron: str, descripcion: str) -> PeticionInterpretacion:
    return PeticionInterpretacion(
        paciente={"especie": "canino", "raza": "Cocker Spaniel", "edad_meses": 60, "sexo": "Hembra"},
        hallazgos=[
            {"clave": "hct", "nombre": "Hematocrito", "valor": 18, "unidad": "%", "direccion": "bajo", "gravedad": "grave"},
        ],
        patrones=[
            {"nombre": nombre_patron, "descripcion": descripcion, "gravedad": "grave", "parametros": ["hct"]},
        ],
    )


def test_la_etiologia_de_anemia_es_la_que_eligio_el_motor_y_ninguna_otra():
    """Regresión del 2026-09-26: un bloque de «contexto etiológico» volcaba los TRES subtipos de
    anemia de `alteraciones.json` a cualquier patrón «Anemia…». El motor ya elige uno por el VCM
    y lo incrusta en la descripción del patrón, así que el bloque sólo podía repetirlo o
    contradecirlo: le decía «déficit de hierro con microcitosis» a una IMHA macrocítica.
    """
    etiologias = _etiologias_de_anemia()
    descripcion_del_motor = f"Parámetros eritrocitarios disminuidos. {etiologias['macrocitica']}"
    msg = construir_mensaje_usuario(_peticion_anemia("Anemia macrocítica", descripcion_del_motor), [])
    assert msg.count(etiologias["macrocitica"]) == 1
    assert etiologias["ferropenia"] not in msg
    assert etiologias["normocitica"] not in msg


def test_sin_vcm_no_aparece_ningun_subtipo_de_anemia():
    """Sin VCM medido el motor no clasifica la anemia; el prompt no debe inventar el subtipo."""
    msg = construir_mensaje_usuario(
        _peticion_anemia("Anemia", "Parámetros eritrocitarios disminuidos."), []
    )
    for texto in _etiologias_de_anemia().values():
        assert texto not in msg


def test_los_huecos_conservan_la_consulta_de_patrones_y_ceden_uno_por_enfermedad(monkeypatch):
    """La consulta de patrones recupera con su pozo ENTERO y se queda con k − huecos; cada
    enfermedad aporta su mejor fragmento que no esté ya elegido, y si no aporta nada nuevo su
    hueco vuelve a la consulta de patrones."""
    from app.config import obtener_config
    from app.rag import retriever

    def fila(texto):
        return {"texto": texto, "libro": "L", "pagina": texto, "_rerank_score": 1.0}

    listas = {
        "base": [fila(f"b{i}") for i in range(8)],
        "shunt": [fila("s0"), fila("s1")],
        "repetida": [fila("b0")],  # sólo trae lo que ya está: no gana hueco
    }
    pozos: dict[str, int] = {}

    def _filas(_cfg, _tabla, _modelo, consulta, _especie, pozo, _k):
        pozos[consulta] = pozo
        return listas[consulta]

    monkeypatch.setattr(retriever, "_cargar_recursos", lambda: (object(), object()))
    monkeypatch.setattr(retriever, "_recuperar_filas", _filas)
    monkeypatch.setattr(retriever, "_aplicar_diversidad", lambda filas, k, _m: list(filas[:k]))

    frags = retriever._recuperar_con_huecos("base", ["shunt", "repetida"], "canino", 6)

    assert [f.texto for f in frags] == ["b0", "b1", "b2", "b3", "s0", "b4"]
    assert pozos["base"] == obtener_config().rag_candidatos
