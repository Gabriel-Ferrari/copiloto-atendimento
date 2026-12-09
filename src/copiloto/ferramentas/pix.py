from langchain.tools import BaseTool, ToolRuntime, tool

from copiloto.dominio import Banco, Contexto, brl
from copiloto.memoria.registro import RegistroDeAcoes


def ferramentas_de_pix(banco: Banco, registro: RegistroDeAcoes) -> list[BaseTool]:
    @tool
    def ultimos_pix(runtime: ToolRuntime[Contexto], quantidade: int = 5) -> str:
        """Últimos Pix enviados pelo cliente, com o id de cada um (o id é usado para pedir devolução)."""
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        envios = [t for t in cliente.transacoes if t.meio == "pix"][:quantidade]
        if not envios:
            return "Nenhum Pix enviado."
        return "\n".join(f"{t.id} | {t.data:%d/%m} | para {t.contraparte} | {brl(t.valor)}" for t in envios)

    @tool
    def consultar_limites_pix(runtime: ToolRuntime[Contexto]) -> str:
        """Limites atuais de Pix do cliente, diurno e noturno."""
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        return (
            f"Diurno (6h às 20h): {brl(cliente.limite_pix_diurno)}. "
            f"Noturno (20h às 6h): {brl(cliente.limite_pix_noturno)}."
        )

    @tool
    def solicitar_devolucao_med(transacao_id: str, motivo: str, runtime: ToolRuntime[Contexto]) -> str:
        """Pede a devolução de um Pix feito por golpe, fraude ou coação (MED). Não serve para engano ou
        desacordo comercial. Só com relato claro do cliente; o atendente aprova antes de rodar."""
        cliente_id = runtime.context.cliente_id
        if feito := registro.buscar(cliente_id, "med", transacao_id):
            return f"Já existe pedido de devolução para o Pix {transacao_id} (protocolo {feito['protocolo']})."
        envio = banco.buscar_cliente(cliente_id).transacao(transacao_id)
        if envio is None or envio.meio != "pix":
            return f"O Pix {transacao_id} não está entre os envios do cliente."
        acao = registro.registrar(cliente_id, "med", transacao_id, motivo=motivo, valor=str(envio.valor))
        return f"Pedido de devolução (MED) aberto para o Pix de {brl(envio.valor)}. Protocolo {acao['protocolo']}."

    @tool
    def pedir_devolucao_por_engano(transacao_id: str, runtime: ToolRuntime[Contexto]) -> str:
        """Para Pix enviado por engano (pessoa, chave ou valor errado), sem golpe: o banco contata a instituição do
        recebedor e pede a devolução voluntária, sem garantia. Só com pedido do cliente; o atendente aprova antes."""
        cliente_id = runtime.context.cliente_id
        if feito := registro.buscar(cliente_id, "engano", transacao_id):
            return f"Já existe pedido de devolução para o Pix {transacao_id} (protocolo {feito['protocolo']})."
        envio = banco.buscar_cliente(cliente_id).transacao(transacao_id)
        if envio is None or envio.meio != "pix":
            return f"O Pix {transacao_id} não está entre os envios do cliente."
        acao = registro.registrar(cliente_id, "engano", transacao_id, valor=str(envio.valor))
        return (
            f"Pedido de devolução voluntária enviado à instituição do recebedor do Pix de {brl(envio.valor)}, sem "
            f"garantia de devolução. Protocolo {acao['protocolo']}."
        )

    return [ultimos_pix, consultar_limites_pix, solicitar_devolucao_med, pedir_devolucao_por_engano]
