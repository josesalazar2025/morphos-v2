"""Recuperación RAG con citas verificables.

Diseñado para degradar con elegancia: si las dependencias pesadas (lancedb,
sentence-transformers) no están instaladas, o el índice aún no se ha construido
(los libros con licencia se ingieren después), devuelve una lista vacía y el
servicio de IA continúa en modo sin-RAG.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache

from ..config import obtener_config
from .paginacion import pagina_impresa

log = logging.getLogger("morphos.rag")


@dataclass
class Fragmento:
    """Un fragmento recuperado con su procedencia para citar.

    `score` es una RELEVANCIA con orientación consistente «mayor = más relevante», tomada
    de la mejor señal disponible (rerank del cross-encoder > RRF > distancia densa negada).
    No mezclar como si fuera una distancia.
    """

    texto: str
    libro: str
    edicion: str
    capitulo: str
    pagina: str
    score: float

    def cita(self) -> str:
        partes = [self.libro]
        if self.edicion:
            partes.append(self.edicion)
        if self.pagina:
            partes.append(f"p. {self.pagina}")
        return ", ".join(partes)


def _relevancia(fila: dict) -> float:
    """Relevancia consistente (mayor = más relevante) desde la mejor señal disponible.
    Corrige el bug de mezclar `_relevance_score`/`_distance` (métricas incomparables)."""
    if "_rerank_score" in fila:
        return float(fila["_rerank_score"])
    if "_rrf_score" in fila:
        return float(fila["_rrf_score"])
    distancia = fila.get("_distance")
    return -float(distancia) if distancia is not None else 0.0


def _index_disponible() -> bool:
    cfg = obtener_config()
    # LanceDB guarda tablas como directorios .lance dentro de rag_index_dir.
    return cfg.rag_index_dir.exists() and any(cfg.rag_index_dir.glob("*.lance"))


def estado_rag() -> dict:
    """Estado del subsistema RAG para /api/health. Barato (lee el manifiesto, no carga
    modelos ni la tabla) y nunca lanza."""
    cfg = obtener_config()
    try:
        if not cfg.rag_habilitado or not _index_disponible():
            return {"disponible": False, "fragmentos": None, "modelo": cfg.rag_embed_model}
        fragmentos = None
        manifiesto = cfg.rag_index_dir / "manifest.json"
        if manifiesto.exists():
            fragmentos = json.loads(manifiesto.read_text(encoding="utf-8")).get("n_fragmentos")
        return {"disponible": True, "fragmentos": fragmentos, "modelo": cfg.rag_embed_model}
    except Exception as exc:  # noqa: BLE001 — health nunca debe fallar
        log.warning("estado_rag falló: %s", exc)
        return {"disponible": False, "fragmentos": None, "modelo": cfg.rag_embed_model}


@lru_cache
def _cargar_recursos():
    """Carga perezosa del modelo de embeddings y la tabla LanceDB.

    Se aísla en try/except para que la ausencia de dependencias no rompa el arranque.
    """
    cfg = obtener_config()
    try:
        import lancedb  # type: ignore
        from sentence_transformers import SentenceTransformer  # type: ignore
    except ImportError:
        log.info("Dependencias RAG no instaladas; modo sin-RAG.")
        return None

    if not _index_disponible():
        log.info("Índice RAG vacío en %s; modo sin-RAG.", cfg.rag_index_dir)
        return None

    modelo = SentenceTransformer(cfg.rag_embed_model)
    db = lancedb.connect(str(cfg.rag_index_dir))
    tabla = db.open_table("literatura")
    return modelo, tabla


@lru_cache
def _cargar_reranker():
    """Carga perezosa del cross-encoder de reranking; None si no está disponible."""
    cfg = obtener_config()
    try:
        from sentence_transformers import CrossEncoder  # type: ignore

        return CrossEncoder(cfg.rag_reranker_model)
    except Exception as exc:  # noqa: BLE001
        log.info("Reranker no disponible (%s); se usará el orden RRF.", exc)
        return None


def _clave_fila(fila: dict) -> str:
    """Clave estable para deduplicar/fusionar una fila entre búsquedas (densa y léxica)."""
    return f"{fila.get('libro', '')}|{fila.get('pagina', '')}|{fila.get('texto', '')[:64]}"


def fusion_rrf(listas: list[list[dict]], n: int, k_rrf: int = 60) -> list[dict]:
    """Reciprocal Rank Fusion: combina varias listas rankeadas en ranks (no en scores crudos,
    que son incomparables entre búsqueda densa y léxica). score = Σ 1/(k_rrf + rango)."""
    puntajes: dict[str, float] = {}
    filas_por_clave: dict[str, dict] = {}
    for lista in listas:
        for rango, fila in enumerate(lista):
            clave = _clave_fila(fila)
            puntajes[clave] = puntajes.get(clave, 0.0) + 1.0 / (k_rrf + rango)
            filas_por_clave.setdefault(clave, fila)
    ordenadas = sorted(puntajes, key=lambda c: puntajes[c], reverse=True)
    salida = []
    for c in ordenadas[:n]:
        fila = filas_por_clave[c]
        fila["_rrf_score"] = puntajes[c]  # se propaga a Fragmento.score si no hay rerank
        salida.append(fila)
    return salida


def _buscar_vectorial(tabla, modelo, consulta: str, n: int) -> list[dict]:
    vector = modelo.encode(consulta, normalize_embeddings=True).tolist()
    return tabla.search(vector).limit(n).to_list()


def _buscar_lexico(tabla, consulta: str, n: int) -> list[dict]:
    """Búsqueda léxica BM25 (FTS). Devuelve [] si no hay índice FTS en la tabla."""
    try:
        return tabla.search(consulta, query_type="fts").limit(n).to_list()
    except Exception as exc:  # noqa: BLE001
        log.info("FTS no disponible (%s); híbrido degrada a vectorial.", exc)
        return []


def _recuperar_candidatos(cfg, tabla, modelo, consulta: str, n: int) -> list[dict]:
    """Pozo de candidatos: densa + léxica fusionadas con RRF, o sólo densa si no hay híbrido."""
    densa = _buscar_vectorial(tabla, modelo, consulta, n)
    if not cfg.rag_hibrido:
        return densa
    lexica = _buscar_lexico(tabla, consulta, n)
    if not lexica:
        return densa
    return fusion_rrf([densa, lexica], n)


def _reordenar(consulta: str, filas: list[dict], k: int) -> list[dict]:
    """Reordena los candidatos con el cross-encoder y devuelve los k mejores; si el reranker
    no está disponible, conserva el orden de entrada (RRF)."""
    reranker = _cargar_reranker()
    if reranker is None or not filas:
        return filas[:k]
    try:
        pares = [(consulta, f.get("texto", "")) for f in filas]
        puntajes = reranker.predict(pares)
        # strict=True: `puntajes` sale de `pares`, que sale de `filas`, así que las longitudes
        # coinciden por construcción. Si el reranker devolviera menos puntajes, sin strict se
        # perderían fragmentos en silencio; con strict el except de abajo cae al orden RRF.
        for fila, puntaje in zip(filas, puntajes, strict=True):
            fila["_rerank_score"] = float(puntaje)  # se propaga a Fragmento.score
        ordenadas = [
            f
            for _, f in sorted(
                zip(puntajes, filas, strict=True), key=lambda p: p[0], reverse=True
            )
        ]
        return ordenadas[:k]
    except Exception as exc:  # noqa: BLE001
        log.warning("Fallo en reranking (%s); se usa el orden RRF.", exc)
        return filas[:k]


def _filtrar_por_score(filas: list[dict], minimo: float | None) -> list[dict]:
    """Descarta los fragmentos por debajo del suelo de relevancia del cross-encoder.

    Sólo se aplica a las filas que llevan `_rerank_score`: el RRF y la distancia densa están en
    escalas distintas y compararlas contra el mismo umbral sería mezclar métricas —el bug que
    `_relevancia` ya corrige. Si el suelo deja la lista vacía, se devuelve vacía a propósito:
    literatura irrelevante gasta presupuesto de prompt e invita a citas que parecen respaldo.
    """
    if minimo is None:
        return filas
    fuertes = [f for f in filas if "_rerank_score" not in f or f["_rerank_score"] >= minimo]
    if len(fuertes) < len(filas):
        log.info(
            "Suelo de relevancia (%.2f): %d de %d fragmentos descartados.",
            minimo, len(filas) - len(fuertes), len(filas),
        )
    return fuertes


def _aplicar_diversidad(filas: list[dict], k: int, max_por_libro: int) -> list[dict]:
    """Los k mejores prefiriendo no repetir libro. Es una PREFERENCIA, no un límite duro: si
    no hay material de otras fuentes se rellena con los descartados antes que devolver menos.
    """
    if max_por_libro <= 0:
        return filas[:k]
    elegidas: list[dict] = []
    sobrantes: list[dict] = []
    cuenta: dict[str, int] = {}
    for fila in filas:
        libro = fila.get("libro", "")
        if cuenta.get(libro, 0) < max_por_libro:
            elegidas.append(fila)
            cuenta[libro] = cuenta.get(libro, 0) + 1
        else:
            sobrantes.append(fila)
    return (elegidas + sobrantes)[:k]


def _a_fragmentos(filas: list[dict]) -> list[Fragmento]:
    return [
        Fragmento(
            texto=f.get("texto", ""),
            libro=f.get("libro", ""),
            edicion=f.get("edicion", ""),
            capitulo=f.get("capitulo", ""),
            pagina=pagina_impresa(f.get("libro", ""), str(f.get("pagina", ""))),
            score=_relevancia(f),
        )
        for f in filas
    ]


def _recuperar_filas(
    cfg, tabla, modelo, consulta: str, especie: str | None, pozo: int, k: int
) -> list[dict]:
    """Filas rankeadas para UNA consulta: híbrido → filtro de especie → rerank → suelo.

    Nunca lanza: ante cualquier fallo devuelve [], para que una consulta rota no tumbe al
    resto de la multi-consulta ni a la interpretación.
    """
    if cfg.rag_query_lang == "en":
        from .traduccion_consulta import traducir_consulta

        consulta = traducir_consulta(consulta, "en")

    try:
        candidatos = _recuperar_candidatos(cfg, tabla, modelo, consulta, pozo)
    except Exception as exc:  # noqa: BLE001 — la recuperación nunca debe tumbar la interpretación
        log.warning("Fallo en recuperación RAG para «%s»: %s", consulta[:60], exc)
        return []

    # Filtrado por especie ANTES de reordenar (metadato 'especie' opcional).
    if especie:
        candidatos = [
            f for f in candidatos
            if not (f.get("especie") or "") or (f.get("especie") or "").lower() == especie.lower()
        ]

    # El rerank se hace contra ESTA consulta, no contra la concatenación de todas: es lo que
    # hace que la descomposición sirva de algo.
    mejores = _reordenar(consulta, candidatos, k) if cfg.rag_rerank else candidatos[:k]
    return _filtrar_por_score(mejores, cfg.rag_score_minimo)


def recuperar(
    consulta: str,
    especie: str | None = None,
    top_k: int | None = None,
) -> list[Fragmento]:
    """Devuelve fragmentos relevantes: recuperación híbrida (densa+léxica, RRF) + reranking
    cross-encoder, filtrada por especie.

    Nunca lanza: ante cualquier fallo o índice ausente, devuelve [].
    """
    cfg = obtener_config()
    if not cfg.rag_habilitado or not consulta.strip():
        return []

    recursos = _cargar_recursos()
    if recursos is None:
        return []

    modelo, tabla = recursos
    k = top_k or cfg.rag_top_k
    filas = _recuperar_filas(cfg, tabla, modelo, consulta, especie, cfg.rag_candidatos, k)
    return _a_fragmentos(_aplicar_diversidad(filas, k, cfg.rag_max_por_libro))


def recuperar_multi(
    consultas: list[str],
    especie: str | None = None,
    top_k: int | None = None,
) -> list[Fragmento]:
    """Recuperación multi-consulta: una búsqueda independiente por consulta, fusionadas por
    RANGO con RRF.

    Por qué por rango y no por puntuación: cada consulta reordena con el cross-encoder contra
    SU propio texto, y esos logits no son comparables entre consultas distintas. El pozo de
    candidatos total se reparte entre las consultas, así que el número de pares que ve el
    reranker —y por tanto la latencia— es el mismo que con una sola consulta.

    No mira `rag_multiconsulta`: quien decide si el caso se descompone es el llamador (el
    servicio para producción, `run_retrieval_eval.py --multiconsulta` para el A/B). Aquí, si
    llega una sola consulta, se delega en `recuperar`.

    Ojo con `Fragmento.score` en esta ruta: el ORDEN lo da el RRF de la fusión, pero el score
    que se propaga es el rerank de la consulta que trajo el fragmento (la mejor señal absoluta
    disponible). No asumir que la lista está ordenada por `score` descendente.
    """
    cfg = obtener_config()
    consultas = [c for c in consultas if c.strip()]
    if not cfg.rag_habilitado or not consultas:
        return []
    if len(consultas) == 1:
        return recuperar(consultas[0], especie=especie, top_k=top_k)

    recursos = _cargar_recursos()
    if recursos is None:
        return []

    modelo, tabla = recursos
    k = top_k or cfg.rag_top_k
    consultas = consultas[: cfg.rag_max_consultas]
    pozo = max(8, cfg.rag_candidatos // len(consultas))

    listas = [
        filas
        for consulta in consultas
        if (filas := _recuperar_filas(cfg, tabla, modelo, consulta, especie, pozo, k))
    ]
    if not listas:
        return []

    fusionadas = fusion_rrf(listas, n=k * 2) if len(listas) > 1 else listas[0]
    return _a_fragmentos(_aplicar_diversidad(fusionadas, k, cfg.rag_max_por_libro))


def _recuperar_con_huecos(
    base: str, enfermedades: list[str], especie: str | None, top_k: int | None
) -> list[Fragmento]:
    """La consulta de patrones con su pozo ENTERO, y un hueco por enfermedad candidata.

    Existe porque la fusión RRF de `recuperar_multi` reparte el pozo de candidatos entre las
    consultas: con la de patrones y tres de enfermedad, el reranker de la de patrones veía 7
    candidatos en vez de 30. Medido el 2026-09-29 en el A/B de recuperación: donde el patrón ya
    ES el diagnóstico la fusión empeoraba (`pancreatitis-canino` 6/6 → 3/6,
    `hipertiroidismo-felino` 5/6 → 3/6), mientras mejoraba donde el patrón no lo nombra
    (`trombocitopenia-canino` 1/6 → 4/6). Aquí la consulta de patrones conserva su calidad y
    cede sólo `len(enfermedades)` huecos, cada uno al mejor fragmento de su enfermedad que no
    esté ya entre los elegidos.
    """
    cfg = obtener_config()
    if not cfg.rag_habilitado or not base.strip():
        return []
    recursos = _cargar_recursos()
    if recursos is None:
        return []
    modelo, tabla = recursos
    k = top_k or cfg.rag_top_k

    filas_base = _recuperar_filas(cfg, tabla, modelo, base, especie, cfg.rag_candidatos, k)
    huecos = min(len(enfermedades), max(0, k - 1))
    elegidas = _aplicar_diversidad(filas_base, k - huecos, cfg.rag_max_por_libro)
    vistas = {_clave_fila(f) for f in elegidas}
    pozo = max(8, cfg.rag_candidatos // max(1, huecos))
    for consulta in enfermedades[:huecos]:
        for fila in _recuperar_filas(cfg, tabla, modelo, consulta, especie, pozo, 3):
            if _clave_fila(fila) not in vistas:
                elegidas.append(fila)
                vistas.add(_clave_fila(fila))
                break
    # Si una enfermedad no aporta nada nuevo, su hueco vuelve a la consulta de patrones.
    for fila in filas_base:
        if len(elegidas) >= k:
            break
        if _clave_fila(fila) not in vistas:
            elegidas.append(fila)
            vistas.add(_clave_fila(fila))
    return _a_fragmentos(elegidas[:k])


def recuperar_para_caso(
    patrones: list[tuple[str, str]],
    hallazgos: list[str],
    especie: str | None,
    top_k: int | None = None,
) -> list[Fragmento]:
    """La recuperación de producción para un caso: el ÚNICO sitio que decide qué consultas se
    lanzan. Lo llaman el servicio y los dos arneses de evals (`run_retrieval_eval.py` y la
    literatura que ve el juez), para que midan exactamente lo que se despliega.

    `patrones` son pares (nombre, gravedad) del motor; `hallazgos`, nombres de analito.

    Con `rag_consultas_diagnosticas`, la consulta de patrones va acompañada de consultas cortas
    por enfermedad candidata (`consultas_diagnosticas.py`) y se fusionan con RRF. Si no hay
    ninguna enfermedad candidata —panel normal, patrones sin causas nombradas— queda la consulta
    única de siempre.
    """
    cfg = obtener_config()
    nombres_patrones = [nombre for nombre, _ in patrones]
    if cfg.rag_consultas_diagnosticas:
        from .consultas_diagnosticas import consultas_diagnosticas

        base = construir_consulta(nombres_patrones, hallazgos)
        if cfg.rag_modo_diagnostico == "rrf":
            enfermedades = consultas_diagnosticas(patrones, especie, cfg.rag_max_consultas - 1)
            return recuperar_multi([base, *enfermedades], especie=especie, top_k=top_k)
        enfermedades = consultas_diagnosticas(patrones, especie, cfg.rag_huecos_diagnosticos)
        return _recuperar_con_huecos(base, enfermedades, especie, top_k)
    if cfg.rag_multiconsulta:
        return recuperar_multi(
            construir_consultas(nombres_patrones, hallazgos), especie=especie, top_k=top_k
        )
    return recuperar(construir_consulta(nombres_patrones, hallazgos), especie=especie, top_k=top_k)


def construir_consulta(patrones: list[str], hallazgos: list[str]) -> str:
    """Arma la consulta de recuperación a partir de los patrones y hallazgos del paciente."""
    terminos = [*patrones, *hallazgos]
    return " ; ".join(t for t in terminos if t)[:512]


def construir_consultas(patrones: list[str], hallazgos: list[str]) -> list[str]:
    """Descompone el caso en consultas de recuperación independientes.

    Una por patrón —que es la unidad clínica que el motor determinista ya identificó, y la que
    tiene literatura propia— más una agregada con los hallazgos, que sirve de red por si el
    patrón no está en el corpus con ese nombre. Sin patrones, degrada exactamente a
    `construir_consulta`.
    """
    consultas: list[str] = []
    vistas: set[str] = set()
    for termino in [*patrones, " ; ".join(h for h in hallazgos if h)]:
        texto = termino.strip()[:512]
        clave = texto.lower()
        if texto and clave not in vistas:
            vistas.add(clave)
            consultas.append(texto)
    return consultas
