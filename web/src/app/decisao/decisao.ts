import { ChangeDetectionStrategy, Component, computed, inject, linkedSignal, signal } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { argumentos, rotulo } from '../modelos';

const citacoes = (texto: string) => Array.from(texto.matchAll(/\[([^\]]+)\]/g), (m) => m[1]);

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
  protected readonly motivoDaRecusa = signal('');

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

  protected decidir(tipo: 'approve' | 'reject'): void {
    const quantidade = this.acoes()?.acoes.length ?? 0;
    const motivo = this.motivoDaRecusa().trim() || 'O atendente recusou a ação.';
    this.atendimento.decidirAcoes(
      Array.from({ length: quantidade }, () => (tipo === 'approve' ? { type: tipo } : { type: tipo, message: motivo })),
    );
    this.motivoDaRecusa.set('');
  }
}
