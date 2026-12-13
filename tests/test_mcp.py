"""As ferramentas do banco pelo protocolo MCP: o servidor, a sessão em memória e o cliente que vem da sessão."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from copiloto.ferramentas.conexao import ferramentas_do_banco
from copiloto.ferramentas.servidor import criar_servidor
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.registro import RegistroNoStore

from .conftest import chamada, modelo

FERRAMENTAS = {
    "listar_cartoes",
    "ultimas_compras",
    "bloquear_cartao",
    "abrir_contestacao",
    "ultimos_pix",
    "consultar_limites_pix",
    "solicitar_devolucao_med",
    "pedir_devolucao_por_engano",
    "consultar_saldo",
    "consultar_pacote",
}


async def test_servidor_expoe_as_ferramentas_com_o_cliente_no_esquema(banco, store):
    ferramentas = await criar_servidor(banco, RegistroNoStore(store)).list_tools()
    assert {f.name for f in ferramentas} == FERRAMENTAS
    assert all("cliente_id" in f.inputSchema["required"] for f in ferramentas)


async def test_modelo_nao_ve_o_cliente_e_vale_o_da_sessao(banco, store, ana):
    async with ferramentas_do_banco(banco, RegistroNoStore(store)) as ferramentas:
        assert set(ferramentas) == FERRAMENTAS
        assert all("cliente_id" not in f.args for f in ferramentas.values())

        # o modelo tenta consultar outro cliente (Bruno, c-002): vale a sessão da Ana
        grafo = montar_grafo(
            modelo=modelo(
                [
                    chamada("consultar_limites_pix", cliente_id="c-002"),
                    AIMessage("Ana, seu limite noturno é R$ 1.000,00."),
                ]
            ),
            banco=banco,
            store=store,
            checkpointer=InMemorySaver(),
            ferramentas=ferramentas,
        )
        config = {"configurable": {"thread_id": "mcp-1"}}
        await grafo.ainvoke({"messages": [HumanMessage("Qual é meu limite do Pix?")]}, config, context=ana)
        assert (await grafo.aget_state(config)).values["consultas"] == [
            {
                "ferramenta": "consultar_limites_pix",
                "texto": "Diurno (6h às 20h): R$ 5.000,00. Noturno (20h às 6h): R$ 1.000,00.",
            }
        ]
        # só o texto vai para o modelo: o bloco do MCP traz um id (lc_...) que ele confundia com o ID do Pix
        resultado = await ferramentas["consultar_limites_pix"].coroutine(SimpleNamespace(context=ana))
        assert isinstance(resultado, str)


async def test_acao_sensivel_pelo_mcp_pausa_e_roda_depois_da_aprovacao(banco, store, ana):
    async with ferramentas_do_banco(banco, RegistroNoStore(store)) as ferramentas:
        grafo = montar_grafo(
            modelo=modelo(
                [chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"), AIMessage("Ana, bloqueei o cartão.")]
            ),
            banco=banco,
            store=store,
            checkpointer=InMemorySaver(),
            ferramentas=ferramentas,
        )
        config = {"configurable": {"thread_id": "mcp-2"}}
        await grafo.ainvoke({"messages": [HumanMessage("Roubaram meu cartão")]}, config, context=ana)
        (pausa,) = (await grafo.aget_state(config)).interrupts
        assert pausa.value["action_requests"][0]["description"] == "Cartão de crédito final 4821, hoje ativo."
        assert banco.buscar_cliente("c-001").cartao("4821").status == "ativo"  # nada roda antes da aprovação

        await grafo.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config, context=ana)
        assert banco.buscar_cliente("c-001").cartao("4821").status == "bloqueado"
        assert RegistroNoStore(store).buscar("c-001", "bloqueio", "4821")["protocolo"].startswith("BLO-")
