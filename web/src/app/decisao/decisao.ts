import { ChangeDetectionStrategy, Component, computed, inject, linkedSignal } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { argumentos, emTexto, rotulo, rotulos } from '../modelos';

const citacoes = (texto: string) => Array.from(texto.matchAll(/\[([^\]]+)\]/g), (m) => m[1]);

type Escolha = 'approve' | 'reject';

/** O que espera o atendente, dentro da conversa: aprovar ações sensíveis ou revisar o rascunho da resposta. */
@Component({
  selector: 'app-decisao',
  templateUrl: './decisao.html',
  styleUrl: './decisao.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Decisao {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly rotulo = rotulo;
  protected readonly rotulos = rotulos;
  protected readonly argumentos = argumentos;
  /** O que o sistema do banco tem sobre a ação; o texto padrão do middleware (nome e argumentos crus) não entra. */
  protected descricaoDoBanco(descricao: string | undefined): string {
    return descricao && !descricao.startsWith('Ação pede aprovação') ? descricao : '';
  }

  protected readonly revisao = computed(() => {
    const p = this.atendimento.pendente();
    return p?.tipo === 'revisao' ? p : null;
  });
  protected readonly acoes = computed(() => {
    const p = this.atendimento.pendente();
    return p?.tipo === 'acoes' ? p : null;
  });
  /** Começa com a sugestão do copiloto e volta para ela a cada nova sugestão. */
  protected readonly rascunho = linkedSignal(() => this.revisao()?.sugestao ?? '');
  protected readonly editado = computed(() => this.rascunho().trim() !== (this.revisao()?.sugestao ?? '').trim());
  /** Fontes citadas entre colchetes, do jeito que a base de conhecimento devolve. */
  protected readonly fontes = computed(() => [...new Set(citacoes(this.rascunho()))]);
  /** As que a API apontou nos alertas: citadas sem terem vindo da base. */
  protected readonly semBase = computed(() => new Set((this.revisao()?.alertas ?? []).flatMap(citacoes)));
  /** Uma escolha e um motivo por ação; recomeçam vazios a cada novo pedido do copiloto. */
  protected readonly escolhas = linkedSignal<(Escolha | null)[]>(() => (this.acoes()?.acoes ?? []).map(() => null));
  protected readonly motivos = linkedSignal<string[]>(() => (this.acoes()?.acoes ?? []).map(() => ''));
  protected readonly faltam = computed(() => this.escolhas().filter((e) => e === null).length);
  /** Dados da ação em edição, em texto; null enquanto o atendente não abre a correção. */
  protected readonly edicoes = linkedSignal<(Record<string, string> | null)[]>(() =>
    (this.acoes()?.acoes ?? []).map(() => null),
  );
  /** Só os campos que mudaram de verdade: sem mudança, a decisão continua sendo aprovar. */
  protected readonly correcoes = computed(() =>
    this.edicoes().map((edicao, i) => {
      const original = this.acoes()?.acoes[i]?.args ?? {};
      return Object.fromEntries(
        Object.entries(edicao ?? {})
          .map(([chave, valor]) => [chave, valor.trim()])
          .filter(([chave, valor]) => valor !== emTexto(original[chave])),
      );
    }),
  );
  /** Campo apagado na correção: a API recusaria, então a aprovação espera. */
  protected readonly incompletas = computed(() =>
    this.edicoes().map((edicao) => Object.values(edicao ?? {}).some((valor) => !valor.trim())),
  );
  protected readonly bloqueada = computed(() =>
    this.escolhas().some((e, i) => e === 'approve' && this.incompletas()[i]),
  );

  protected enviarResposta(): void {
    const texto = this.rascunho().trim();
    if (!texto || this.atendimento.ocupado()) return;
    if (this.editado()) this.atendimento.revisar('editar', texto);
    else this.atendimento.revisar('aprovar');
  }

  protected aoTeclar(evento: KeyboardEvent): void {
    if (evento.key === 'Enter' && (evento.ctrlKey || evento.metaKey)) {
      evento.preventDefault();
      this.enviarResposta();
    }
  }

  protected escolher(indice: number, escolha: Escolha): void {
    this.escolhas.update((todas) => todas.map((e, i) => (i === indice ? escolha : e)));
  }

  protected corrigido(indice: number): boolean {
    return Object.keys(this.correcoes()[indice] ?? {}).length > 0;
  }

  /** Abre ou fecha a correção; com várias ações, corrigir já marca a ação como aprovada. */
  protected corrigir(indice: number): void {
    const args = this.acoes()?.acoes[indice]?.args ?? {};
    const abrir = !this.edicoes()[indice];
    const texto = Object.fromEntries(Object.entries(args).map(([chave, valor]) => [chave, emTexto(valor)]));
    this.edicoes.update((todas) => todas.map((e, i) => (i === indice ? (abrir ? texto : null) : e)));
    if (abrir && (this.acoes()?.acoes.length ?? 0) > 1) this.escolher(indice, 'approve');
  }

  protected campos(edicao: Record<string, string>): { chave: string; valor: string }[] {
    return Object.entries(edicao).map(([chave, valor]) => ({ chave, valor }));
  }

  protected mudarCampo(indice: number, chave: string, valor: string): void {
    this.edicoes.update((todas) => todas.map((e, i) => (i === indice && e ? { ...e, [chave]: valor } : e)));
  }

  protected mudarMotivo(indice: number, texto: string): void {
    this.motivos.update((todos) => todos.map((m, i) => (i === indice ? texto : m)));
  }

  /** Com uma ação só, o botão já decide e envia. */
  protected decidirUnica(escolha: Escolha): void {
    this.confirmar([escolha]);
  }

  /** Uma decisão por ação, na mesma ordem: o HumanInTheLoopMiddleware casa decisão e ação pela posição. */
  protected confirmar(escolhas = this.escolhas()): void {
    if (this.atendimento.ocupado() || escolhas.some((e) => e === null)) return;
    if (escolhas.some((e, i) => e === 'approve' && this.incompletas()[i])) return;
    this.atendimento.decidirAcoes(
      escolhas.map((type, i) => {
        if (type === 'reject') return { type, message: this.motivos()[i]?.trim() || 'O atendente recusou a ação.' };
        return this.corrigido(i) ? { type: 'edit', args: this.correcoes()[i] } : { type: 'approve' };
      }),
    );
  }
}
