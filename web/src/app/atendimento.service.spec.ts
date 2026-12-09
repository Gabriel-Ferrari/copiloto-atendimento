import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { AtendimentoService } from './atendimento.service';
import { LoginService } from './login.service';

const BRUNO = { id: 'c-002', nome: 'Bruno Lima', segmento: 'varejo', criado: false };
const MEMORIA = '/api/clientes/c-002/memoria';

/** A resposta da API como a rota manda: um evento SSE por item, na ordem. */
function sse(...eventos: [string, unknown][]): Response {
  const corpo = eventos
    .map(([evento, dados]) => `event: ${evento}\ndata: ${JSON.stringify(dados)}\n\n`)
    .join('');
  return new Response(corpo, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

describe('AtendimentoService', () => {
  let servico: AtendimentoService;
  let http: HttpTestingController;
  const login = { cabecalhos: () => ({ 'X-Visitante': 'v-1' }), expirou: vi.fn() };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        { provide: LoginService, useValue: login },
      ],
    });
    servico = TestBed.inject(AtendimentoService);
    http = TestBed.inject(HttpTestingController);
    servico.cliente.set(BRUNO);
    servico.atendimentoId.set('a-1');
    login.expirou.mockClear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    http.verify();
  });

  /** Envia a mensagem e responde a memória, que o serviço recarrega no fim de cada rodada. */
  async function enviar(resposta: Response, texto = 'meu saldo e o Pix'): Promise<void> {
    const fetch = vi.fn(async () => resposta);
    vi.stubGlobal('fetch', fetch);
    const rodada = servico.enviar(texto);
    expect(servico.ocupado()).toBe(true);
    const memoria = await vi.waitFor(() => http.expectOne(MEMORIA));
    memoria.flush({ fatos: [], acoes: [] });
    await rodada;
    expect(fetch).toHaveBeenCalledWith(
      '/api/atendimentos/a-1/mensagens',
      expect.objectContaining({ method: 'POST' }),
    );
  }

  it('monta o rascunho na ordem da triagem e guarda a pendência', async () => {
    const pendente = {
      tipo: 'revisao',
      sugestao: 'Bruno, ...',
      destinos: ['pix', 'conta'],
      alertas: [],
    };
    await enviar(
      sse(
        ['mensagem', { autor: 'cliente', texto: 'meu saldo e o Pix' }],
        [
          'passo',
          { etapa: 'triagem', destinos: ['pix', 'conta'], espera: {}, por: 'modelo', motivo: '' },
        ],
        // conta escreve primeiro, mas a triagem pôs o Pix antes
        ['texto', { especialista: 'conta', texto: 'Seu saldo é ' }],
        ['texto', { especialista: 'pix', texto: 'Seu limite do Pix é R$ 1.000,00.' }],
        ['texto', { especialista: 'conta', texto: 'R$ 48.210,00.' }],
        ['pendente', pendente],
      ),
    );

    expect(servico.mensagens()).toEqual([{ autor: 'cliente', texto: 'meu saldo e o Pix' }]);
    expect(servico.destinos()).toEqual(['pix', 'conta']);
    expect(servico.rascunhoAoVivo()).toBe(
      'Seu limite do Pix é R$ 1.000,00.\n\nSeu saldo é R$ 48.210,00.',
    );
    expect(servico.pendente()).toEqual(pendente);
    expect(servico.ocupado()).toBe(false);
    expect(servico.podeEnviar()).toBe(false); // com pendência, o atendente revisa antes de mandar outra
  });

  it('descarta o texto escrito antes de uma ferramenta e congela a parte pronta', async () => {
    await enviar(
      sse(
        ['passo', { etapa: 'triagem', destinos: ['conta'], espera: {}, por: 'regra', motivo: '' }],
        ['texto', { especialista: 'conta', texto: 'Vou consultar.' }],
        [
          'passo',
          { etapa: 'ferramenta', especialista: 'conta', nome: 'consultar_saldo', args: {} },
        ],
        ['texto', { especialista: 'conta', texto: 'Bruno, seu saldo é R$ 48.210,00.' }],
        ['passo', { etapa: 'sugestao', especialista: 'conta' }],
        ['texto', { especialista: 'conta', texto: ' (atrasado)' }],
      ),
    );

    expect(servico.partes()).toEqual([
      { especialista: 'conta', texto: 'Bruno, seu saldo é R$ 48.210,00.', pronta: true },
    ]);
    expect(servico.passos().map((p) => p.etapa)).toEqual(['triagem', 'ferramenta', 'sugestao']);
  });

  it('com mais de um assunto, o texto do juntar vale sobre as partes', async () => {
    await enviar(
      sse(
        [
          'passo',
          { etapa: 'triagem', destinos: ['pix', 'conta'], espera: {}, por: 'modelo', motivo: '' },
        ],
        ['texto', { especialista: 'pix', texto: 'Parte do Pix.' }],
        ['texto', { especialista: 'conta', texto: 'Parte da conta.' }],
        ['texto', { especialista: 'juntar', texto: ' Bruno, uma resposta só. ' }],
      ),
    );

    expect(servico.rascunhoAoVivo()).toBe('Bruno, uma resposta só.');
  });

  it('mostra o erro que a API manda no meio do fluxo', async () => {
    await enviar(sse(['erro', { mensagem: 'O modelo não respondeu. Tente de novo.' }]));

    expect(servico.erro()).toBe('O modelo não respondeu. Tente de novo.');
  });

  it('HTTP 401 devolve o atendente a visitante, sem mensagem de erro', async () => {
    await enviar(new Response(JSON.stringify({ detail: 'Token vencido.' }), { status: 401 }));

    expect(login.expirou).toHaveBeenCalledOnce();
    expect(servico.erro()).toBeNull();
  });

  it('HTTP 429 mostra o motivo que a API deu', async () => {
    await enviar(
      new Response(JSON.stringify({ detail: 'Limite do dia atingido.' }), { status: 429 }),
    );

    expect(login.expirou).not.toHaveBeenCalled();
    expect(servico.erro()).toBe('Limite do dia atingido.');
    expect(servico.ocupado()).toBe(false);
  });

  it('sem atendimento aberto, não chama a API', async () => {
    const fetch = vi.fn();
    vi.stubGlobal('fetch', fetch);
    servico.atendimentoId.set(null);

    await servico.enviar('oi');

    expect(fetch).not.toHaveBeenCalled();
  });
});
