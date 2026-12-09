from collections.abc import Callable

from copiloto.dominio import Banco, brl
from copiloto.memoria.registro import RegistroDeAcoes


def ferramentas_de_pix(banco: Banco, registro: RegistroDeAcoes) -> list[Callable[..., str]]:
    def ultimos_pix(cliente_id: str, quantidade: int = 5) -> str:
        """Últimos Pix enviados pelo cliente, com o id de cada um (o id é usado para pedir devolução)."""
        cliente = banco.buscar_cliente(cliente_id)
        envios = [t for t in cliente.transacoes if t.meio == "pix"][:quantidade]
        if not envios:
            return "Nenhum Pix enviado."
        return "\n".join(f"{t.id} | {t.data:%d/%m} | para {t.contraparte} | {brl(t.valor)}" for t in envios)

    def consultar_limites_pix(cliente_id: str) -> str:
        """Limites atuais de Pix do cliente, diurno e noturno."""
        cliente = banco.buscar_cliente(cliente_id)
        return (
            f"Diurno (6h às 20h): {brl(cliente.limite_pix_diurno)}. "
            f"Noturno (20h às 6h): {brl(cliente.limite_pix_noturno)}."
        )

    def solicitar_devolucao_med(cliente_id: str, transacao_id: str, motivo: str) -> str:
        """Pede a devolução de um Pix feito por golpe, fraude ou coação (MED). Não serve para engano ou
        desacordo comercial. Só com relato claro do cliente; o atendente aprova antes de rodar."""
        if feito := registro.buscar(cliente_id, "med", transacao_id):
            return f"Já existe pedido de devolução para o Pix {transacao_id} (protocolo {feito['protocolo']})."
        envio = banco.buscar_cliente(cliente_id).transacao(transacao_id)
        if envio is None or envio.meio != "pix":
            return f"O Pix {transacao_id} não está entre os envios do cliente."
        acao = registro.registrar(cliente_id, "med", transacao_id, motivo=motivo, valor=str(envio.valor))
        return f"Pedido de devolução (MED) aberto para o Pix de {brl(envio.valor)}. Protocolo {acao['protocolo']}."

    def pedir_devolucao_por_engano(cliente_id: str, transacao_id: str) -> str:
        """Para Pix enviado por engano (pessoa, chave ou valor errado), sem golpe: o banco contata a instituição do
        recebedor e pede a devolução voluntária, sem garantia. Só com pedido do cliente; o atendente aprova antes."""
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
