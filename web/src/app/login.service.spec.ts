import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { firstValueFrom } from 'rxjs';
import { comToken, LoginService } from './login.service';

const CHAVE = 'copiloto.visitante';
const VISITANTE = { id: 'visitante-v-1', nome: 'Visitante' };
const COGNITO = { dominio: 'https://copiloto.auth.us-east-2.amazoncognito.com', client_id: 'app-do-front' };
const MARIA = { id: 'google-1098', nome: 'Maria' };

async function sha256base64url(texto: string): Promise<string> {
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(texto)));
  return btoa(String.fromCharCode(...bytes)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

describe('LoginService', () => {
  let http: HttpTestingController;

  function criar(): LoginService {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(withInterceptors([comToken])), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
    return TestBed.inject(LoginService);
  }

  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    history.replaceState(null, '', '/');
  });
  afterEach(() => {
    http.verify();
    vi.unstubAllGlobals();
  });

  /** O login carregado com o Cognito, como na volta do Google se a URL trouxer o código. */
  async function carregado(login: LoginService, eu = VISITANTE): Promise<void> {
    const carregando = login.carregar();
    http.expectOne('/api/login').flush({ cognito: COGNITO });
    await vi.waitFor(() => http.expectOne('/api/eu').flush(eu));
    await carregando;
  }

  it('gera o visitante uma vez e o reaproveita no mesmo navegador', () => {
    const primeiro = criar().cabecalhos()['x-visitante'];
    TestBed.resetTestingModule();
    const segundo = criar().cabecalhos()['x-visitante'];

    expect(primeiro).toMatch(/^[0-9a-f-]{36}$/);
    expect(segundo).toBe(primeiro);
    expect(localStorage.getItem(CHAVE)).toBe(primeiro);
  });

  it('sem login, só o visitante; com o token, também o Bearer', () => {
    localStorage.setItem(CHAVE, 'v-1');
    const login = criar();
    expect(login.cabecalhos()).toEqual({ 'x-visitante': 'v-1' });

    login.token.set('token-cognito');
    expect(login.cabecalhos()).toEqual({
      'x-visitante': 'v-1',
      authorization: 'Bearer token-cognito',
    });
  });

  it('carrega o Cognito e quem é o atendente; sem ele, não há como entrar', async () => {
    const login = criar();
    await carregado(login);
    expect(login.disponivel()).toBe(true);
    expect(login.atendente()).toEqual(VISITANTE);

    TestBed.resetTestingModule();
    const semLogin = criar();
    const carregando = semLogin.carregar();
    http.expectOne('/api/login').flush({ cognito: null });
    await vi.waitFor(() => http.expectOne('/api/eu').flush(VISITANTE));
    await carregando;
    expect(semLogin.disponivel()).toBe(false);
  });

  it('entrar vai ao Cognito, direto para o Google, com o desafio do PKCE', async () => {
    const login = criar();
    await carregado(login);
    const ir = vi.fn();
    login.ir = ir;

    await login.entrar();

    const url = new URL(ir.mock.calls[0][0]);
    const ida = JSON.parse(sessionStorage.getItem('copiloto.login')!);
    expect(url.origin + url.pathname).toBe(`${COGNITO.dominio}/oauth2/authorize`);
    expect(Object.fromEntries(url.searchParams)).toEqual({
      response_type: 'code',
      client_id: 'app-do-front',
      redirect_uri: `${location.origin}/`,
      scope: 'openid email profile',
      identity_provider: 'Google',
      state: ida.estado,
      code_challenge: await sha256base64url(ida.verificador),
      code_challenge_method: 'S256',
    });
    expect(ida.verificador).toMatch(/^[A-Za-z0-9_-]{43}$/);
  });

  it('na volta, troca o código pelo token, limpa a URL e entra', async () => {
    sessionStorage.setItem('copiloto.login', JSON.stringify({ estado: 'e-1', verificador: 'v'.repeat(43) }));
    history.replaceState(null, '', '/?code=c-1&state=e-1');
    const token = vi.fn(async () => new Response(JSON.stringify({ id_token: 'token-cognito' })));
    vi.stubGlobal('fetch', token);
    const login = criar();

    const carregando = login.carregar();
    http.expectOne('/api/login').flush({ cognito: COGNITO });
    const eu = await vi.waitFor(() => http.expectOne('/api/eu'));
    eu.flush(MARIA);
    await carregando;

    const [url, pedido] = token.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`${COGNITO.dominio}/oauth2/token`);
    expect(Object.fromEntries(pedido.body as URLSearchParams)).toEqual({
      grant_type: 'authorization_code',
      client_id: 'app-do-front',
      code: 'c-1',
      redirect_uri: `${location.origin}/`,
      code_verifier: 'v'.repeat(43),
    });
    expect(eu.request.headers.get('authorization')).toBe('Bearer token-cognito');
    expect(login.atendente()).toEqual(MARIA);
    expect(location.search).toBe(''); // o código vale uma vez: sai da barra
    expect(sessionStorage.getItem('copiloto.login')).toBeNull();
  });

  it('volta com outro state não troca o código', async () => {
    sessionStorage.setItem('copiloto.login', JSON.stringify({ estado: 'e-1', verificador: 'v'.repeat(43) }));
    history.replaceState(null, '', '/?code=c-1&state=forjado');
    const token = vi.fn();
    vi.stubGlobal('fetch', token);
    const login = criar();

    await carregado(login);

    expect(token).not.toHaveBeenCalled();
    expect(login.token()).toBeNull();
    expect(login.aviso()).toContain('Não deu para entrar');
  });

  it('sair também sai do Cognito', async () => {
    const login = criar();
    await carregado(login);
    const ir = vi.fn();
    login.ir = ir;
    login.token.set('token-cognito');

    login.sair();

    expect(login.token()).toBeNull();
    const url = new URL(ir.mock.calls[0][0]);
    expect(url.origin + url.pathname).toBe(`${COGNITO.dominio}/logout`);
    expect(url.searchParams.get('logout_uri')).toBe(`${location.origin}/`);
  });

  it('API fora do ar vira aviso, não erro na tela', async () => {
    const login = criar();
    const carregando = login.carregar();

    http.expectOne('/api/login').error(new ProgressEvent('error'));
    await carregando;

    expect(login.aviso()).toContain('A API não respondeu');
  });

  it('o interceptor põe os cabeçalhos em todo pedido do HttpClient', async () => {
    localStorage.setItem(CHAVE, 'v-1');
    const login = criar();
    login.token.set('token-cognito');

    const pedido = firstValueFrom(TestBed.inject(HttpClient).get('/api/clientes'));
    const enviado = http.expectOne('/api/clientes');
    enviado.flush([]);
    await pedido;

    expect(enviado.request.headers.get('x-visitante')).toBe('v-1');
    expect(enviado.request.headers.get('authorization')).toBe('Bearer token-cognito');
  });

  it('401 com token vencido volta a visitante e avisa', async () => {
    const login = criar();
    login.token.set('token-vencido');

    const pedido = firstValueFrom(TestBed.inject(HttpClient).get('/api/clientes')).catch(
      () => null,
    );
    http
      .expectOne('/api/clientes')
      .flush({ detail: 'Token vencido.' }, { status: 401, statusText: 'Unauthorized' });
    await pedido;
    // pergunta de novo quem é o atendente, agora como visitante
    http.expectOne('/api/eu').flush(VISITANTE);

    expect(login.token()).toBeNull();
    expect(login.aviso()).toContain('A sessão expirou');
  });

  it('401 de visitante não mostra aviso de sessão', async () => {
    const login = criar();

    const pedido = firstValueFrom(TestBed.inject(HttpClient).get('/api/clientes')).catch(
      () => null,
    );
    http.expectOne('/api/clientes').flush({}, { status: 401, statusText: 'Unauthorized' });
    await pedido;

    expect(login.aviso()).toBeNull();
  });
});
