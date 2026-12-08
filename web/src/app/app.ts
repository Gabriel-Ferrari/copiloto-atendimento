import { ChangeDetectionStrategy, Component, inject, OnInit } from '@angular/core';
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

  ngOnInit(): void {
    this.atendimento.carregarClientes();
  }
}
