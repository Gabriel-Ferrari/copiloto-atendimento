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
  /** Cliente criado com o nome em edição. */
  protected readonly editando = signal<string | null>(null);
  /** Cliente criado que espera a confirmação para ser excluído. */
  protected readonly excluindo = signal<string | null>(null);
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

  protected abrirEdicao(id: string): void {
    this.excluindo.set(null);
    this.editando.set(id);
    this.focar(`nome-${id}`);
  }

  protected fecharEdicao(id: string): void {
    this.editando.set(null);
    this.focar(`editar-${id}`);
  }

  protected async renomear(evento: SubmitEvent, id: string): Promise<void> {
    evento.preventDefault();
    const nome = String(new FormData(evento.target as HTMLFormElement).get('nome')).trim();
    if (await this.atendimento.renomearCliente(id, nome)) this.fecharEdicao(id);
  }

  protected pedirExclusao(id: string): void {
    this.editando.set(null);
    this.excluindo.set(id);
    this.focar(`manter-${id}`);
  }

  protected cancelarExclusao(id: string): void {
    this.excluindo.set(null);
    this.focar(`excluir-${id}`);
  }

  protected async excluir(id: string): Promise<void> {
    if (!(await this.atendimento.excluirCliente(id))) return;
    this.excluindo.set(null);
    this.focar('novo-cliente');
  }

  /** O botão ou campo some e outro entra no lugar: o foco vai para o novo, depois que a tela atualiza. */
  private focar(id: string): void {
    afterNextRender(() => document.getElementById(id)?.focus(), { injector: this.injector });
  }
}
