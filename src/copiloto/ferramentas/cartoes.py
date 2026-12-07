from langchain.tools import BaseTool, ToolRuntime, tool

from copiloto.dominio import Banco, Contexto, brl
from copiloto.memoria.registro import RegistroDeAcoes


def ferramentas_de_cartoes(banco: Banco, registro: RegistroDeAcoes) -> list[BaseTool]:
    @tool
    def listar_cartoes(runtime: ToolRuntime[Contexto]) -> str:
        """Lista os cartões do cliente: final, tipo, limite e situação."""
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        linhas = [f"Final {c.final}: {c.tipo}, limite {brl(c.limite)}, {c.status}" for c in cliente.cartoes]
        return "\n".join(linhas) or "O cliente não tem cartões."

    @tool
    def ultimas_compras(final_cartao: str, runtime: ToolRuntime[Contexto], quantidade: int = 5) -> str:
        """Últimas compras de um cartão, com o id de cada uma (o id é usado para contestar)."""
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        compras = [t for t in cliente.transacoes if t.cartao_final == final_cartao][:quantidade]
        if not compras:
            return f"Nenhuma compra no cartão final {final_cartao}."
        return "\n".join(f"{t.id} | {t.data:%d/%m} | {t.descricao} | {brl(t.valor)}" for t in compras)

    @tool
    def bloquear_cartao(final_cartao: str, motivo: str, runtime: ToolRuntime[Contexto]) -> str:
        """Bloqueia o cartão de forma definitiva (perda, roubo ou fraude). Só com pedido claro do cliente;
        o atendente aprova antes de rodar."""
        cliente_id = runtime.context.cliente_id
        if feito := registro.buscar(cliente_id, "bloqueio", final_cartao):
            return f"O cartão final {final_cartao} já foi bloqueado (protocolo {feito['protocolo']})."
        if banco.buscar_cliente(cliente_id).cartao(final_cartao) is None:
            return f"O cliente não tem cartão final {final_cartao}."
        banco.bloquear_cartao(cliente_id, final_cartao)
        acao = registro.registrar(cliente_id, "bloqueio", final_cartao, motivo=motivo)
        return f"Cartão final {final_cartao} bloqueado. Protocolo {acao['protocolo']}."

    @tool
    def abrir_contestacao(transacao_id: str, motivo: str, runtime: ToolRuntime[Contexto]) -> str:
        """Abre contestação de uma compra de cartão que o cliente não reconhece. Só com pedido claro do cliente;
        o atendente aprova antes de rodar."""
        cliente_id = runtime.context.cliente_id
        if feito := registro.buscar(cliente_id, "contestacao", transacao_id):
            return f"Já existe contestação para a compra {transacao_id} (protocolo {feito['protocolo']})."
        compra = banco.buscar_cliente(cliente_id).transacao(transacao_id)
        if compra is None or compra.meio != "cartao":
            return f"A compra {transacao_id} não está nos cartões do cliente."
        acao = registro.registrar(cliente_id, "contestacao", transacao_id, motivo=motivo, valor=str(compra.valor))
        return f"Contestação aberta para {compra.descricao} ({brl(compra.valor)}). Protocolo {acao['protocolo']}."

    return [listar_cartoes, ultimas_compras, bloquear_cartao, abrir_contestacao]
