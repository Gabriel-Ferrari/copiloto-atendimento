import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { AtendimentoService } from '../atendimento.service';
import { AcaoPendente, Pendencia } from '../modelos';
import { Decisao } from './decisao';

const BLOQUEIO: AcaoPendente = {
  nome: 'bloquear_cartao',
  args: { final_cartao: '4821', motivo: 'roubo' },
  descricao: 'Ação pede aprovação: bloquear_cartao',
};
const MED: AcaoPendente = {
  nome: 'solicitar_devolucao_med',
  args: { transacao_id: 'p-2001' },
  descricao: '',
};

describe('Decisao', () => {
  let fixture: ComponentFixture<Decisao>;
  const atendimento = {
    pendente: signal<Pendencia | null>(null),
    ocupado: signal(false),
    revisar: vi.fn(),
    decidirAcoes: vi.fn(),
  };

  function mostrar(pendencia: Pendencia): void {
    atendimento.pendente.set(pendencia);
    fixture.detectChanges();
  }

  const tela = (): HTMLElement => fixture.nativeElement;

  function botao(texto: string): HTMLButtonElement {
    const achado = [...tela().querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === texto,
    );
    if (!achado) throw new Error(`sem o botão "${texto}"`);
    return achado;
  }

  function clicar(texto: string): void {
    botao(texto).click();
    fixture.detectChanges();
  }

  function digitar(seletor: string, valor: string): void {
    const campo = tela().querySelector<HTMLInputElement | HTMLTextAreaElement>(seletor)!;
    campo.value = valor;
    campo.dispatchEvent(new Event('input'));
    fixture.detectChanges();
  }

  beforeEach(() => {
    atendimento.pendente.set(null);
    atendimento.ocupado.set(false);
    atendimento.revisar.mockClear();
    atendimento.decidirAcoes.mockClear();
    TestBed.configureTestingModule({
      providers: [{ provide: AtendimentoService, useValue: atendimento }],
    });
    fixture = TestBed.createComponent(Decisao);
    fixture.detectChanges();
  });

  describe('revisão do rascunho', () => {
    const revisao = (sugestao: string, alertas: string[] = []): Pendencia => ({
      tipo: 'revisao',
      sugestao,
      destinos: ['pix', 'cartoes'],
      triagem_por: 'modelo',
      motivo: '',
      alertas,
    });

    it('sem edição, aprova a sugestão do copiloto', () => {
      mostrar(revisao('Bruno, seu saldo é R$ 48.210,00.'));

      expect(tela().textContent).toContain('Pix e Cartões');
      clicar('Aprovar e enviar');

      expect(atendimento.revisar).toHaveBeenCalledWith('aprovar');
    });

    it('editado, manda o texto do atendente', () => {
      mostrar(revisao('Bruno, seu saldo é R$ 48.210,00.'));

      digitar('textarea', '  Bruno, seu saldo disponível é R$ 48.210,00.  ');
      clicar('Enviar editada');

      expect(atendimento.revisar).toHaveBeenCalledWith(
        'editar',
        'Bruno, seu saldo disponível é R$ 48.210,00.',
      );
    });

    it('Ctrl+Enter envia', () => {
      mostrar(revisao('Bruno, tudo certo.'));

      tela()
        .querySelector('textarea')!
        .dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true }));

      expect(atendimento.revisar).toHaveBeenCalledWith('aprovar');
    });

    it('rascunho vazio não envia', () => {
      mostrar(revisao('Bruno, tudo certo.'));

      digitar('textarea', '   ');

      expect(botao('Enviar editada').disabled).toBe(true);
    });

    it('marca a fonte citada que não veio da base', () => {
      mostrar(
        revisao('Bruno, o prazo é de 7 dias [Norma MED, item 3] [Tarifas 2026].', [
          'Fonte citada que não veio da base: [Tarifas 2026]',
        ]),
      );

      const [norma, tarifas] = [...tela().querySelectorAll('.fonte')];
      expect([norma.textContent?.trim(), norma.classList.contains('sem-base')]).toEqual([
        'Norma MED, item 3',
        false,
      ]);
      expect(tarifas.textContent).toContain('Tarifas 2026');
      expect(tarifas.textContent).toContain('(não veio da base)'); // o leitor de tela também ouve o aviso
      expect(tarifas.classList.contains('sem-base')).toBe(true);
      expect(tela().querySelector('[role=alert]')?.textContent).toContain(
        'Confira antes de enviar.',
      );
    });
  });

  describe('uma ação', () => {
    it('mostra os dados com os rótulos e aprova', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO] });

      expect(tela().querySelector('h3')?.textContent).toContain(
        'O copiloto quer executar uma ação',
      );
      expect(tela().querySelector('dl')?.textContent).toContain('Cartão final');
      expect(tela().querySelector('.descricao')).toBeNull(); // o texto padrão do middleware não aparece
      clicar('Aprovar e executar');

      expect(atendimento.decidirAcoes).toHaveBeenCalledWith([{ type: 'approve' }]);
    });

    it('recusa com o motivo do atendente, ou com um padrão', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO] });
      clicar('Recusar');
      expect(atendimento.decidirAcoes).toHaveBeenLastCalledWith([
        { type: 'reject', message: 'O atendente recusou a ação.' },
      ]);

      digitar('#motivo-0', 'O cliente achou o cartão.');
      clicar('Recusar');
      expect(atendimento.decidirAcoes).toHaveBeenLastCalledWith([
        { type: 'reject', message: 'O cliente achou o cartão.' },
      ]);
    });

    it('corrigida, manda só o campo que mudou', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO] });

      clicar('Corrigir dados');
      digitar('#campo-0-final_cartao', ' 9034 ');
      clicar('Aprovar com a correção');

      expect(atendimento.decidirAcoes).toHaveBeenCalledWith([
        { type: 'edit', args: { final_cartao: '9034' } },
      ]);
    });

    it('com um campo apagado na correção, não deixa aprovar', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO] });

      clicar('Corrigir dados');
      digitar('#campo-0-motivo', '');

      expect(botao('Aprovar com a correção').disabled).toBe(true);
      expect(tela().querySelector('#campo-0-motivo')?.getAttribute('aria-invalid')).toBe('true');
    });

    it('enquanto a API trabalha, os botões ficam travados', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO] });
      atendimento.ocupado.set(true);
      fixture.detectChanges();

      expect(botao('Aprovar e executar').disabled).toBe(true);
      expect(botao('Recusar').disabled).toBe(true);
    });
  });

  describe('várias ações', () => {
    it('só confirma com todas decididas, e manda uma decisão por ação, na ordem', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO, MED] });

      expect(tela().textContent).toContain('Falta decidir 2 ações.');
      expect(botao('Confirmar decisões').disabled).toBe(true);

      const [, aprovarMed] = [...tela().querySelectorAll<HTMLButtonElement>('button.aprovar')];
      const [recusarBloqueio] = [...tela().querySelectorAll<HTMLButtonElement>('button.recusar')];
      aprovarMed.click();
      recusarBloqueio.click();
      fixture.detectChanges();

      expect(tela().textContent).toContain('Tudo decidido.');
      clicar('Confirmar decisões');

      expect(atendimento.decidirAcoes).toHaveBeenCalledWith([
        { type: 'reject', message: 'O atendente recusou a ação.' },
        { type: 'approve' },
      ]);
    });

    it('corrigir uma ação já a marca como aprovada', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO, MED] });

      const [corrigirBloqueio] = [...tela().querySelectorAll<HTMLButtonElement>('button.corrigir')];
      corrigirBloqueio.click();
      fixture.detectChanges();

      expect(tela().querySelector('button.aprovar')?.getAttribute('aria-pressed')).toBe('true');
      expect(tela().textContent).toContain('Falta decidir 1 ação.');
    });

    it('uma nova pendência recomeça as escolhas', () => {
      mostrar({ tipo: 'acoes', acoes: [BLOQUEIO, MED] });
      tela().querySelector<HTMLButtonElement>('button.aprovar')!.click();
      fixture.detectChanges();

      mostrar({ tipo: 'acoes', acoes: [MED, BLOQUEIO] });

      expect(tela().textContent).toContain('Falta decidir 2 ações.');
    });
  });
});
