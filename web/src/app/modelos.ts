// Contratos da API (espelham api/esquemas.py e api/eventos.py).

export interface ClienteResumo {
  id: string;
  nome: string;
  segmento: string;
}

export interface MensagemDaConversa {
  autor: 'cliente' | 'banco';
  texto: string;
}

export type Passo =
  | { etapa: 'triagem'; destino: string; por: 'regra' | 'modelo'; motivo: string }
  | { etapa: 'ferramenta'; nome: string; args: Record<string, unknown> }
  | { etapa: 'resultado'; nome: string; texto: string }
  | { etapa: 'sugestao'; especialista: string }
  | { etapa: 'descartada' };

export interface PendenciaDeRevisao {
  tipo: 'revisao';
  sugestao: string;
  destino: string;
  triagem_por: 'regra' | 'modelo';
  motivo: string;
  alertas: string[];
}

export interface AcaoPendente {
  nome: string;
  args: Record<string, unknown>;
}

export interface PendenciaDeAcoes {
  tipo: 'acoes';
  acoes: AcaoPendente[];
}

export type Pendencia = PendenciaDeRevisao | PendenciaDeAcoes;

export interface MemoriaDoCliente {
  fatos: string[];
  acoes: Record<string, string>[];
}

export interface DecisaoDeAcao {
  type: 'approve' | 'reject';
  message?: string;
}

const ROTULOS: Record<string, string> = {
  cartoes: 'Cartões',
  pix: 'Pix',
  conta: 'Conta',
  seguranca: 'Segurança',
  fora_escopo: 'Fora do escopo',
  listar_cartoes: 'Listar cartões',
  ultimas_compras: 'Últimas compras',
  bloquear_cartao: 'Bloquear cartão',
  abrir_contestacao: 'Abrir contestação',
  ultimos_pix: 'Últimos Pix',
  consultar_limites_pix: 'Limites de Pix',
  solicitar_devolucao_med: 'Pedir devolução (MED)',
  consultar_saldo: 'Consultar saldo',
  consultar_pacote: 'Consultar pacote',
  buscar_conhecimento: 'Base de conhecimento',
  lembrar_do_cliente: 'Guardar na memória',
  tavily_search: 'Busca na web',
};

export function rotulo(nome: string): string {
  return ROTULOS[nome] ?? nome;
}
