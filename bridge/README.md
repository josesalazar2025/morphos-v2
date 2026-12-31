# Puente local Morphos (bridge)

Lee los analizadores de laboratorio en la LAN de la clínica y reenvía los resultados
normalizados a la API de Morphos (que corre en HF Spaces) por HTTPS autenticado. Es un
proyecto **uv independiente** del backend: sus dependencias de serie/HL7 no entran en la
imagen desplegada.

```
analizador → transporte (serie/MLLP) → parser (ASTM/HL7) → normalizador → reenviador → POST /api/lab/ingesta
```

## Instalar y ejecutar

```bash
cd bridge
uv sync
cp .env.example .env      # edita MORPHOS_BRIDGE_URL, API_KEY y el transporte
uv run python -m bridge.main
```

La `API_KEY` debe ser una de las claves configuradas en el backend (`MORPHOS_LAB_API_KEYS`).

Ejecutar como servicio: envuelve `uv run python -m bridge.main` en una unidad systemd (o un
contenedor) en un equipo de la clínica que esté en la misma red que el analizador.

### Conectar varios equipos a la vez

Declara `MORPHOS_BRIDGE_INSTRUMENTOS` como una lista JSON (una línea) — un puente atiende a
todos en paralelo, cada uno con su parser por fabricante:

```
MORPHOS_BRIDGE_INSTRUMENTOS=[
  {"fabricante":"bionote","transporte":"mllp","instrumento_id":"vcheck-1","puerto":2575},
  {"fabricante":"abaxis","transporte":"serie","instrumento_id":"vetscan-1","serie_puerto":"/dev/ttyUSB0"},
  {"fabricante":"horiba","transporte":"serie","instrumento_id":"micros-1","serie_puerto":"/dev/ttyUSB1"}
]
```

El `fabricante` selecciona automáticamente el adaptador (Bionote→HL7, Abaxis/Horiba→ASTM) y,
en el backend, la tabla `data/lab_mapeos/<fabricante>.json`. En el analizador, configura el
destino: los de MLLP apuntan a `IP-del-puente:puerto`; los de serie se cablean al puerto USB/RS-232.

## Equipos soportados (alcance actual)

| Equipo | Protocolo | Transporte | Adaptador |
|--------|-----------|------------|-----------|
| Bionote Vcheck V200 | HL7 v2.6 PCD-01 | MLLP/TCP | `adaptadores/hl7v2.py` |
| Abaxis VetScan (VS2) | ASTM E1394 (configurar salida **ASTM**, no ASCII/XML) | serie | `adaptadores/astm_generico.py` |
| Scil / Horiba | ASTM E1394 | serie | `adaptadores/astm_generico.py` |

Lo que dice la documentación de cada equipo (consultada el 2026-12-31), pendiente de confirmar con
una captura:

- **Abaxis VS2:** 9600 8N1 por USB. De fábrica **no** emite ASTM sino ASCII, que el puente no lee; el
  manual (§ 5.13) remite a soporte de Abaxis/Zoetis para activarlo. Conviene pedirlo antes del piloto.
- **Scil/Horiba:** la familia Micros parece usar 38400 8N1 y no 9600 (fuente secundaria): míralo en el equipo. El protocolo ASTM se
  elige en el equipo. Sistema de unidades «Standard» de fábrica; no usar «Japan», que cuenta en
  10²/mm³ y 10⁴/mm³ y se retendría.
- **Bionote V200:** actúa de cliente TCP. En Supervisor > Setting > General settings > Network > LIS
  Parameters: IP y puerto del puente, `Client`, protocolo `HL7(B)`, `Auto Send: On`.

IDEXX queda fuera de alcance por ahora.

## Fiabilidad del enlace

- **Serie:** ACK/NAK por marco con checksum. Si el puerto falta o se desconecta, se reintenta cada 5 s
  sin afectar a los demás equipos.
- **HL7:** el ACK dice lo que pasó: `AA` guardado en disco, `AE` no se pudo guardar (el equipo debe
  reenviar), `AR` mensaje sin resultados utilizables.
- **Envío:** el spool se vacía en orden de llegada y aparte de la recepción, así que una caída de
  Morphos no hace esperar al equipo.
- **Indicador de equipos:** el puente informa a Morphos cada 5 s y recoge ahí los «Conectar» de la
  app. En serie, «conectado» significa que el puerto está abierto: con un adaptador USB-RS232 el
  puerto sigue ahí aunque el analizador esté apagado. En MLLP es el equipo quien llama, así que
  «Conectar» comprueba si responde en la red; pon `ip_equipo` para detectarlo antes de su primer envío.
- **Unidades:** un valor cuya unidad no se reconoce, o no cuadra con su magnitud (WBC 80 /µL), no se
  importa: aparece en la app como «no importado». Si es una grafía legítima del equipo, se añade a
  `_SINONIMOS` en `backend/app/lab/mapeo.py`.
- **Varios equipos, misma muestra:** el backend fusiona sus resultados, salvo que el nombre de la
  mascota difiera o lleguen con más de 12 h de diferencia (ID reutilizado): ahí queda sólo lo último.
- **Resultado sin ID de muestra:** no se envía. Queda en el spool como `<id>.sin_muestra`; para
  recuperarlo, rellena `muestra_id` dentro del fichero y renómbralo a `.json`.

## Checklist de validación con el equipo real (por analizador)

El parseo genérico y las tablas de mapeo se **finalizan con capturas reales** — no se puede
cerrar sólo desde código:

1. Capturar 3–5 corridas reales (log del puerto serie, o pcap del MLLP).
2. Confirmar los parámetros: **serie** → baudios/paridad/bits (`SERIE_*` en `.env`); **MLLP** → IP/puerto y que el
   equipo espera ACK.
3. Confirmar **qué campo lleva el ID de muestra** (OBR-3 en HL7; O-3 en ASTM) y que coincide
   con lo que el veterinario teclea/escanea en Morphos.
4. Confirmar las **unidades** reportadas y los **códigos de prueba** (OBX-3 / R-3); añadir los
   que falten a `data/lab_mapeos/<fabricante>.json` en el backend (mira los `no_mapeados` que
   devuelve la ingesta).

## Pruebas

```bash
uv run pytest        # parsers (HL7/ASTM) + fiabilidad del reenviador (spool/retry)
```

Las pruebas usan fixtures capturadas; la corrección final contra el hardware es manual (ver
checklist).
