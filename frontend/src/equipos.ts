// Indicador de analizadores en la cabecera: cuáles están conectados y cuáles no, con «Conectar».
//
// El navegador no alcanza los equipos: pregunta al backend, que sabe lo que informó el puente. Un
// «Conectar» viaja igual de vuelta, así que el resultado se ve sondeando unos segundos.

import { elIdOpt, leerCookie } from './dom.js';
import { mostrarToast } from './form-inject.js';
import { manejadorAsync } from './async.js';

interface Equipo {
  instrumento_id: string;
  fabricante: string;
  conectado: boolean;
  detalle: string;
  puente_activo: boolean;
}

const INTERVALO_MS = 10_000;
const ESPERA_RECONEXION_MS = 2_000;
const INTENTOS_RECONEXION = 8; // ~16 s: el puente informa cada 5 s y el sondeo de red tarda 2 s

export function inicializarEquipos(estaAutenticado: () => Promise<boolean>): void {
  const contenedor = elIdOpt('equipos');
  const boton = elIdOpt<HTMLButtonElement>('btn-equipos');
  const resumen = elIdOpt('equipos-resumen');
  const panel = elIdOpt('equipos-panel');
  if (!contenedor || !boton || !resumen || !panel) return;

  let equipos: Equipo[] = [];
  let pintado = '';
  const conectando = new Set<string>();

  const fila = (equipo: Equipo): HTMLLIElement => {
    const li = document.createElement('li');
    const texto = document.createElement('div');
    const nombre = document.createElement('strong');
    nombre.textContent = equipo.instrumento_id;
    const detalle = document.createElement('span');
    detalle.textContent = equipo.detalle;
    texto.append(nombre, detalle);
    li.append(texto);
    // Con el puente caído no hay quien reintente: el detalle ya dice qué revisar.
    if (!equipo.conectado && equipo.puente_activo) {
      const enCurso = conectando.has(equipo.instrumento_id);
      const conectar = document.createElement('button');
      conectar.type = 'button';
      conectar.className = 'boton equipos-conectar';
      conectar.textContent = enCurso ? 'Conectando…' : 'Conectar';
      conectar.disabled = enCurso;
      conectar.setAttribute('aria-label', `${conectar.textContent} ${equipo.instrumento_id}`);
      conectar.addEventListener('click', manejadorAsync('Conectar equipo', () => reconectar(equipo.instrumento_id)));
      li.append(conectar);
    }
    return li;
  };

  const pintar = (): void => {
    // Repintar sin cambios quitaría el foco y movería el botón bajo el cursor en cada sondeo.
    const firma = JSON.stringify([equipos, [...conectando]]);
    if (firma === pintado) return;
    pintado = firma;

    contenedor.hidden = equipos.length === 0;
    const caidos = equipos.filter((e) => !e.conectado);
    contenedor.dataset.estado = caidos.length === 0 ? 'ok' : caidos.length === equipos.length ? 'caido' : 'parcial';
    resumen.textContent =
      caidos.length === 0 ? 'En línea' : caidos.length === equipos.length ? 'Sin conexión' : `${caidos.length} sin conexión`;

    panel.replaceChildren();
    for (const [titulo, grupo] of [
      ['Conectados', equipos.filter((e) => e.conectado)],
      ['Sin conexión', caidos],
    ] as const) {
      if (grupo.length === 0) continue;
      const h3 = document.createElement('h3');
      h3.textContent = titulo;
      const ul = document.createElement('ul');
      ul.append(...grupo.map(fila));
      panel.append(h3, ul);
    }
  };

  const actualizar = async (): Promise<void> => {
    if (!(await estaAutenticado())) {
      equipos = [];
    } else {
      try {
        const resp = await fetch('/api/lab/equipos', { credentials: 'same-origin' });
        if (resp.ok) equipos = (await resp.json()) as Equipo[];
        else if (resp.status === 401) equipos = [];
        else return; // 429 o 5xx pasajero: se conserva lo último que se supo
      } catch {
        // Sin red no se sabe nada de los equipos; decir «En línea» sería mentir.
        equipos = equipos.map((e) => ({
          ...e, conectado: false, puente_activo: false, detalle: 'Sin conexión con Morphos',
        }));
      }
    }
    pintar();
  };

  const reconectar = async (id: string): Promise<void> => {
    if (conectando.has(id)) return;
    conectando.add(id);
    pintar();
    try {
      const resp = await fetch('/api/lab/reconectar', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': leerCookie('morphos_csrf') ?? '' },
        body: JSON.stringify({ instrumento_id: id }),
      });
      if (!resp.ok) {
        const datos = (await resp.json().catch(() => ({}))) as { detail?: unknown };
        mostrarToast(typeof datos.detail === 'string' ? datos.detail : 'No se pudo pedir la reconexión.', true);
        return;
      }
      for (let intento = 0; intento < INTENTOS_RECONEXION; intento++) {
        await new Promise((r) => setTimeout(r, ESPERA_RECONEXION_MS));
        await actualizar();
        if (equipos.find((e) => e.instrumento_id === id)?.conectado) {
          mostrarToast(`${id} conectado.`);
          return;
        }
      }
      const detalle = equipos.find((e) => e.instrumento_id === id)?.detalle ?? '';
      mostrarToast(`No se pudo conectar ${id}. ${detalle}`.trim(), true);
    } finally {
      conectando.delete(id);
      pintar();
    }
  };

  // El panel se abre solo al pasar el ratón o con el foco (CSS); el clic es para pantallas táctiles.
  const abrir = (abierto: boolean): void => {
    contenedor.classList.toggle('abierto', abierto);
    boton.setAttribute('aria-expanded', String(abierto));
  };
  boton.addEventListener('click', () => abrir(!contenedor.classList.contains('abierto')));
  document.addEventListener('click', (e) => {
    // `composedPath`: al pulsar «Conectar» el botón ya se ha repintado y no está en el DOM.
    if (!e.composedPath().includes(contenedor)) abrir(false);
  });
  contenedor.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    abrir(false);
    (document.activeElement as HTMLElement | null)?.blur();
  });

  // Si la cabecera se parte en dos líneas el botón queda a la izquierda, y el panel se saldría.
  const orientar = (): void => {
    contenedor.classList.toggle('hacia-derecha', boton.getBoundingClientRect().right < window.innerWidth / 2);
  };
  contenedor.addEventListener('mouseenter', orientar);
  contenedor.addEventListener('focusin', orientar);

  const sondear = manejadorAsync('Estado de los equipos', async () => {
    if (!document.hidden) await actualizar();
  });
  contenedor.addEventListener('mouseenter', sondear);
  document.addEventListener('visibilitychange', sondear);
  setInterval(() => sondear(new Event('sondeo')), INTERVALO_MS);
  sondear(new Event('sondeo'));
}
