import { ChangeDetectionStrategy, Component, computed, inject, linkedSignal, signal } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { rotulo } from '../modelos';

@Component({
  selector: 'app-painel',
  templateUrl: './painel.html',
  styleUrl: './painel.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Painel {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly rotulo = rotulo;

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
  protected readonly motivoDaRecusa = signal('');

  protected enviarResposta(): void {
    const texto = this.rascunho().trim();
    if (!texto) return;
    if (this.editado()) this.atendimento.revisar('editar', texto);
    else this.atendimento.revisar('aprovar');
  }

  protected decidir(tipo: 'approve' | 'reject'): void {
    const quantidade = this.acoes()?.acoes.length ?? 0;
    const motivo = this.motivoDaRecusa().trim() || 'O atendente recusou a ação.';
    this.atendimento.decidirAcoes(
      Array.from({ length: quantidade }, () => (tipo === 'approve' ? { type: tipo } : { type: tipo, message: motivo })),
    );
    this.motivoDaRecusa.set('');
  }

  protected argumentos(args: Record<string, unknown>): string {
    return Object.entries(args)
      .map(([chave, valor]) => `${chave}: ${typeof valor === 'string' ? valor : JSON.stringify(valor)}`)
      .join(' · ');
  }
}
