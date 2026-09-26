"""Página IMPRESA de un fragmento, para citar.

El índice guarda la página del PDF (la que numera pymupdf al extraer), y esa numeración es la
que usan los rangos de `data/rag_alcance.json`, así que no se toca. Pero una cita es para que
el veterinario abra el libro, y el libro numera distinto: la p. 1 de Thrall es la 17 del PDF y
la de Fundamentals la 19. Hasta el 2026-09-26 cada cita mandaba 16 o 18 páginas más allá.

La correspondencia no se escribe a mano: sale de los `/PageLabels` que el propio PDF declara
(`python -m app.rag.paginacion`) y se guarda en `data/paginacion_libros.json`, porque la imagen
de producción no lleva los PDFs. `test_paginacion.py` la contrasta con los PDFs donde están.

Fuera de un tramo numérico (portadas, preliminares en romanos, índices del final) no se
inventa nada: se devuelve cadena vacía y la cita sale sin página. Una cita sin página se nota;
una con la página equivocada, no.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..config import RAIZ_REPO

RUTA_PAGINACION = RAIZ_REPO / "data" / "paginacion_libros.json"

_NUMERO = re.compile(r"\d+")


@dataclass(frozen=True)
class TramoNumerado:
    libro_empieza_por: str
    pdf_desde: int
    pdf_hasta: int
    primera_impresa: int

    def impresa(self, libro: str, pagina_pdf: int) -> int | None:
        if not libro.startswith(self.libro_empieza_por):
            return None
        if not self.pdf_desde <= pagina_pdf <= self.pdf_hasta:
            return None
        return pagina_pdf - self.pdf_desde + self.primera_impresa


@lru_cache
def cargar_tramos(ruta: Path | None = None) -> tuple[TramoNumerado, ...]:
    destino = ruta or RUTA_PAGINACION
    if not destino.exists():
        return ()
    datos = json.loads(destino.read_text(encoding="utf-8"))
    return tuple(
        TramoNumerado(
            libro_empieza_por=libro["libro_empieza_por"],
            pdf_desde=int(tramo["pdf_desde"]),
            pdf_hasta=int(tramo["pdf_hasta"]),
            primera_impresa=int(tramo["primera_impresa"]),
        )
        for libro in datos.get("libros", [])
        for tramo in libro.get("tramos", [])
    )


def _impresa_de_una(libro: str, pagina_pdf: int, tramos: tuple[TramoNumerado, ...]) -> int | None:
    for tramo in tramos:
        impresa = tramo.impresa(libro, pagina_pdf)
        if impresa is not None:
            return impresa
    return None


def pagina_impresa(libro: str, pagina_pdf: str, ruta: Path | None = None) -> str:
    """«305» o «305–306» del PDF → la misma forma en páginas impresas. Vacío si no se sabe.

    Un libro sin declaración se devuelve tal cual: sin `/PageLabels` la página del PDF ES la
    que el lector ve en su visor, así que no hay nada que corregir.
    """
    tramos = cargar_tramos(ruta)
    if not any(libro.startswith(t.libro_empieza_por) for t in tramos):
        return pagina_pdf
    numeros = _NUMERO.findall(str(pagina_pdf or ""))
    if not numeros:
        return ""
    impresas = [_impresa_de_una(libro, int(n), tramos) for n in numeros]
    if any(i is None for i in impresas):
        return ""
    if len(set(impresas)) == 1:
        return str(impresas[0])
    return f"{impresas[0]}–{impresas[-1]}"


def tramos_desde_pdf(ruta_pdf: Path) -> list[dict]:
    """Tramos con etiqueta numérica consecutiva, leídos de los `/PageLabels` del PDF."""
    from pypdf import PdfReader

    tramos: list[dict] = []
    for pagina_pdf, etiqueta in enumerate(PdfReader(str(ruta_pdf)).page_labels, 1):
        if not etiqueta.isdigit():
            continue
        numero = int(etiqueta)
        ultimo = tramos[-1] if tramos else None
        if ultimo and pagina_pdf == ultimo["pdf_hasta"] + 1 and numero == ultimo["primera_impresa"] + pagina_pdf - ultimo["pdf_desde"]:
            ultimo["pdf_hasta"] = pagina_pdf
        else:
            tramos.append({"pdf_desde": pagina_pdf, "pdf_hasta": pagina_pdf, "primera_impresa": numero})
    return tramos


def generar(fuente: Path, salida: Path) -> dict:
    from .ingest import _metadatos_desde_ruta

    libros = [
        {
            "libro_empieza_por": _metadatos_desde_ruta(pdf).get("libro", pdf.stem),
            "archivo": pdf.name,
            "tramos": tramos_desde_pdf(pdf),
        }
        for pdf in sorted(fuente.glob("*.pdf"))
    ]
    datos = {
        "_comentario": [
            "GENERADO por `python -m app.rag.paginacion` desde los /PageLabels de cada PDF: no",
            "editar a mano. Traduce la página del PDF que guarda el índice a la página impresa",
            "que ve el lector. Lo usa `app/rag/paginacion.py` al construir cada cita.",
        ],
        "libros": libros,
    }
    salida.write_text(json.dumps(datos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return datos


if __name__ == "__main__":
    carpeta = Path(sys.argv[1]) if len(sys.argv) > 1 else RAIZ_REPO / "books"
    for libro in generar(carpeta, RUTA_PAGINACION)["libros"]:
        print(libro["libro_empieza_por"], libro["tramos"])
