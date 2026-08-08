"""Literatura del RAG copiada literalmente en la salida clínica.

Caso real (2026-08-07, `anemia-ferropenica-canino`): el 27 % de la respuesta era texto del libro
en inglés, con etiquetas `<sup>`, hablando de Akitas y potros, injertado a partir del 22 % del
documento. Rara —1 caso de 30— pero severa cuando ocurre.

Lo que estas pruebas fijan, además de la detección: que la guarda NO toca prosa clínica en
español, ni siquiera cuando lleva términos ingleses de uso corriente en veterinaria («saddle
thrombus», «buffy coat», «shift»). Ese es el falso positivo que arruinaría la guarda, porque
recortaría texto legítimo del informe.
"""

from __future__ import annotations

import pytest

from app.ai.volcado_rag import descartar_volcado, volcado_de_literatura

# Fragmento textual de la corrida, tal cual salió.
_VOLCADO_REAL = (
    "221–222) Akitas with low-K<sup>+</sup> RBCs have lower MCV than Akitas with high-K<sup>+</sup> "
    "RBCs.<sup>155</sup> - (7) Foals and kittens may have lower MCV values than do adult animals "
    "of the respective species."
)
_VOLCADO_SIN_MARCADO = (
    "The generated histogram or computer graphic is valuable in these patients, in that the "
    "subpopulation of macrocytic cells can be observed even though the MCV is normal."
)


def test_detecta_el_volcado_real_con_marcado():
    assert volcado_de_literatura(_VOLCADO_REAL) != []


def test_detecta_el_volcado_aunque_no_traiga_marcado():
    """El marcado ayuda pero no puede ser el único criterio: el modelo también parafrasea el
    libro en inglés, sin las etiquetas."""
    assert volcado_de_literatura(_VOLCADO_SIN_MARCADO) != []


@pytest.mark.parametrize(
    "prosa",
    [
        # Prosa clínica normal en español.
        "La anemia microcítica hipocrómica con CHCM bajo es compatible con ferropenia crónica.",
        # Términos ingleses de uso corriente en veterinaria: NO son un volcado.
        "El cuadro sugiere un saddle thrombus, con ausencia de pulso femoral bilateral.",
        "Se aprecia un shift a la izquierda en el buffy coat, compatible con inflamación aguda.",
        # Una cita corta entrecomillada no es un párrafo copiado.
        'La fuente lo describe como "iron deficiency anemia" en su capítulo de eritrocitos.',
        # Un marcador de cita nuestro no es marcado del corpus.
        "La microcitosis apoya la ferropenia [2], que concuerda con la hipocromía observada.",
    ],
)
def test_no_marca_prosa_clinica_legitima(prosa):
    assert volcado_de_literatura(prosa) == []


def test_el_recorte_conserva_la_prosa_y_quita_el_injerto():
    """Suelo de último recurso: se borra sólo lo volcado, y el informe sigue siendo legible."""
    texto = (
        "La anemia es severa y microcítica. "
        + _VOLCADO_SIN_MARCADO
        + " Se recomienda perfil férrico y examen coprológico."
    )

    limpio = descartar_volcado(texto)

    assert "anemia es severa" in limpio
    assert "perfil férrico" in limpio
    assert "macrocytic" not in limpio


def test_un_texto_sin_volcado_sale_intacto_del_recorte():
    prosa = "La anemia es severa y microcítica. Se recomienda un perfil férrico."

    assert descartar_volcado(prosa).strip() == prosa.strip()


def test_texto_vacio_no_revienta():
    assert volcado_de_literatura("") == []
    assert descartar_volcado("") == ""
