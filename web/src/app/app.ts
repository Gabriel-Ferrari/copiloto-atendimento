import {
  afterNextRender,
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  ElementRef,
  inject,
  Injector,
  OnInit,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { AtendimentoService } from './atendimento.service';
import { Conversa } from './conversa/conversa';
import { LoginService } from './login.service';
import { iniciais } from './modelos';
import { Painel } from './painel/painel';

@Component({
  selector: 'app-root',
  imports: [Conversa, Painel],
  templateUrl: './app.html',
  styleUrl: './app.css',
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class App implements OnInit {
  protected readonly atendimento = inject(AtendimentoService);
  protected readonly login = inject(LoginService);
  protected readonly iniciais = iniciais;
  private readonly injector = inject(Injector);

  protected readonly criando = signal(false);
  /** Painel do "Entrar" aberto, com o botão do Google. */
  protected readonly entrando = signal(false);
  private readonly atendenteId = computed(() => this.login.atendente()?.id);
  protected readonly segmentos = computed(() => [...new Set(this.atendimento.clientes().map((c) => c.segmento))]);
  private readonly campoNome = viewChild<ElementRef<HTMLInputElement>>('campoNome');
  private readonly botaoGoogle = viewChild<ElementRef<HTMLElement>>('botaoGoogle');

  constructor() {
    // a tela de entrada apareceu: o Google desenha o botão nela
    effect(() => {
      const onde = this.botaoGoogle()?.nativeElement;
      if (onde) untracked(() => this.login.mostrarBotao(onde));
    });
    // trocou de atendente (visitante, Google ou de volta ao visitante): o atendimento aberto era do anterior
    effect(() => {
      if (!this.atendenteId()) return;
      untracked(() => {
        this.entrando.set(false);
        this.atendimento.novo();
        this.atendimento.carregarClientes();
      });
    });
  }

  ngOnInit(): void {
    this.login.carregar();
  }

  protected abrirFormulario(): void {
    this.criando.set(true);
    afterNextRender(() => this.campoNome()?.nativeElement.focus(), { injector: this.injector });
  }

  /** O navegador já validou os campos (required, pattern): o submit só chega aqui com eles certos. */
  protected async criar(evento: SubmitEvent): Promise<void> {
    evento.preventDefault();
    const dados = new FormData(evento.target as HTMLFormElement);
    const criou = await this.atendimento.criarCliente(String(dados.get('nome')).trim(), String(dados.get('segmento')));
    if (criou) this.criando.set(false);
  }
}
