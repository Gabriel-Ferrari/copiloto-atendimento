import { HttpClient, provideHttpClient, withInterceptors } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { firstValueFrom } from 'rxjs';
import { comToken, LoginService } from './login.service';

const CHAVE = 'copiloto.visitante';
const VISITANTE = { id: 'visitante-v-1', nome: 'Visitante' };

describe('LoginService', () => {
  let http: HttpTestingController;

  function criar(): LoginService {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(withInterceptors([comToken])), provideHttpClientTesting()],
    });
    http = TestBed.inject(HttpTestingController);
    return TestBed.inject(LoginService);
  }

  beforeEach(() => localStorage.clear());
  afterEach(() => http.verify());

  it('gera o visitante uma vez e o reaproveita no mesmo navegador', () => {
    const primeiro = criar().cabecalhos()['x-visitante'];
    TestBed.resetTestingModule();
    const segundo = criar().cabecalhos()['x-visitante'];

    expect(primeiro).toMatch(/^[0-9a-f-]{36}$/);
    expect(segundo).toBe(primeiro);
    expect(localStorage.getItem(CHAVE)).toBe(primeiro);
  });

  it('sem login, só o visitante; com o token do Google, também o Bearer', () => {
    localStorage.setItem(CHAVE, 'v-1');
    const login = criar();
    expect(login.cabecalhos()).toEqual({ 'x-visitante': 'v-1' });

    login.token.set('token-google');
    expect(login.cabecalhos()).toEqual({
      'x-visitante': 'v-1',
      authorization: 'Bearer token-google',
    });
  });

  it('carrega o client id do Google e quem é o atendente', async () => {
    const login = criar();
    const carregando = login.carregar();

    http.expectOne('/api/login').flush({ google_client_id: 'cliente.apps.googleusercontent.com' });
    await vi.waitFor(() => http.expectOne('/api/eu').flush(VISITANTE));
    await carregando;

    expect(login.clientId()).toBe('cliente.apps.googleusercontent.com');
    expect(login.atendente()).toEqual(VISITANTE);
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
    login.token.set('token-google');

    const pedido = firstValueFrom(TestBed.inject(HttpClient).get('/api/clientes'));
    const enviado = http.expectOne('/api/clientes');
    enviado.flush([]);
    await pedido;

    expect(enviado.request.headers.get('x-visitante')).toBe('v-1');
    expect(enviado.request.headers.get('authorization')).toBe('Bearer token-google');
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
    // sair() pergunta de novo quem é o atendente, agora como visitante
    http.expectOne('/api/eu').flush(VISITANTE);

    expect(login.token()).toBeNull();
    expect(login.aviso()).toContain('A sessão do Google expirou');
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
