import { ChangeDetectionStrategy, Component, computed, inject, linkedSignal } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { argumentos, rotulo, rotulos } from '../modelos';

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
    this.atendimento.decidirAcoes(
      escolhas.map((type, i) =>
        type === 'approve'
          ? { type: 'approve' }
          : { type: 'reject', message: this.motivos()[i]?.trim() || 'O atendente recusou a ação.' },
      ),
    );
  }
}
