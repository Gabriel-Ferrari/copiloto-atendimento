import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { firstValueFrom, tap } from 'rxjs';

/** O pedaço do Google Identity Services (accounts.google.com/gsi/client) que o app usa. */
interface Gis {
  accounts: {
    id: {
      initialize(opcoes: { client_id: string; callback: (resposta: { credential: string }) => void }): void;
      renderButton(onde: HTMLElement, opcoes: Record<string, string | number>): void;
    };
  };
}

declare global {
  interface Window {
    google?: Gis;
  }
}

export interface Atendente {
  id: string;
  nome: string;
}

/**
 * Login opcional com a conta Google, sem senha própria. Sem ele, o atendente é um visitante: um ID aleatório guardado
 * neste navegador separa os atendimentos dele. O token do Google fica só em memória e vai em cada pedido à API, que
 * confere e tira dele quem é o atendente.
 */
@Injectable({ providedIn: 'root' })
export class LoginService {
  private readonly http = inject(HttpClient);

  /** null: a API roda sem login com o Google. */
  readonly clientId = signal<string | null>(null);
  /** Só com o login do Google; sem ele, o atendente é o visitante deste navegador. */
  readonly token = signal<string | null>(null);
  private readonly visitante = visitanteDoNavegador();
  readonly atendente = signal<Atendente | null>(null);
  readonly aviso = signal<string | null>(null);

  async carregar(): Promise<void> {
    try {
      const { google_client_id } = await firstValueFrom(
        this.http.get<{ google_client_id: string | null }>('/api/login'),
      );
      this.clientId.set(google_client_id);
      await this.identificar();
    } catch {
      this.aviso.set('A API não respondeu. Ela está rodando em http://127.0.0.1:8000?');
    }
  }

  /** Desenha o botão do Google em `onde`. O script do Google só carrega quando alguém pede para entrar. */
  async mostrarBotao(onde: HTMLElement): Promise<void> {
    const clientId = this.clientId();
    if (!clientId) return;
    try {
      const google = await carregarGis();
      google.accounts.id.initialize({ client_id: clientId, callback: ({ credential }) => this.entrar(credential) });
      google.accounts.id.renderButton(onde, { theme: 'outline', size: 'medium', text: 'signin_with', locale: 'pt-BR' });
    } catch {
      this.aviso.set('Não deu para carregar o login do Google. Confira a conexão e tente de novo.');
    }
  }

  /** O que identifica o atendente em cada pedido: o token do Google, se entrou, e sempre o ID do visitante. */
  cabecalhos(): Record<string, string> {
    const token = this.token();
    return { 'x-visitante': this.visitante, ...(token ? { authorization: `Bearer ${token}` } : {}) };
  }

  /** Volta a ser o visitante deste navegador. */
  sair(): Promise<void> {
    this.token.set(null);
    return this.identificar();
  }

  /** A API recusou o token (vence em 1 hora): sai e avisa. */
  expirou(): void {
    if (!this.token()) return;
    this.aviso.set('A sessão do Google expirou e você voltou a ser visitante. Entre de novo para ver os seus atendimentos.');
    this.sair();
  }

  private async entrar(token: string): Promise<void> {
    this.token.set(token);
    this.aviso.set(null);
    await this.identificar();
  }

  private async identificar(): Promise<void> {
    try {
      this.atendente.set(await firstValueFrom(this.http.get<Atendente>('/api/eu')));
    } catch {
      this.token.set(null);
    }
  }
}

/** Identifica o atendente em todo pedido do HttpClient. O SSE usa fetch e põe os cabeçalhos por conta própria. */
export const comToken: HttpInterceptorFn = (pedido, proximo) => {
  const login = inject(LoginService);
  return proximo(pedido.clone({ setHeaders: login.cabecalhos() })).pipe(
    tap({ error: (e) => e instanceof HttpErrorResponse && e.status === 401 && login.expirou() }),
  );
};

let gis: Promise<Gis> | undefined;

function carregarGis(): Promise<Gis> {
  gis ??= new Promise((carregou, falhou) => {
    const script = Object.assign(document.createElement('script'), {
      src: 'https://accounts.google.com/gsi/client',
      async: true,
    });
    script.onload = () => (window.google ? carregou(window.google) : falhou(new Error('GIS sem window.google')));
    script.onerror = () => {
      gis = undefined; // deixa tentar de novo
      script.remove();
      falhou(new Error('GIS não carregou'));
    };
    document.head.append(script);
  });
  return gis;
}

/** Gerado uma vez e guardado no navegador: limpar os dados do site cria um visitante novo, sem os atendimentos. */
function visitanteDoNavegador(): string {
  const chave = 'copiloto.visitante';
  let id = localStorage.getItem(chave);
  if (!id) {
    id = crypto.randomUUID();
    localStorage.setItem(chave, id);
  }
  return id;
}
