// @vitest-environment jsdom
// Prueba la ruta de inyección compartida (form-inject.ts) que usa el importador de
// analizadores: dado un ResultadoMapeado ya con claves canónicas, rellena los inputs por
// `name`, respeta los <select> semicuantitativos y dispara evaluar una sola vez.

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { aplicarValoresAFormulario, aplicarPacienteAFormulario } from '../src/form-inject.js';
import { inicializarImportLab } from '../src/lab-import.js';

function montarFormulario(): void {
  document.body.innerHTML = `
    <input name="gluc" type="number">
    <input name="creat" type="number">
    <select name="uri-prot">
      <option value=""></option>
      <option value="+"></option>
      <option value="+++"></option>
    </select>
    <select id="pt-especie"><option value=""></option><option value="Canino"></option><option value="Felino"></option></select>
    <input id="pt-raza" type="text">
    <input id="pt-edad" type="number">
    <select id="pt-edad-unidad"><option value="anyos"></option><option value="meses"></option></select>
    <select id="pt-sexo"><option value=""></option><option value="Macho"></option><option value="Hembra"></option></select>
  `;
}

describe('aplicarValoresAFormulario', () => {
  beforeEach(montarFormulario);

  it('inyecta valores numéricos por name y llama evaluar una vez', () => {
    const evaluar = vi.fn();
    const n = aplicarValoresAFormulario({ gluc: 90, creat: 1.2 }, evaluar);
    expect(n).toBe(2);
    expect((document.querySelector('[name="gluc"]') as HTMLInputElement).value).toBe('90');
    expect((document.querySelector('[name="creat"]') as HTMLInputElement).value).toBe('1.2');
    expect(evaluar).toHaveBeenCalledTimes(1);
  });

  it('inyecta semicuantitativos sólo si la opción existe', () => {
    const evaluar = vi.fn();
    expect(aplicarValoresAFormulario({ 'uri-prot': '+++' }, evaluar)).toBe(1);
    expect((document.querySelector('[name="uri-prot"]') as HTMLSelectElement).value).toBe('+++');
    // Un valor de opción inexistente no se aplica.
    expect(aplicarValoresAFormulario({ 'uri-prot': '++++' }, evaluar)).toBe(0);
  });

  it('ignora claves sin campo y no llama evaluar si nada se rellenó', () => {
    const evaluar = vi.fn();
    expect(aplicarValoresAFormulario({ inexistente: 5 }, evaluar)).toBe(0);
    expect(evaluar).not.toHaveBeenCalled();
  });

  it('resalta los campos rellenados cuando se pide', () => {
    aplicarValoresAFormulario({ gluc: 90 }, () => {}, { resaltar: true });
    expect((document.querySelector('[name="gluc"]') as HTMLElement).classList.contains('campo-importado')).toBe(true);
  });
});

describe('aplicarPacienteAFormulario', () => {
  beforeEach(montarFormulario);

  it('rellena especie/raza/sexo/edad', () => {
    const n = aplicarPacienteAFormulario({ especie: 'Canino', raza: 'Labrador', sexo: 'Macho', edad: 3, edadUnidad: 'anyos' });
    expect(n).toBe(5);
    expect((document.getElementById('pt-especie') as HTMLSelectElement).value).toBe('Canino');
    expect((document.getElementById('pt-raza') as HTMLInputElement).value).toBe('Labrador');
    expect((document.getElementById('pt-sexo') as HTMLSelectElement).value).toBe('Macho');
    expect((document.getElementById('pt-edad') as HTMLInputElement).value).toBe('3');
  });
});

describe('importación desde el analizador', () => {
  const importar = async (respuesta: object): Promise<void> => {
    document.body.innerHTML = `
      <div class="fila-campo"><label for="g">Glucosa</label><input id="g" name="gluc" type="number"></div>
      <input id="lab-muestra-id" value="S-1"><button id="btn-importar-lab"></button>
      <ul id="lab-retenidos" hidden></ul>`;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ status: 200, json: () => Promise.resolve(respuesta) }));
    inicializarImportLab(() => {});
    document.getElementById('btn-importar-lab')!.click();
    await vi.waitFor(() => expect(document.getElementById('pdf-toast')).not.toBeNull());
    vi.unstubAllGlobals();
  };
  const base = { muestra_id: 'S-1', instrumento_id: 'q', momento: '', no_mapeados: [] };
  const aviso = (): string | undefined => document.querySelector('.aviso-limite')?.textContent ?? undefined;

  it('un límite se avisa junto al campo hasta que se edita', async () => {
    await importar({
      ...base,
      analitos: { gluc: { clave: 'gluc', valor: 700, calificador: '>', valor_original: '700', unidad_original: 'mg/dL' } },
    });
    const campo = document.querySelector<HTMLInputElement>('[name="gluc"]')!;
    expect(campo.value).toBe('700');
    expect(aviso()).toBe('Equipo: >700 mg/dL');
    campo.dispatchEvent(new Event('input'));
    expect(aviso()).toBeUndefined();
  });

  it('otra importación retira el aviso anterior', async () => {
    await importar({ ...base, analitos: { gluc: { clave: 'gluc', valor: 700, calificador: '>', valor_original: '>700' } } });
    expect(aviso()).toBe('Equipo: >700');
    aplicarValoresAFormulario({ gluc: 90 }, () => {});
    expect(aviso()).toBeUndefined();
  });

  it('lista lo retenido como texto, sin interpretar HTML', async () => {
    await importar({
      ...base,
      analitos: {},
      retenidos: [{ codigo_prueba: 'MG', valor: '0.8', unidad: '<img src=x>', motivo: 'unidad no reconocida' }],
    });
    const lista = document.getElementById('lab-retenidos')!;
    expect(lista.hidden).toBe(false);
    expect(lista.textContent).toContain('MG: 0.8 <img src=x> — no importado');
    expect(lista.querySelector('img')).toBeNull();
  });
});
