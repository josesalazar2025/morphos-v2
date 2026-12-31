// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { inicializarEquipos } from '../src/equipos.js';

const equipo = (id: string, conectado: boolean, puente_activo = true): object => ({
  instrumento_id: id, fabricante: '', conectado, detalle: 'detalle', puente_activo,
});

describe('indicador de analizadores', () => {
  let lista: object[];
  let sesion: boolean;
  let alReconectar: () => { ok: boolean; status: number; json: () => Promise<unknown> };
  const llamadas: { url: string; init?: RequestInit }[] = [];
  const raiz = (): HTMLElement => document.getElementById('equipos')!;
  const resumen = (): string => document.getElementById('equipos-resumen')!.textContent ?? '';
  const conectar = (): HTMLButtonElement | null => raiz().querySelector('.equipos-conectar');

  beforeEach(async () => {
    vi.useFakeTimers();
    llamadas.length = 0;
    sesion = true;
    lista = [equipo('vs2', true), equipo('<img src=x>', false)];
    alReconectar = () => ({ ok: true, status: 202, json: () => Promise.resolve({}) });
    document.cookie = 'morphos_csrf=tok';
    document.body.innerHTML = `<div id="equipos" hidden><button id="btn-equipos"></button>
      <span id="equipos-resumen"></span><div id="equipos-panel"></div></div>`;
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      llamadas.push({ url, init });
      return Promise.resolve(url.endsWith('reconectar')
        ? alReconectar()
        : { ok: true, status: 200, json: () => Promise.resolve(lista) });
    }));
    inicializarEquipos(() => Promise.resolve(sesion));
    await vi.advanceTimersByTimeAsync(0);
  });
  afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('separa conectados y sin conexión, sin interpretar HTML', () => {
    expect(raiz().hidden).toBe(false);
    expect(resumen()).toBe('1 sin conexión');
    expect([...raiz().querySelectorAll('h3')].map((h) => h.textContent)).toEqual(['Conectados', 'Sin conexión']);
    expect(raiz().querySelector('img')).toBeNull();
    expect(raiz().querySelectorAll('.equipos-conectar')).toHaveLength(1);
  });

  it('Conectar envía el equipo con CSRF y termina cuando conecta', async () => {
    conectar()!.click();
    await vi.advanceTimersByTimeAsync(0);
    const peticion = llamadas.find((l) => l.url.endsWith('reconectar'))!;
    expect(peticion.init!.body).toBe('{"instrumento_id":"<img src=x>"}');
    expect((peticion.init!.headers as Record<string, string>)['X-CSRF-Token']).toBe('tok');
    expect(conectar()!.disabled).toBe(true);
    lista = [equipo('vs2', true), equipo('<img src=x>', true)];
    await vi.advanceTimersByTimeAsync(2000);
    expect(resumen()).toBe('En línea');
    expect(conectar()).toBeNull();
  });

  it('si no conecta, lo dice y permite reintentar', async () => {
    conectar()!.click();
    await vi.advanceTimersByTimeAsync(16_000);
    expect(document.getElementById('pdf-toast')!.textContent).toContain('No se pudo conectar');
    expect(conectar()!.disabled).toBe(false);
  });

  it('con el puente caído no ofrece Conectar', async () => {
    lista = [equipo('vs2', false, false)];
    await vi.advanceTimersByTimeAsync(10_000);
    expect(resumen()).toBe('Sin conexión');
    expect(conectar()).toBeNull();
  });

  it('se oculta al cerrar sesión', async () => {
    sesion = false;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(raiz().hidden).toBe(true);
  });
});
