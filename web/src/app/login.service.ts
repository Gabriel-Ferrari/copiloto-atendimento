import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { firstValueFrom, tap } from 'rxjs';

/** O pedaço do Google Identity Services (accounts.google.com/gsi/client) que o app usa. */
interface Gis {
  accounts: {
    id: {
      initialize(opcoes: {
        client_id: string;
        callback: (resposta: { credential: string }) => void;
        auto_select?: boolean;
      }): void;
      renderButton(onde: HTMLElement, opcoes: Record<string, string | number>): void;
      prompt(): void;
      disableAutoSelect(): void;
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
 * Entrar com a conta Google, sem senha própria. O token do Google fica só em memória e vai em cada pedido à API,
 * que confere e tira dele quem é o atendente. Sem GOOGLE_CLIENT_ID na API, todos entram como o atendente demo.
 */
@Injectable({ providedIn: 'root' })
export class LoginService {
  private readonly http = inject(HttpClient);

  /** undefined enquanto pergunta à API; null quando ela roda sem login. */
  readonly clientId = signal<string | null | undefined>(undefined);
  readonly token = signal<string | null>(null);
  readonly atendente = signal<Atendente | null>(null);
  readonly aviso = signal<string | null>(null);

  async carregar(): Promise<void> {
    try {
      const { google_client_id } = await firstValueFrom(
        this.http.get<{ google_client_id: string | null }>('/api/login'),
      );
      this.clientId.set(google_client_id);
      if (!google_client_id) await this.identificar();
    } catch {
      this.aviso.set('A API não respondeu. Ela está rodando em http://127.0.0.1:8000?');
    }
  }

  /** Mostra o botão do Google. Quem já entrou antes neste navegador volta sem clicar (auto_select). */
  async mostrarBotao(onde: HTMLElement): Promise<void> {
    const clientId = this.clientId();
    if (!clientId) return;
    try {
      const google = await carregarGis();
      google.accounts.id.initialize({
        client_id: clientId,
        callback: ({ credential }) => this.entrar(credential),
        auto_select: true,
      });
      google.accounts.id.renderButton(onde, { theme: 'outline', size: 'large', text: 'signin_with', locale: 'pt-BR' });
      google.accounts.id.prompt();
    } catch {
      this.aviso.set('Não deu para carregar o login do Google. Confira a conexão e recarregue a página.');
    }
  }

  sair(): void {
    window.google?.accounts.id.disableAutoSelect();
    this.token.set(null);
    this.atendente.set(null);
  }

  /** A API recusou o token (venceu em 1 hora ou é inválido): volta para o botão, sem perder o atendimento aberto. */
  expirou(): void {
    if (!this.clientId()) return;
    this.token.set(null);
    this.atendente.set(null);
    this.aviso.set('A sessão expirou. Entre de novo para continuar.');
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

/** Manda o token em todo pedido do HttpClient. O SSE usa fetch e põe o cabeçalho por conta própria. */
export const comToken: HttpInterceptorFn = (pedido, proximo) => {
  const login = inject(LoginService);
  const token = login.token();
  const autenticado = token ? pedido.clone({ setHeaders: { Authorization: `Bearer ${token}` } }) : pedido;
  return proximo(autenticado).pipe(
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
