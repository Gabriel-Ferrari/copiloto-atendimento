// SSE sobre POST: o EventSource do navegador só faz GET, então lemos o corpo do fetch em fluxo.

export interface EventoSse {
  evento: string;
  dados: unknown;
}

/** A API recusou o pedido; `status` diz por quê (401: sem login válido). */
export class ErroDaApi extends Error {
  constructor(
    readonly status: number,
    mensagem: string,
  ) {
    super(mensagem);
  }
}

export async function* postSse(url: string, corpo: unknown, token?: string | null): AsyncGenerator<EventoSse> {
  const resposta = await fetch(url, {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      accept: 'text/event-stream',
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(corpo),
  });
  if (!resposta.ok || !resposta.body) {
    throw new ErroDaApi(resposta.status, await mensagemDeErro(resposta));
  }
  const leitor = resposta.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  for (;;) {
    const { value, done } = await leitor.read();
    if (done) return;
    buffer += value.replaceAll('\r\n', '\n');
    let fim: number;
    while ((fim = buffer.indexOf('\n\n')) >= 0) {
      const evento = lerBloco(buffer.slice(0, fim));
      buffer = buffer.slice(fim + 2);
      if (evento) yield evento;
    }
  }
}

function lerBloco(bloco: string): EventoSse | null {
  let evento = 'message';
  const dados: string[] = [];
  for (const linha of bloco.split('\n')) {
    if (linha.startsWith('event:')) evento = linha.slice(6).trim();
    else if (linha.startsWith('data:')) dados.push(linha.slice(5).trimStart());
  }
  return dados.length ? { evento, dados: JSON.parse(dados.join('\n')) } : null;
}

async function mensagemDeErro(resposta: Response): Promise<string> {
  try {
    const { detail } = await resposta.json();
    return typeof detail === 'string' ? detail : `Pedido inválido (HTTP ${resposta.status}).`;
  } catch {
    return `A API respondeu HTTP ${resposta.status}.`;
  }
}
