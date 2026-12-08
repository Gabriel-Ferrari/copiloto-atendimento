import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  ElementRef,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { AtendimentoService } from '../atendimento.service';
import { Decisao } from '../decisao/decisao';
import { rotulo, rotulos } from '../modelos';

@Component({
  selector: 'app-conversa',
  imports: [Decisao],
  templateUrl: './conversa.html',
  styleUrl: './conversa.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Conversa {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly texto = signal('');
  // cada exemplo mostra uma parte do copiloto: assuntos em paralelo, um assunto que espera outro, golpe (com a
  // devolução do Pix para aprovar), contestação que vira memória do cliente e resposta tirada da base com a fonte
  protected readonly exemplos = [
    'Perdi meu cartão, bloqueia ele e me diz qual é o meu limite do Pix à noite.',
    'Mandei um Pix de 1500 pra pessoa errada. Pede a devolução e me diz como fica meu saldo depois.',
    'Caí num golpe da falsa central e fiz um Pix de 1500 reais.',
    'Apareceu uma compra de 899,90 no meu cartão de crédito que eu não fiz.',
    'Quanto custa a segunda via do cartão?',
  ];
  /** O que o copiloto está fazendo agora, a partir do último passo que chegou. */
  protected readonly etapaAtual = computed(() => {
    if (this.atendimento.partes().some((p) => !p.pronta && p.texto)) return 'Copiloto: escrevendo…';
    const ultimo = this.atendimento.passos().at(-1);
    switch (ultimo?.etapa) {
      case 'triagem':
        return `Copiloto: encaminhado para ${rotulos(ultimo.destinos)}…`;
      case 'ferramenta':
        return `Copiloto: ${rotulo(ultimo.nome)}…`;
      case 'resultado':
        return 'Copiloto: analisando o que encontrou…';
      case 'editada':
        return 'Copiloto: executando com os dados corrigidos…';
      case 'sugestao': {
        // em paralelo: quantas partes já ficaram prontas
        const total = this.atendimento.destinos().length;
        const prontas = this.atendimento.partes().filter((p) => p.pronta).length;
        return prontas < total ? `Copiloto: ${prontas} de ${total} partes prontas…` : 'Copiloto: finalizando…';
      }
      default:
        return 'Copiloto: lendo a mensagem…';
    }
  });
  private readonly lista = viewChild<ElementRef<HTMLElement>>('lista');

  constructor() {
    effect(() => {
      // rola para o fim quando chega mensagem, passo, texto do rascunho ou decisão pendente
      this.atendimento.mensagens();
      this.atendimento.passos();
      this.atendimento.rascunhoAoVivo();
      this.atendimento.pendente();
      const lista = this.lista()?.nativeElement;
      queueMicrotask(() => lista?.scrollTo({ top: lista.scrollHeight, behavior: 'smooth' }));
    });
  }

  protected enviar(): void {
    const texto = this.texto().trim();
    if (!texto || !this.atendimento.podeEnviar()) return;
    this.texto.set('');
    this.atendimento.enviar(texto);
  }

  protected aoTeclar(evento: KeyboardEvent): void {
    if (evento.key === 'Enter' && !evento.shiftKey) {
      evento.preventDefault();
      this.enviar();
    }
  }
}
