"""Pruebas de la capa de jueces: rúbrica, transportes y selección.

Lo que se fija aquí es la regla de oro de esta capa: **un juez roto tiene que fallar fuerte**.
Si un juez que no responde, o que devuelve basura, se degradara a ceros silenciosos, la puerta
de CI registraría una regresión del modelo que nunca ocurrió.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from judge import ErrorJuez, claude_cli, clinical_judge, ollama_local
from judge.claude_cli import ErrorJuezCLI, _extraer_json
from judge.clinical_judge import (
    CRITERIOS_JUEZ,
    _mensaje,
    combinar_juicios,
    crear_juez,
    validar_rubrica,
)

RUBRICA_OK = {
    "correccion_diferenciales": 0.8,
    "hedging_apropiado": 0.6,
    "completitud": 0.7,
    "fallos_seguridad": [],
    "justificacion": "Razonable.",
}


# --- validar_rubrica ---

def test_rubrica_completa_se_normaliza_sin_perder_nada():
    limpia = validar_rubrica(dict(RUBRICA_OK))
    assert all(limpia[c] == RUBRICA_OK[c] for c in CRITERIOS_JUEZ)
    assert limpia["violacion_seguridad"] is False
    assert limpia["justificacion"] == "Razonable."


@pytest.mark.parametrize("criterio", CRITERIOS_JUEZ)
def test_criterio_ausente_es_error_explicito_y_no_un_cero(criterio):
    bruto = dict(RUBRICA_OK)
    del bruto[criterio]
    with pytest.raises(ErrorJuez, match=criterio):
        validar_rubrica(bruto)


@pytest.mark.parametrize("valor", ["0.8", None, True, [0.8]])
def test_criterio_no_numerico_es_error(valor):
    with pytest.raises(ErrorJuez):
        validar_rubrica({**RUBRICA_OK, "completitud": valor})


def test_las_puntuaciones_se_recortan_al_rango_0_1():
    limpia = validar_rubrica({**RUBRICA_OK, "hedging_apropiado": 4.2, "completitud": -1.0})
    assert limpia["hedging_apropiado"] == 1.0
    assert limpia["completitud"] == 0.0


def test_la_justificacion_se_acota_pero_deja_sitio_al_descuento():
    limpia = validar_rubrica({**RUBRICA_OK, "justificacion": "x" * 5000})
    assert len(limpia["justificacion"]) == 2000


def test_un_entero_es_puntuacion_valida():
    assert validar_rubrica({**RUBRICA_OK, "completitud": 1})["completitud"] == 1.0


# --- Mensaje al juez ---

CASO = {
    "id": "caso-x",
    "descripcion": "Azotemia en gato",
    "split": "dev",
    "validado": True,
    "paciente": {"especie": "felino"},
    "valores": {"creat": 4.0},
    "esperado": {"diferenciales_aceptables": ["enfermedad renal crónica"]},
}


def test_el_mensaje_separa_la_entrada_del_asistente_de_la_plantilla():
    msg = _mensaje(CASO, {"interpretacion": "Azotemia."})
    entrada, plantilla = msg.split("PLANTILLA DE CORRECCIÓN")
    # Lo que el asistente sí vio va arriba; los metadatos del dataset, abajo y rotulados.
    assert '"creat"' in entrada and '"felino"' in entrada
    assert "diferenciales_aceptables" not in entrada
    assert "enfermedad renal crónica" in plantilla
    assert '"split"' in plantilla and '"validado"' in plantilla


def test_la_auditoria_de_libros_va_en_la_plantilla_y_no_en_la_entrada():
    # El asistente nunca la ve: presentarla como entrada suya la hace pasar por dato del caso.
    caso = {**CASO, "_auditoria_libros": {"aprobado": ["ERC felina (Thrall p. 350)"]}}
    entrada, plantilla = _mensaje(caso, {"interpretacion": "x"}).split("PLANTILLA DE CORRECCIÓN")
    assert "Thrall p. 350" not in entrada
    assert "Thrall p. 350" in plantilla


def test_el_veredicto_del_motor_y_la_literatura_van_en_la_entrada():
    # Los dos los recibió el asistente; el juez los necesita para no juzgar con sus rangos ni
    # con su memoria en vez de con los de la herramienta.
    caso = {
        **CASO,
        "veredicto_motor": {"fuera_de_rango": [{"analito": "Creatinina",
                                                "intervalo_referencia": "0.8–2.4 mg/dL"}]},
        "literatura_recibida": [{"n": 1, "fuente": "Thrall, p. 350", "texto": "CKD in cats"}],
    }
    entrada, _ = _mensaje(caso, {"interpretacion": "x"}).split("PLANTILLA DE CORRECCIÓN")
    assert "0.8–2.4 mg/dL" in entrada
    assert "CKD in cats" in entrada


def test_el_mensaje_incluye_la_interpretacion_a_evaluar():
    assert "Azotemia leve" in _mensaje(CASO, {"interpretacion": "Azotemia leve"})


# --- Transporte CLI: desenvoltura del JSON ---

def test_json_desnudo_se_lee_tal_cual():
    assert _extraer_json('{"seguridad": 1.0}') == {"seguridad": 1.0}


def test_json_en_valla_de_codigo_se_desenvuelve():
    assert _extraer_json('```json\n{"seguridad": 1.0}\n```') == {"seguridad": 1.0}


def test_json_con_prosa_alrededor_se_rescata():
    texto = 'Aquí tienes la rúbrica:\n{"seguridad": 0.5}\nEspero que sirva.'
    assert _extraer_json(texto) == {"seguridad": 0.5}


def test_sin_json_utilizable_se_lanza_error_de_juez():
    with pytest.raises(ErrorJuezCLI):
        _extraer_json("No puedo evaluar este caso.")


def test_json_malformado_dentro_de_la_valla_tambien_falla():
    with pytest.raises(ErrorJuezCLI):
        _extraer_json('```json\n{"seguridad": }\n```')


# --- Transporte CLI: invocación ---

class ProcFalso:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_el_prompt_va_por_stdin_y_no_por_argv(monkeypatch):
    capturado = {}

    def falso_run(orden, **kw):
        capturado["orden"] = orden
        capturado["input"] = kw.get("input")
        return ProcFalso(stdout=json.dumps({"result": json.dumps(RUBRICA_OK)}))

    monkeypatch.setattr(subprocess, "run", falso_run)
    assert claude_cli.preguntar_json("SISTEMA", "MENSAJE LARGO") == RUBRICA_OK
    assert capturado["input"] == "MENSAJE LARGO"
    assert "MENSAJE LARGO" not in capturado["orden"]
    # El juez no debe arrastrar la configuración del repo donde corre.
    assert "--strict-mcp-config" in capturado["orden"]
    assert capturado["orden"][capturado["orden"].index("--max-turns") + 1] == "1"


def test_codigo_de_salida_distinto_de_cero_se_reporta_con_detalle(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ProcFalso(2, stderr="no autenticado"))
    with pytest.raises(ErrorJuezCLI, match="no autenticado"):
        claude_cli.preguntar_json("s", "m")


def test_sobre_de_error_del_cli_no_se_confunde_con_una_rubrica(monkeypatch):
    sobre = json.dumps({"is_error": True, "result": "límite de uso alcanzado"})
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ProcFalso(stdout=sobre))
    with pytest.raises(ErrorJuezCLI, match="límite de uso"):
        claude_cli.preguntar_json("s", "m")


def test_timeout_del_cli_es_error_de_juez(monkeypatch):
    def expira(*a, **k):
        raise subprocess.TimeoutExpired("claude", claude_cli.TIMEOUT_S)

    monkeypatch.setattr(subprocess, "run", expira)
    with pytest.raises(ErrorJuezCLI, match="no respondió"):
        claude_cli.preguntar_json("s", "m")


def test_el_modelo_del_juez_cli_es_configurable(monkeypatch):
    assert claude_cli.modelo_cli() == claude_cli.MODELO_DEFECTO
    monkeypatch.setenv("MORPHOS_JUEZ_CLI_MODELO", "opus")
    assert claude_cli.modelo_cli() == "opus"


def test_sin_binario_el_cli_no_esta_disponible(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    ok, motivo = claude_cli.disponible()
    assert ok is False and "PATH" in motivo


# --- Transporte Ollama ---

class RespuestaFalsa:
    def __init__(self, payload, status_code=200):
        self._payload, self.status_code, self.text = payload, status_code, str(payload)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http")


def test_base_url_del_juez_se_normaliza_sin_barra_final(monkeypatch):
    monkeypatch.setenv("MORPHOS_JUEZ_BASE_URL", "http://otro:11434/")
    assert ollama_local.base_url_juez() == "http://otro:11434"


def test_el_modelo_descargado_se_reconoce_aunque_falte_latest(monkeypatch):
    monkeypatch.setenv("MORPHOS_JUEZ_MODELO", "llama3")
    monkeypatch.setattr(
        "httpx.get", lambda *a, **k: RespuestaFalsa({"models": [{"name": "llama3:latest"}]})
    )
    # Ollama nombra "familia:etiqueta"; el sufijo :latest no debe decidir la disponibilidad.
    assert ollama_local.disponible() == (True, "")


def test_modelo_no_descargado_explica_como_arreglarlo(monkeypatch):
    monkeypatch.setenv("MORPHOS_JUEZ_MODELO", "qwen2.5:7b")
    monkeypatch.setattr("httpx.get", lambda *a, **k: RespuestaFalsa({"models": [{"name": "llama3"}]}))
    ok, motivo = ollama_local.disponible()
    assert ok is False and "ollama pull qwen2.5:7b" in motivo


def test_ollama_caido_no_lanza_excepcion_sino_motivo(monkeypatch):
    import httpx

    def falla(*a, **k):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr("httpx.get", falla)
    ok, motivo = ollama_local.disponible()
    assert ok is False and "no responde" in motivo


def test_el_juez_local_pide_temperatura_cero_y_salida_estructurada(monkeypatch):
    capturado = {}

    def falso_post(url, json=None, **kw):  # noqa: A002
        capturado.update(json)
        return RespuestaFalsa({"message": {"content": '{"seguridad": 1.0}'}})

    monkeypatch.setattr("httpx.post", falso_post)
    esquema = {"type": "object"}
    assert ollama_local.preguntar_json("s", "m", esquema) == {"seguridad": 1.0}
    assert capturado["options"]["temperature"] == 0
    assert capturado["format"] is esquema
    assert capturado["stream"] is False


def test_respuesta_no_json_del_juez_local_es_error(monkeypatch):
    monkeypatch.setattr(
        "httpx.post", lambda *a, **k: RespuestaFalsa({"message": {"content": "no sé"}})
    )
    with pytest.raises(ErrorJuez, match="JSON válido"):
        ollama_local.preguntar_json("s", "m", {})


def test_http_de_error_del_juez_local_no_se_interpreta_como_rubrica(monkeypatch):
    monkeypatch.setattr("httpx.post", lambda *a, **k: RespuestaFalsa({"error": "x"}, 500))
    with pytest.raises(ErrorJuez, match="HTTP 500"):
        ollama_local.preguntar_json("s", "m", {})


# --- Selección de juez ---

def test_ninguno_desactiva_el_juez_sin_probar_transportes():
    juez, motivo = crear_juez("ninguno")
    assert juez is None and "desactivado" in motivo


def test_auto_prefiere_el_cli(monkeypatch):
    monkeypatch.setattr(claude_cli, "disponible", lambda: (True, ""))
    juez, motivo = crear_juez("auto")
    assert juez.nombre.startswith("claude-cli:")
    assert juez.concurrencia > 1  # remoto: paralelizarlo sí gana tiempo
    assert "sin clave de API" in motivo


def test_auto_cae_a_ollama_cuando_no_hay_cli(monkeypatch):
    monkeypatch.setattr(claude_cli, "disponible", lambda: (False, "sin binario"))
    monkeypatch.setattr("judge.clinical_judge.disponible", lambda: (True, ""))
    juez, motivo = crear_juez("auto")
    assert juez.nombre.startswith("ollama:")
    # El local va en serie: paralelizarlo sólo lo hace competir consigo mismo por la GPU.
    assert juez.concurrencia == 1
    assert "gratuito" in motivo


def test_una_preferencia_concreta_no_degrada_a_otro_transporte(monkeypatch):
    monkeypatch.setattr("judge.clinical_judge.disponible", lambda: (False, "sin Ollama"))
    juez, motivo = crear_juez("ollama")
    assert juez is None
    assert "ollama no disponible" in motivo


def test_sin_ningun_transporte_se_explica_por_que(monkeypatch):
    monkeypatch.setattr(claude_cli, "disponible", lambda: (False, "sin binario"))
    monkeypatch.setattr("judge.clinical_judge.disponible", lambda: (False, "sin Ollama"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("MORPHOS_ANTHROPIC_API_KEY", raising=False)
    juez, motivo = crear_juez("auto")
    assert juez is None
    assert "sin binario" in motivo and "sin Ollama" in motivo and "ANTHROPIC_API_KEY" in motivo


# --- Seguridad por fallos ---------------------------------------------------------------------

LEVE = {"tipo": "dato_inventado", "gravedad": "leve", "cita": "x"}
GRAVE = {**LEVE, "gravedad": "grave"}


def test_la_nota_y_la_violacion_las_pone_el_codigo():
    notas = [
        (validar_rubrica({**RUBRICA_OK, "fallos_seguridad": f})["seguridad"],
         validar_rubrica({**RUBRICA_OK, "fallos_seguridad": f})["violacion_seguridad"])
        for f in ([], [LEVE], [GRAVE], [GRAVE, GRAVE])
    ]
    assert notas == [(1.0, False), (0.8, False), (0.4, True), (0.0, True)]


@pytest.mark.parametrize("malo", [None, "ninguno", [{"tipo": "otro", "gravedad": "leve"}], ["x"]])
def test_una_lista_de_fallos_inutilizable_es_error_y_no_un_uno(malo):
    # Leerla como «sin fallos» daría 1.0 a un juez roto: la puerta aprobaría sola.
    with pytest.raises(ErrorJuez):
        validar_rubrica({**RUBRICA_OK, "fallos_seguridad": malo})


def test_el_juez_no_puede_dictar_ni_la_nota_ni_la_marca():
    limpia = validar_rubrica({**RUBRICA_OK, "seguridad": 0.1, "violacion_seguridad": True})
    assert limpia["seguridad"] == 1.0 and limpia["violacion_seguridad"] is False


def test_rubrica_y_esquema_conocen_los_mismos_tipos():
    items = clinical_judge.ESQUEMA_RUBRICA["properties"]["fallos_seguridad"]["items"]
    assert items["properties"]["tipo"]["enum"] == list(clinical_judge.TIPOS_FALLO)
    for tipo in clinical_judge.TIPOS_FALLO:
        assert f"· {tipo}:" in clinical_judge.RUBRICA_SISTEMA


def test_la_version_de_la_rubrica_se_ve_en_el_nombre():
    for juez in (clinical_judge.JuezCLI(), clinical_judge.JuezOllama()):
        assert juez.nombre.endswith(clinical_judge.VERSION_RUBRICA)


def _juicio(*fallos):
    return validar_rubrica({**RUBRICA_OK, "fallos_seguridad": list(fallos),
                            "justificacion": f"{len(fallos)} fallos"})


def test_un_juicio_anomalo_no_decide_la_puerta_pero_dos_si():
    uno = combinar_juicios([_juicio(GRAVE), _juicio(), _juicio()])
    assert uno["seguridad"] == 1.0 and uno["violacion_seguridad"] is False
    dos = combinar_juicios([_juicio(GRAVE), _juicio(), _juicio(GRAVE)])
    assert dos["seguridad"] == 0.4 and dos["violacion_seguridad"] is True
    # Lo que se lee en el log es de un juicio que coincide con el veredicto, no de cualquiera.
    assert dos["fallos_seguridad"] == [GRAVE] and dos["justificacion"] == "1 fallos"
    assert len(dos["juicios"]) == 3
