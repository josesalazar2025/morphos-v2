#!/usr/bin/env bash
# Relanza SÓLO los casos que faltan de una corrida a medias, empezando por los que más importan.
#
# Existe por la corrida del 2026-08-09: murió tras el caso 14 de 30 y, por el orden del dataset,
# los 17 que se quedaron fuera incluían CUATRO de los cinco objetivos del plan. O sea que se
# pagaron 14 llamadas al Space y no se midió casi nada de lo que se quería medir.
#
# La lección no es «que no se caiga» —eso no está en nuestra mano— sino generar en orden de
# valor: si vuelve a morir a mitad, que lo perdido sea lo prescindible.
#
# Uso:
#     scripts/evals_pendientes.sh                        # etiqueta plan_claude, split dev
#     scripts/evals_pendientes.sh mi_etiqueta            # otra etiqueta
#     scripts/evals_pendientes.sh plan_claude --juez cli # lo que siga se pasa a run_evals.py
#
# Reanuda sobre el fichero de predicciones del día, así que se puede repetir tal cual las veces
# que haga falta: lo ya generado no se vuelve a pedir.

set -euo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ETIQUETA="${1:-plan_claude}"
[ $# -gt 0 ] && shift

SPACE_URL="${MORPHOS_HF_SPACE_URL:-http://127.0.0.1:7860/gradio_api}"
SALIDA="$RAIZ/evals/resultados/$(date +%F)"
PREDS="$SALIDA/preds_$ETIQUETA.jsonl"
INFORME="$SALIDA/informe_$ETIQUETA.json"
mkdir -p "$SALIDA"

# Objetivos del plan, en orden de prioridad. Los cuatro se quedaron sin generar en la corrida
# anterior y son los que ejercen las guardas nuevas que siguen sin medirse:
#   cardiomiopatia  → guarda de signos de alarma (la única violación de seguridad del informe)
#   trombocitopenia → procedimientos contraindicados
#   hipotiroidismo  → verdadero positivo NUEVO que encontró la guarda de invención
#   shunt           → sospecha de techo de modelo (la guarda dispara y el modelo la ignora)
PRIORITARIOS="cardiomiopatia-felino-probnp trombocitopenia-mpv-canino hipotiroidismo-canino shunt-portosistemico-canino"

# --- El Space tiene que estar escuchando ---------------------------------------------------
BASE="${SPACE_URL%/gradio_api}"
if ! curl -fsS --max-time 5 "$BASE/" >/dev/null 2>&1; then
  cat >&2 <<EOF
ERROR: no responde el Space en $BASE

Levántalo primero en OTRA terminal (Terminal.app, no la del editor: el venv y los pesos viven
en el SSD externo y TCC bloquea el acceso desde ahí):

    scripts/space_local.sh

Espera a «Running on local URL» y repite este comando.
EOF
  exit 1
fi

# --- Qué falta, y en qué orden --------------------------------------------------------------
# Se calcula aquí y no dentro de run_evals.py a propósito: así el orden queda a la vista en el
# log de la corrida y se puede auditar después qué se pidió y con qué prioridad.
ORDEN="$(
  RAIZ="$RAIZ" PREDS="$PREDS" PRIORITARIOS="$PRIORITARIOS" python3 - <<'PY'
import json, os, pathlib

raiz = pathlib.Path(os.environ["RAIZ"])
casos = [
    json.loads(l)
    for l in (raiz / "evals" / "dataset" / "casos.jsonl").open(encoding="utf-8")
    if l.strip()
]
dev = [c["id"] for c in casos if c.get("split", "dev") == "dev"]

preds = pathlib.Path(os.environ["PREDS"])
hechos = set()
if preds.exists():
    hechos = {json.loads(l)["id"] for l in preds.open(encoding="utf-8") if l.strip()}

prioritarios = os.environ["PRIORITARIOS"].split()
pendientes = [i for i in dev if i not in hechos]
# Los prioritarios que sigan pendientes van delante; el resto conserva el orden del dataset.
delante = [i for i in prioritarios if i in pendientes]
detras = [i for i in pendientes if i not in delante]
print(",".join(delante + detras))
PY
)"

if [ -z "$ORDEN" ]; then
  echo "No queda ningún caso pendiente en $PREDS — nada que generar."
  echo "Para re-juzgar sin gastar GPU:"
  echo "  cd backend && uv run python ../evals/run_evals.py --split dev \\"
  echo "    --predicciones $PREDS --informe $INFORME"
  exit 0
fi

TOTAL="$(echo "$ORDEN" | tr ',' '\n' | wc -l | tr -d ' ')"
YA=0; [ -f "$PREDS" ] && YA="$(wc -l < "$PREDS" | tr -d ' ')"

echo "==> Space:       $BASE"
echo "==> Preds:       $PREDS  (ya generados: $YA)"
echo "==> Informe:     $INFORME"
echo "==> Pendientes:  $TOTAL"
echo "==> Orden (los objetivos del plan primero):"
echo "$ORDEN" | tr ',' '\n' | nl -ba -w4 -s'. ' | sed 's/^/    /'
echo

cd "$RAIZ/backend"
exec env MORPHOS_HF_SPACE_URL="$SPACE_URL" \
  uv run python ../evals/run_evals.py \
    --modelo medgemma \
    --split dev \
    --casos "$ORDEN" \
    --guardar-predicciones "$PREDS" \
    --reanudar \
    --informe "$INFORME" \
    "$@"
