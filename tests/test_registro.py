"""O registro de ações no DynamoDB (moto): a escrita condicional que impede repetir a ação."""

import boto3
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from moto import mock_aws

from copiloto.ferramentas.conexao import ferramentas_diretas
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.registro import RegistroNoDynamo, criar_tabela

from .conftest import chamada, modelo


@pytest.fixture
def registro():
    with mock_aws():
        dynamo = boto3.resource("dynamodb", region_name="us-east-1")
        criar_tabela(dynamo, "copiloto-acoes")
        yield RegistroNoDynamo(dynamo.Table("copiloto-acoes"))


def test_a_mesma_acao_grava_uma_vez_e_devolve_o_primeiro_protocolo(registro):
    primeira = registro.registrar("c-001", "bloqueio", "4821", motivo="roubo")
    # sem buscar antes: a segunda gravação esbarra na condição, como a de outro worker ao mesmo tempo
    segunda = registro.registrar("c-001", "bloqueio", "4821", motivo="de novo")
    assert segunda == primeira
    assert registro.buscar("c-001", "bloqueio", "4821")["motivo"] == "roubo"


def test_chave_separa_cliente_tipo_e_referencia(registro):
    registro.registrar("c-001", "bloqueio", "4821", motivo="roubo")
    registro.registrar("c-001", "contestacao", "t-1002", motivo="não reconheço", valor="899.90")
    registro.registrar("c-002", "bloqueio", "4821", motivo="perdi")
    assert registro.buscar("c-001", "med", "4821") is None
    assert registro.buscar("c-002", "bloqueio", "1937") is None


async def test_listar_traz_as_acoes_do_cliente_sem_as_chaves_da_tabela(registro):
    registro.registrar("c-001", "bloqueio", "4821", motivo="roubo")
    registro.registrar("c-001", "med", "p-2001", motivo="golpe", valor="1500.00")
    registro.registrar("c-002", "bloqueio", "4821", motivo="perdi")
    acoes = await registro.listar("c-001")
    assert {(a["tipo"], a["referencia"]) for a in acoes} == {("bloqueio", "4821"), ("med", "p-2001")}
    assert all("cliente_id" not in a and "acao" not in a for a in acoes)


async def test_bloqueio_aprovado_fica_na_tabela_e_nao_repete(banco, store, ana, registro):
    def grafo():
        return montar_grafo(
            modelo=modelo([chamada("bloquear_cartao", final_cartao="4821", motivo="roubo"), AIMessage("Ana, pronto.")]),
            banco=banco,
            store=store,
            checkpointer=InMemorySaver(),
            ferramentas=ferramentas_diretas(banco, registro),
        )

    protocolos = []
    for conversa in ("dynamo-1", "dynamo-2"):  # dois atendimentos pedem o mesmo bloqueio
        g, config = grafo(), {"configurable": {"thread_id": conversa}}
        await g.ainvoke({"messages": [HumanMessage("Roubaram meu cartão")]}, config, context=ana)
        await g.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config, context=ana)
        protocolos.append(registro.buscar("c-001", "bloqueio", "4821")["protocolo"])
    assert protocolos[0] == protocolos[1]
    assert protocolos[0].startswith("BLO-")
