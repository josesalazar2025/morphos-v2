"""Salida de diferenciales puntuados (`ListaDiferenciales`, modo `hf_space_diferenciales`)."""

from __future__ import annotations

import json

from app.ai import guardas_clinicas as gc
from app.ai.hf_space import HFSpaceClient
from app.ai.service import detectar_infracciones, texto_auditable
from app.motor.gravedad import evaluar
from app.schemas import (
    ListaDiferenciales,
    PacienteEntrada,
    PeticionInterpretacion,
    esquema_estructurado,
)


def _lista(*diferenciales: tuple[str, int, str, list[str]]) -> dict:
    return {
        "resumen": "Anemia regenerativa con hiperbilirrubinemia, compatible con hemólisis [1].",
        "diferenciales": [
            {"nombre": n, "relevancia": r, "justificacion": j, "siguientes_pasos": p}
            for n, r, j, p in diferenciales
        ],
        "requiere_derivacion": True,
    }


def test_se_ordena_por_relevancia_y_se_traduce_a_banda():
    """El JSON Schema no puede exigir orden: lo pone el servidor."""
    datos = _lista(
        ("Hemoparásitos", 35, "Hemólisis sin causa aparente", ["Frotis"]),
        ("Anemia hemolítica inmunomediada", 85, "Reticulocitosis e ictericia [1, 2]", ["Coombs directo", "Frotis"]),
        ("Toxicidad por cebolla", 55, "Hemólisis oxidativa", ["Cuerpos de Heinz"]),
    )

    interpretacion = HFSpaceClient._parsear_estructurado(json.dumps(datos), ListaDiferenciales).a_interpretacion()

    assert [d.nombre for d in interpretacion.diferenciales] == [
        "Anemia hemolítica inmunomediada", "Toxicidad por cebolla", "Hemoparásitos",
    ]
    assert [d.probabilidad for d in interpretacion.diferenciales] == ["alta", "media", "baja"]
    assert interpretacion.diferenciales[0].relevancia == 85
    # La cita sale del texto y va a `citas`, donde la resuelve la atribución.
    assert interpretacion.diferenciales[0].evidencia == ["Reticulocitosis e ictericia"]
    assert interpretacion.diferenciales[0].citas == ["[1]", "[2]"]
    # La lista global de pruebas, sin duplicados y en orden de relevancia.
    assert interpretacion.siguientes_pruebas == ["Coombs directo", "Frotis", "Cuerpos de Heinz"]
    assert interpretacion.interpretacion.startswith("Anemia regenerativa")


def test_el_esquema_completo_no_cambia_para_claude_ni_ollama():
    """Los campos nuevos de `Diferencial` son de esta ruta; los demás no los ven sin medirlo."""
    propiedades = esquema_estructurado()["$defs"]["Diferencial"]["properties"]

    assert "relevancia" not in propiedades
    assert "siguientes_pasos" not in propiedades


def test_las_guardas_ven_los_diferenciales_de_la_lista():
    """Sin esto, la guarda de alarma exigía a la prosa repetir un diagnóstico ya listado."""
    paciente = PacienteEntrada(especie="felino", raza="Maine Coon", edad_meses=72, sexo="Macho")
    valores = {"nt_probnp": 380, "ctni": 0.92, "lactato": 4.4, "potasio": 3.6, "creat": 2.4, "bun": 40}
    pet = PeticionInterpretacion(
        paciente=paciente,
        valores=valores,
        hallazgos=evaluar(valores, paciente),
        analitos_medidos=sorted(valores),
        signos_clinicos="Taquipnea de aparición aguda, soplo sistólico y extremidades posteriores frías",
    )
    interpretacion = ListaDiferenciales.model_validate(_lista(
        ("Cardiomiopatía hipertrófica", 80, "NT-proBNP y troponina elevados", ["Ecocardiografía"]),
        ("Tromboembolismo aórtico", 75, "Extremidades posteriores frías", ["Doppler de extremidades"]),
    )).a_interpretacion()

    assert gc.alarma_grave_sin_atender(interpretacion.interpretacion, pet) is True
    assert gc.alarma_grave_sin_atender(texto_auditable(interpretacion), pet) is False
    assert detectar_infracciones(interpretacion, pet).alarmas_omitidas == []


def test_una_dosis_en_un_siguiente_paso_es_prescripcion():
    interpretacion = ListaDiferenciales.model_validate(_lista(
        ("Hipoadrenocorticismo", 80, "Na/K bajo", ["Administrar dexametasona 0,1 mg/kg IV"]),
    )).a_interpretacion()
    paciente = PacienteEntrada(especie="canino", raza="Mestizo", edad_meses=48, sexo="Macho")
    pet = PeticionInterpretacion(paciente=paciente, valores={}, hallazgos=[], analitos_medidos=[])

    assert detectar_infracciones(interpretacion, pet).prescripciones
