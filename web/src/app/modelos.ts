// Contratos da API (espelham api/esquemas.py e api/eventos.py).

export interface ClienteResumo {
  id: string;
  nome: string;
  segmento: string;
  criado: boolean; // false: cópia de um cliente de exemplo, que não muda de nome nem sai
}

export interface MensagemDaConversa {
  autor: 'cliente' | 'banco';
  texto: string;
}

export type Passo =
  | { etapa: 'triagem'; destinos: string[]; espera: Record<string, string[]>; por: 'regra' | 'modelo'; motivo: string }
  | { etapa: 'ferramenta'; especialista: string; nome: string; args: Record<string, unknown> }
  | { etapa: 'resultado'; especialista: string; nome: string; texto: string }
  | { etapa: 'sugestao'; especialista: string }
  | { etapa: 'editada'; especialista: string; nome: string; args: Record<string, unknown> }
  | { etapa: 'descartada' };

/** Pedaço do rascunho que chega enquanto o modelo escreve (evento `texto`). */
export interface PedacoDoRascunho {
  especialista: string;
  texto: string;
}

/** Parte do rascunho ao vivo; fica pronta quando chega o passo `sugestao` do especialista. */
export interface ParteDoRascunho extends PedacoDoRascunho {
  pronta: boolean;
}

export interface PendenciaDeRevisao {
  tipo: 'revisao';
  sugestao: string;
  destinos: string[];
  triagem_por: 'regra' | 'modelo';
  motivo: string;
  alertas: string[];
}

export interface AcaoPendente {
  nome: string;
  args: Record<string, unknown>;
  descricao: string;
}

export interface PendenciaDeAcoes {
  tipo: 'acoes';
  acoes: AcaoPendente[];
}

export type Pendencia = PendenciaDeRevisao | PendenciaDeAcoes;

export interface Consumo {
  tokens_entrada: number;
  tokens_saida: number;
  custo_usd: number | null;
}

export interface MemoriaDoCliente {
  fatos: { chave: string; fato: string }[];
  acoes: Record<string, string>[];
}

export interface DecisaoDeAcao {
  type: 'approve' | 'edit' | 'reject';
  message?: string;
  args?: Record<string, string>; // na edição, só os campos corrigidos
}

const ROTULOS: Record<string, string> = {
  cartoes: 'Cartões',
  pix: 'Pix',
  conta: 'Conta',
  seguranca: 'Segurança',
  fora_escopo: 'Fora do escopo',
  boas_vindas: 'Boas-vindas',
  listar_cartoes: 'Listar cartões',
  ultimas_compras: 'Últimas compras',
  bloquear_cartao: 'Bloquear cartão',
  abrir_contestacao: 'Abrir contestação',
  ultimos_pix: 'Últimos Pix',
  consultar_limites_pix: 'Limites de Pix',
  solicitar_devolucao_med: 'Pedir devolução (MED)',
  pedir_devolucao_por_engano: 'Pedir devolução por engano',
  consultar_saldo: 'Consultar saldo',
  consultar_pacote: 'Consultar pacote',
  buscar_conhecimento: 'Base de conhecimento',
  lembrar_do_cliente: 'Guardar na memória',
  tavily_search: 'Busca na web',
  // argumentos das ferramentas
  final_cartao: 'Cartão final',
  transacao_id: 'Transação',
  motivo: 'Motivo',
  quantidade: 'Quantidade',
  pergunta: 'Pergunta',
  fato: 'Fato',
  query: 'Busca',
  // tipos do registro de ações
  bloqueio: 'Bloqueio de cartão',
  contestacao: 'Contestação',
  med: 'Devolução de Pix (MED)',
  engano: 'Devolução de Pix por engano',
};

export function rotulo(nome: string): string {
  return ROTULOS[nome] ?? nome;
}

/** "Pix e Cartões", "Pix, Conta e Cartões". */
export function rotulos(nomes: string[]): string {
  return new Intl.ListFormat('pt-BR', { type: 'conjunction' }).format(nomes.map(rotulo));
}

export function emTexto(valor: unknown): string {
  return typeof valor === 'string' ? valor : JSON.stringify(valor);
}

export function argumentos(args: Record<string, unknown>): { chave: string; valor: string }[] {
  return Object.entries(args).map(([chave, valor]) => ({ chave: rotulo(chave), valor: emTexto(valor) }));
}

export function iniciais(nome: string): string {
  return nome
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((parte) => parte[0].toUpperCase())
    .join('');
}
