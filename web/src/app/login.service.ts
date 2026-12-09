import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { computed, inject, Injectable, signal } from '@angular/core';
import { firstValueFrom, tap } from 'rxjs';

export interface Atendente {
  id: string;
  nome: string;
}

/** O que o front precisa para levar o atendente à página de login do Cognito. Nenhum dos dois é segredo. */
export interface Cognito {
  dominio: string;
  client_id: string;
}

/** O que fica no navegador entre a ida ao Cognito e a volta: confere a volta e prova que o pedido saiu daqui. */
interface Ida {
  estado: string;
  verificador: string;
}

const IDA = 'copiloto.login';

/**
 * Login opcional com a conta Google, pelo Cognito (o Google federado), sem senha própria. Sem ele, o atendente é um
 * visitante: um ID aleatório guardado neste navegador separa os atendimentos dele.
 *
 * Entrar sai do app: o Cognito leva ao Google e volta com um código, que o front troca pelos tokens (authorization
 * code com PKCE, sem segredo no front). O de identidade fica só em memória e vai em cada pedido à API, que confere e
 * tira dele quem é o atendente.
 */
@Injectable({ providedIn: 'root' })
export class LoginService {
  private readonly http = inject(HttpClient);

  /** null: a API roda sem login. */
  readonly cognito = signal<Cognito | null>(null);
  readonly disponivel = computed(() => this.cognito() !== null);
  /** Só com o login; sem ele, o atendente é o visitante deste navegador. */
  readonly token = signal<string | null>(null);
  private readonly visitante = visitanteDoNavegador();
  readonly atendente = signal<Atendente | null>(null);
  readonly aviso = signal<string | null>(null);

  /** Sai do app para outro endereço (o Cognito). Separado para os testes. */
  ir = (url: string): void => location.assign(url);

  async carregar(): Promise<void> {
    try {
      const { cognito } = await firstValueFrom(this.http.get<{ cognito: Cognito | null }>('/api/login'));
      this.cognito.set(cognito);
    } catch {
      this.aviso.set('A API não respondeu. Ela está rodando em http://127.0.0.1:8000?');
      return;
    }
    await this.voltarDoCognito();
    await this.identificar();
  }

  /** Vai ao login do Cognito, que manda direto ao Google. */
  async entrar(): Promise<void> {
    const cognito = this.cognito();
    if (!cognito) return;
    const ida: Ida = { estado: crypto.randomUUID(), verificador: aleatorio() };
    sessionStorage.setItem(IDA, JSON.stringify(ida));
    const parametros = new URLSearchParams({
      response_type: 'code',
      client_id: cognito.client_id,
      redirect_uri: retorno(),
      scope: 'openid email profile',
      identity_provider: 'Google',
      state: ida.estado,
      code_challenge: await desafio(ida.verificador),
      code_challenge_method: 'S256',
    });
    this.ir(`${cognito.dominio}/oauth2/authorize?${parametros}`);
  }

  /** O que identifica o atendente em cada pedido: o token, se entrou, e sempre o ID do visitante. */
  cabecalhos(): Record<string, string> {
    const token = this.token();
    return { 'x-visitante': this.visitante, ...(token ? { authorization: `Bearer ${token}` } : {}) };
  }

  /** Sai também do Cognito: sem isso, o próximo "Entrar" voltaria com a mesma conta, sem perguntar. */
  sair(): void {
    const cognito = this.cognito();
    this.token.set(null);
    if (cognito) {
      const parametros = new URLSearchParams({ client_id: cognito.client_id, logout_uri: retorno() });
      this.ir(`${cognito.dominio}/logout?${parametros}`);
    }
  }

  /** A API recusou o token (vence em 1 hora): volta a ser visitante e avisa. */
  expirou(): void {
    if (!this.token()) return;
    this.token.set(null);
    this.aviso.set('A sessão expirou e você voltou a ser visitante. Entre de novo para ver os seus atendimentos.');
    this.identificar();
  }

  /** Na volta do Cognito, a URL traz o código (ou o erro): troca pelos tokens e limpa a URL. */
  private async voltarDoCognito(): Promise<void> {
    const url = new URL(location.href);
    const [codigo, estado, erro] = ['code', 'state', 'error'].map((p) => url.searchParams.get(p));
    const cognito = this.cognito();
    if (!cognito || !estado || (!codigo && !erro)) return;
    const ida = lerIda();
    sessionStorage.removeItem(IDA);
    history.replaceState(history.state, '', url.pathname); // o código só vale uma vez: não fica na barra nem no histórico
    if (erro || !codigo || !ida || ida.estado !== estado) {
      this.aviso.set('Não deu para entrar com o Google. Tente de novo.');
      return;
    }
    try {
      // fetch, não HttpClient: o interceptor poria os cabeçalhos da API num pedido ao Cognito
      const resposta = await fetch(`${cognito.dominio}/oauth2/token`, {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
          grant_type: 'authorization_code',
          client_id: cognito.client_id,
          code: codigo,
          redirect_uri: retorno(),
          code_verifier: ida.verificador,
        }),
      });
      if (!resposta.ok) throw new Error(`Cognito respondeu ${resposta.status}`);
      const { id_token } = (await resposta.json()) as { id_token: string };
      this.token.set(id_token);
      this.aviso.set(null);
    } catch {
      this.aviso.set('Não deu para entrar com o Google. Tente de novo.');
    }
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

/** Para onde o Cognito volta: a raiz deste site, igual às URLs cadastradas no app do Cognito. */
function retorno(): string {
  return `${location.origin}/`;
}

function lerIda(): Ida | null {
  try {
    return JSON.parse(sessionStorage.getItem(IDA) ?? 'null') as Ida | null;
  } catch {
    return null;
  }
}

/** 32 bytes aleatórios em base64url: o verificador do PKCE (43 caracteres). */
function aleatorio(): string {
  return base64url(crypto.getRandomValues(new Uint8Array(32)));
}

/** O desafio do PKCE: o SHA-256 do verificador, em base64url. */
async function desafio(verificador: string): Promise<string> {
  return base64url(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verificador))));
}

function base64url(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '');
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
