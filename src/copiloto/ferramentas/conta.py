from langchain.tools import BaseTool, ToolRuntime, tool

from copiloto.dominio import Banco, Contexto, brl


def ferramentas_de_conta(banco: Banco) -> list[BaseTool]:
    @tool
    def consultar_saldo(runtime: ToolRuntime[Contexto]) -> str:
        """Saldo disponível na conta corrente do cliente."""
        return f"Saldo disponível: {brl(banco.buscar_cliente(runtime.context.cliente_id).saldo)}."

    @tool
    def consultar_pacote(runtime: ToolRuntime[Contexto]) -> str:
        """Pacote de serviços do cliente. Os detalhes e as tarifas de cada pacote estão na base de conhecimento."""
        return f"Pacote atual: {banco.buscar_cliente(runtime.context.cliente_id).pacote}."

    return [consultar_saldo, consultar_pacote]
