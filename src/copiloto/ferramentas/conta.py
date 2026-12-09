from collections.abc import Callable

from copiloto.dominio import Banco, brl


def ferramentas_de_conta(banco: Banco) -> list[Callable[..., str]]:
    def consultar_saldo(cliente_id: str) -> str:
        """Saldo disponível na conta corrente do cliente."""
        return f"Saldo disponível: {brl(banco.buscar_cliente(cliente_id).saldo)}."

    def consultar_pacote(cliente_id: str) -> str:
        """Pacote de serviços do cliente. Os detalhes e as tarifas de cada pacote estão na base de conhecimento."""
        return f"Pacote atual: {banco.buscar_cliente(cliente_id).pacote}."

    return [consultar_saldo, consultar_pacote]
