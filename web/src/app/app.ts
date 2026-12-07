import { ChangeDetectionStrategy, Component, inject, OnInit } from '@angular/core';
import { AtendimentoService } from './atendimento.service';
import { Conversa } from './conversa/conversa';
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

  ngOnInit(): void {
    this.atendimento.carregarClientes();
  }

  protected iniciar(clienteId: string): void {
    const cliente = this.atendimento.clientes().find((c) => c.id === clienteId);
    if (cliente) this.atendimento.iniciar(cliente);
  }
}
