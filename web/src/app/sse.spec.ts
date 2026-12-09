import { ErroDaApi, EventoSse, postSse } from './sse';

/** Uma resposta da API em pedaços, como chega pela rede: um evento pode vir partido entre dois pedaços. */
function respostaSse(...pedacos: string[]): Response {
  const bytes = new TextEncoder();
  const corpo = new ReadableStream<Uint8Array>({
    start(controle) {
      for (const pedaco of pedacos) controle.enqueue(bytes.encode(pedaco));
      controle.close();
    },
  });
  return new Response(corpo, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

async function todos(eventos: AsyncGenerator<EventoSse>): Promise<EventoSse[]> {
  const lidos: EventoSse[] = [];
  for await (const evento of eventos) lidos.push(evento);
  return lidos;
}

describe('postSse', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('manda o corpo em JSON com os cabeçalhos do atendente', async () => {
    const fetch = vi.fn(async () => respostaSse());
    vi.stubGlobal('fetch', fetch);

    await todos(postSse('/api/x', { texto: 'oi' }, { 'X-Visitante': 'v-1' }));

    expect(fetch).toHaveBeenCalledWith('/api/x', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'X-Visitante': 'v-1',
      },
      body: '{"texto":"oi"}',
    });
  });

  it('junta evento partido entre pedaços, aceita \\r\\n e ignora bloco sem dados', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        respostaSse(
          'event: passo\ndata: {"etapa":',
          '"triagem"}\n\n: comentário\n\n',
          'event: texto\r\ndata: {"texto": "Olá"}\r\n\r\n',
          'data: 1\n\n',
        ),
      ),
    );

    expect(await todos(postSse('/api/x', {}, {}))).toEqual([
      { evento: 'passo', dados: { etapa: 'triagem' } },
      { evento: 'texto', dados: { texto: 'Olá' } },
      { evento: 'message', dados: 1 }, // sem `event:`, o nome padrão do SSE
    ]);
  });

  it('junta as linhas de data de um evento', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => respostaSse('event: x\ndata: [1,\ndata: 2]\n\n')),
    );

    expect(await todos(postSse('/api/x', {}, {}))).toEqual([{ evento: 'x', dados: [1, 2] }]);
  });

  it.each([
    [429, { detail: 'Limite do dia atingido.' }, 'Limite do dia atingido.'],
    [422, { detail: [{ msg: 'campo faltando' }] }, 'Pedido inválido (HTTP 422).'],
    [502, 'Bad Gateway', 'A API respondeu HTTP 502.'],
  ])(
    'HTTP %i vira ErroDaApi com uma mensagem para o atendente',
    async (status, corpo, mensagem) => {
      const texto = typeof corpo === 'string' ? corpo : JSON.stringify(corpo);
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(texto, { status })),
      );

      const erro = await todos(postSse('/api/x', {}, {})).catch((e: unknown) => e);

      expect(erro).toBeInstanceOf(ErroDaApi);
      expect(erro).toMatchObject({ status, message: mensagem });
    },
  );
});
