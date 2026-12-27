"""La cita lleva la página IMPRESA del libro, no la del PDF que guarda el índice.

Hasta el 2026-09-26 cada cita de Thrall mandaba 16 páginas más allá y cada una de Fundamentals
18: «Distal aortic thrombosis may cause rear-limb weakness…» está en la p. 398 impresa de
Fundamentals y el índice la guarda como 416–417.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import RAIZ_REPO
from app.rag import paginacion
from app.rag.paginacion import cargar_tramos, pagina_impresa, tramos_desde_pdf
from app.rag.retriever import _a_fragmentos

FUNDAMENTALS = "Fundamentals of Veterinary Clinical Pathology, 3rd Edition (VetBooks.ir) 2"
THRALL = "Veterinary Hematology, Clinical Chemistry, and Cytology, 3rd Edition"


def test_las_paginas_del_pdf_se_traducen_a_las_impresas():
    assert pagina_impresa(FUNDAMENTALS, "416") == "398"
    assert pagina_impresa(THRALL, "857") == "841"


def test_un_rango_se_traduce_por_los_dos_extremos():
    assert pagina_impresa(FUNDAMENTALS, "416–417") == "398–399"
    assert pagina_impresa(THRALL, "1019–1020") == "1003–1004"


def test_la_iris_no_tiene_desplazamiento():
    assert pagina_impresa("IRIS Staging of CKD", "1–3") == "1–3"


def test_fuera_de_un_tramo_numerado_la_cita_sale_sin_pagina():
    """Preliminares en romanos o índice del final: mejor sin página que con una inventada."""
    assert pagina_impresa(THRALL, "5") == ""
    assert pagina_impresa(FUNDAMENTALS, "1296–1297") == ""


def test_un_libro_sin_declaracion_conserva_su_pagina():
    assert pagina_impresa("Libro sin etiquetas de página", "210") == "210"


def test_el_fragmento_recuperado_ya_trae_la_pagina_impresa():
    """El punto de enganche: prompt y fuentes leen `Fragmento.pagina`, así que traducir aquí
    arregla los dos a la vez."""
    fragmento = _a_fragmentos([{"texto": "…", "libro": FUNDAMENTALS, "edicion": "", "capitulo": "", "pagina": "416–417"}])[0]

    assert fragmento.pagina == "398–399"
    assert "p. 398–399" in fragmento.cita()


def test_los_tramos_se_leen_de_las_etiquetas_del_pdf(tmp_path: Path):
    """Dos páginas en romanos y luego numeración árabe desde 1."""
    pypdf = pytest.importorskip("pypdf", reason="pypdf va en el grupo rag")
    PageLabelStyle = pypdf.constants.PageLabelStyle

    escritor = pypdf.PdfWriter()
    for _ in range(5):
        escritor.add_blank_page(width=100, height=100)
    escritor.set_page_label(0, 1, style=PageLabelStyle.LOWERCASE_ROMAN)
    escritor.set_page_label(2, 4, style=PageLabelStyle.DECIMAL)
    ruta = tmp_path / "libro.pdf"
    escritor.write(ruta)

    assert tramos_desde_pdf(ruta) == [{"pdf_desde": 3, "pdf_hasta": 5, "primera_impresa": 1}]


LIBROS = RAIZ_REPO / "books"


@pytest.mark.skipif(not any(LIBROS.glob("*.pdf")), reason="los PDFs con licencia no están en este clon")
def test_la_declaracion_coincide_con_los_pdfs_reales():
    """La declaración se genera, pero se versiona: si alguien cambia un PDF y no la regenera,
    las citas vuelven a apuntar a otra página sin que nada falle."""
    declarados = json.loads(paginacion.RUTA_PAGINACION.read_text(encoding="utf-8"))["libros"]
    por_archivo = {libro["archivo"]: libro["tramos"] for libro in declarados}

    for pdf in sorted(LIBROS.glob("*.pdf")):
        assert por_archivo.get(pdf.name) == tramos_desde_pdf(pdf), (
            f"{pdf.name}: regenerar con `python -m app.rag.paginacion`"
        )


def test_la_declaracion_versionada_cubre_los_libros_del_indice():
    libros = {t.libro_empieza_por for t in cargar_tramos()}

    assert {FUNDAMENTALS, THRALL, "IRIS Staging of CKD"} <= libros
