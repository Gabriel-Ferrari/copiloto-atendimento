import {
  afterNextRender,
  ChangeDetectionStrategy,
  Component,
  computed,
  ElementRef,
  inject,
  Injector,
  OnInit,
  signal,
  viewChild,
} from '@angular/core';
import { AtendimentoService } from './atendimento.service';
import { Conversa } from './conversa/conversa';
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
  protected readonly iniciais = iniciais;
  private readonly injector = inject(Injector);

  protected readonly criando = signal(false);
  protected readonly segmentos = computed(() => [...new Set(this.atendimento.clientes().map((c) => c.segmento))]);
  private readonly campoNome = viewChild<ElementRef<HTMLInputElement>>('campoNome');

  ngOnInit(): void {
    this.atendimento.carregarClientes();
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
