import { HttpClient } from '@angular/common/http';
import { computed, inject, Injectable, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import {
  ClienteResumo,
  Consumo,
  DecisaoDeAcao,
  MemoriaDoCliente,
  MensagemDaConversa,
  ParteDoRascunho,
  Passo,
  PedacoDoRascunho,
  Pendencia,
} from './modelos';
import { LoginService } from './login.service';
import { ErroDaApi, postSse } from './sse';

/** Estado do atendimento em signals. Os componentes só leem os signals e chamam os métodos. */
@Injectable({ providedIn: 'root' })
export class AtendimentoService {
  private readonly http = inject(HttpClient);
  private readonly login = inject(LoginService);

  readonly clientes = signal<ClienteResumo[]>([]);
  readonly cliente = signal<ClienteResumo | null>(null);
  readonly atendimentoId = signal<string | null>(null);
  readonly mensagens = signal<MensagemDaConversa[]>([]);
  readonly passos = signal<Passo[]>([]);
  /**
   * O rascunho enquanto o modelo escreve, uma parte por especialista. Eles escrevem ao mesmo tempo; as partes aparecem
   * na ordem da triagem, a mesma da resposta juntada. O que vale é a sugestão da revisão.
   */
  readonly partes = signal<ParteDoRascunho[]>([]);
  /** Os assuntos da última triagem, na ordem. */
  readonly destinos = computed(
    () =>
      this.passos()
        .filter((p) => p.etapa === 'triagem')
        .at(-1)?.destinos ?? [],
  );
  readonly rascunhoAoVivo = computed(() => {
    // com mais de um assunto, o `juntar` reescreve as respostas numa só: quando ele começa, vale o texto dele
    const redacao = this.partes().find((p) => p.especialista === 'juntar');
    if (redacao) return redacao.texto.trim();
    const ordem = this.destinos();
    return [...this.partes()]
      .sort((a, b) => ordem.indexOf(a.especialista) - ordem.indexOf(b.especialista))
      .map((p) => p.texto.trim())
      .filter(Boolean)
      .join('\n\n');
  });
  readonly pendente = signal<Pendencia | null>(null);
  readonly memoria = signal<MemoriaDoCliente | null>(null);
  readonly consumo = signal<Consumo | null>(null);
  readonly ocupado = signal(false);
  readonly erro = signal<string | null>(null);
  readonly podeEnviar = computed(() => !!this.atendimentoId() && !this.ocupado() && !this.pendente());

  async carregarClientes(): Promise<void> {
    try {
      this.clientes.set(await firstValueFrom(this.http.get<ClienteResumo[]>('/api/clientes')));
    } catch {
      this.erro.set('A API não respondeu. Ela está rodando em http://127.0.0.1:8000?');
    }
  }

  async iniciar(cliente: ClienteResumo): Promise<void> {
    this.ocupado.set(true);
    this.erro.set(null);
    try {
      const { id } = await firstValueFrom(
        this.http.post<{ id: string }>('/api/atendimentos', { cliente_id: cliente.id }),
      );
      this.cliente.set(cliente);
      this.atendimentoId.set(id);
      this.mensagens.set([]);
      this.passos.set([]);
      this.partes.set([]);
      this.pendente.set(null);
      this.consumo.set(null);
      await this.atualizarMemoria();
    } catch {
      this.erro.set('Não deu para abrir o atendimento. Confira se a API está rodando e tente de novo.');
    } finally {
      this.ocupado.set(false);
    }
  }

  /** Cria um cliente fictício e já abre o atendimento dele. Devolve se deu certo. */
  async criarCliente(nome: string, segmento: string): Promise<boolean> {
    this.ocupado.set(true);
    this.erro.set(null);
    let cliente: ClienteResumo;
    try {
      cliente = await firstValueFrom(this.http.post<ClienteResumo>('/api/clientes', { nome, segmento }));
    } catch {
      this.erro.set('Não deu para criar o cliente. Use só letras no nome e tente de novo.');
      return false;
    } finally {
      this.ocupado.set(false);
    }
    this.clientes.update((todos) => [...todos, cliente]);
    await this.iniciar(cliente);
    return true;
  }

  /** Troca o nome de um cliente criado pelo atendente. Devolve se deu certo. */
  async renomearCliente(id: string, nome: string): Promise<boolean> {
    this.ocupado.set(true);
    this.erro.set(null);
    try {
      const cliente = await firstValueFrom(this.http.patch<ClienteResumo>(`/api/clientes/${id}`, { nome }));
      this.clientes.update((todos) => todos.map((c) => (c.id === id ? cliente : c)));
      this.cliente.update((aberto) => (aberto?.id === id ? cliente : aberto));
      return true;
    } catch {
      this.erro.set('Não deu para trocar o nome. Use só letras e tente de novo.');
      return false;
    } finally {
      this.ocupado.set(false);
    }
  }

  /** Exclui um cliente criado pelo atendente; se ele estava no atendimento aberto, volta para a escolha. */
  async excluirCliente(id: string): Promise<boolean> {
    this.ocupado.set(true);
    this.erro.set(null);
    try {
      await firstValueFrom(this.http.delete(`/api/clientes/${id}`));
      this.clientes.update((todos) => todos.filter((c) => c.id !== id));
      if (this.cliente()?.id === id) this.novo();
      return true;
    } catch {
      this.erro.set('Não deu para excluir o cliente. Tente de novo.');
      return false;
    } finally {
      this.ocupado.set(false);
    }
  }

  /** Volta para a escolha de cliente. O atendimento anterior continua salvo no servidor. */
  novo(): void {
    this.cliente.set(null);
    this.atendimentoId.set(null);
    this.mensagens.set([]);
    this.passos.set([]);
    this.partes.set([]);
    this.pendente.set(null);
    this.memoria.set(null);
    this.consumo.set(null);
    this.erro.set(null);
  }

  enviar(texto: string): Promise<void> {
    this.passos.set([]);
    this.partes.set([]);
    return this.rodar('mensagens', { texto });
  }

  revisar(acao: 'aprovar' | 'editar' | 'descartar', texto?: string): Promise<void> {
    this.partes.set([]);
    return this.rodar('revisao', { acao, texto });
  }

  decidirAcoes(decisoes: DecisaoDeAcao[]): Promise<void> {
    return this.rodar('acoes', { decisoes });
  }

  private async rodar(rota: string, corpo: unknown): Promise<void> {
    const id = this.atendimentoId();
    if (!id) return;
    this.ocupado.set(true);
    this.erro.set(null);
    this.pendente.set(null);
    try {
      for await (const { evento, dados } of postSse(`/api/atendimentos/${id}/${rota}`, corpo, this.login.cabecalhos())) {
        if (evento === 'mensagem') this.mensagens.update((m) => [...m, dados as MensagemDaConversa]);
        else if (evento === 'texto') this.escrever(dados as PedacoDoRascunho);
        else if (evento === 'passo') this.registrar(dados as Passo);
        else if (evento === 'pendente') this.pendente.set(dados as Pendencia);
        else if (evento === 'consumo') this.consumo.set(dados as Consumo);
        else if (evento === 'erro') this.erro.set((dados as { mensagem: string }).mensagem);
      }
    } catch (e) {
      if (e instanceof ErroDaApi && e.status === 401) this.login.expirou();
      else this.erro.set(e instanceof Error ? e.message : 'Falha de conexão com a API.');
    } finally {
      this.ocupado.set(false);
      await this.atualizarMemoria();
    }
  }

  private escrever({ especialista, texto }: PedacoDoRascunho): void {
    this.partes.update((partes) => {
      const parte = partes.find((p) => p.especialista === especialista);
      if (!parte) return [...partes, { especialista, texto, pronta: false }];
      return parte.pronta ? partes : partes.map((p) => (p === parte ? { ...p, texto: p.texto + texto } : p));
    });
  }

  private registrar(passo: Passo): void {
    this.passos.update((p) => [...p, passo]);
    if (passo.etapa !== 'ferramenta' && passo.etapa !== 'sugestao') return;
    // texto escrito antes de chamar uma ferramenta não entra na resposta; a parte fica pronta quando o especialista
    // termina
    const mudanca = passo.etapa === 'ferramenta' ? { texto: '' } : { pronta: true };
    this.partes.update((partes) =>
      partes.map((p) => (p.especialista === passo.especialista && !p.pronta ? { ...p, ...mudanca } : p)),
    );
  }

  /** Apaga um fato da memória do cliente, a pedido dele. Não dá para desfazer. */
  async apagarFato(chave: string): Promise<void> {
    const cliente = this.cliente();
    if (!cliente) return;
    this.erro.set(null);
    try {
      await firstValueFrom(this.http.delete(`/api/clientes/${cliente.id}/memoria/${encodeURIComponent(chave)}`));
      await this.atualizarMemoria();
    } catch {
      this.erro.set('Não deu para apagar o fato. Tente de novo.');
    }
  }

  private async atualizarMemoria(): Promise<void> {
    const cliente = this.cliente();
    if (!cliente) return;
    this.memoria.set(await firstValueFrom(this.http.get<MemoriaDoCliente>(`/api/clientes/${cliente.id}/memoria`)));
  }
}
