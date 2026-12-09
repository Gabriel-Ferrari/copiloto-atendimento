import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { argumentos, iniciais, Passo, rotulo, rotulos } from '../modelos';

type Chamada = Extract<Passo, { etapa: 'ferramenta' }> & { resultado?: string; editada?: boolean };
type ItemDaTrilha = Exclude<Passo, { etapa: 'ferramenta' | 'editada' }> | Chamada;

@Component({
  selector: 'app-painel',
  templateUrl: './painel.html',
  styleUrl: './painel.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Painel {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly rotulo = rotulo;
  protected readonly rotulos = rotulos;
  protected readonly iniciais = iniciais;
  /** Chave do fato que espera a confirmação para ser apagado. */
  protected readonly apagando = signal<string | null>(null);

  /** Os passos com cada resultado junto da chamada que o pediu; a correção do atendente troca os dados dela. */
  protected readonly trilha = computed(() => {
    const itens: ItemDaTrilha[] = [];
    for (const passo of this.atendimento.passos()) {
      if (passo.etapa === 'editada') {
        const chamada = itens.find(
          (i): i is Chamada =>
            i.etapa === 'ferramenta' && i.nome === passo.nome && i.resultado === undefined && !i.editada,
        );
        if (chamada) Object.assign(chamada, { args: passo.args, editada: true });
        continue;
      }
      if (passo.etapa === 'resultado') {
        const chamada = itens.find(
          (i): i is Chamada => i.etapa === 'ferramenta' && i.nome === passo.nome && i.resultado === undefined,
        );
        if (chamada) {
          chamada.resultado = passo.texto;
          continue;
        }
      }
      itens.push({ ...passo });
    }
    return itens;
  });

  /** Tokens do atendimento inteiro e o custo pelo preço do Bedrock, quando todos os modelos que responderam têm preço. */
  protected readonly consumo = computed(() => {
    const c = this.atendimento.consumo();
    if (!c) return null;
    const tokens = `${(c.tokens_entrada + c.tokens_saida).toLocaleString('pt-BR')} tokens`;
    if (c.custo_usd === null) return tokens;
    const custo = c.custo_usd.toLocaleString('pt-BR', { maximumSignificantDigits: 2 });
    return `${tokens}, cerca de US$ ${custo} no Bedrock`;
  });

  /** Ação sensível parada na aprovação: chamada sem resultado enquanto há ações pendentes. */
  protected aguardando(item: ItemDaTrilha): boolean {
    return item.etapa === 'ferramenta' && item.resultado === undefined && this.atendimento.pendente()?.tipo === 'acoes';
  }

  protected async apagar(chave: string): Promise<void> {
    await this.atendimento.apagarFato(chave);
    this.apagando.set(null);
  }

  /** "Conta espera Pix": o assunto que só começa com o resultado de outro, na onda seguinte. */
  protected esperas(espera: Record<string, string[]>): string[] {
    return Object.entries(espera).map(([assunto, antes]) => `${rotulo(assunto)} espera ${rotulos(antes)}`);
  }

  protected descrever(args: Record<string, unknown>): string {
    return argumentos(args)
      .map(({ chave, valor }) => `${chave}: ${valor}`)
      .join(', ');
  }
}
