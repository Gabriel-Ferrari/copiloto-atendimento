import { ChangeDetectionStrategy, Component, effect, ElementRef, inject, signal, viewChild } from '@angular/core';
import { AtendimentoService } from '../atendimento.service';

@Component({
  selector: 'app-conversa',
  templateUrl: './conversa.html',
  styleUrl: './conversa.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class Conversa {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly texto = signal('');
  protected readonly exemplos = [
    'Apareceu uma compra de 899,90 no meu cartão de crédito que eu não fiz.',
    'Caí num golpe da falsa central e fiz um Pix de 1500 reais.',
    'Quanto custa a segunda via do cartão?',
    'Qual é a taxa Selic hoje?',
  ];
  private readonly lista = viewChild<ElementRef<HTMLElement>>('lista');

  constructor() {
    effect(() => {
      this.atendimento.mensagens(); // rola para a última mensagem quando chega uma nova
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
