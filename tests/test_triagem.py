from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage

from copiloto.agentes.especialistas import especialistas_do_banco
from copiloto.agentes.triagem import Triagem
from copiloto.memoria.registro import RegistroDeAcoes

from .conftest import modelo


@pytest.fixture
def triagem(banco, store):
    return Triagem(
        modelo(), especialistas_do_banco(banco, RegistroDeAcoes(store))
    )  # modelo sem respostas: falha se for chamado


@pytest.mark.parametrize(
    ("texto", "destino"),
    [
        ("Caí num golpe, me ajuda", "seguranca"),
        ("Roubaram meu cartão ontem", "cartoes"),
        ("meu cartão foi furtado", "cartoes"),
        ("Fiz um PIX errado", "pix"),
        ("Caí num golpe e fiz um Pix de 1500", "pix"),  # dá para pedir o MED
        ("Perdi meu cartão e preciso fazer um Pix urgente", "cartoes"),  # bloquear vem primeiro
        ("oi", "boas_vindas"),
        ("Bom dia!", "boas_vindas"),
        ("oi, tudo bem?", "boas_vindas"),
        ("preciso de ajuda", "boas_vindas"),
    ],
)
def test_regras_decidem_sem_chamar_o_modelo(triagem, texto, destino):
    decisao = triagem.por_regra(texto)
    assert (decisao.destinos, decisao.por) == ((destino,), "regra")


@pytest.mark.parametrize(
    "texto",
    [
        "Qual é a tarifa do meu pacote?",
        "Paguei a fatura do cartão com Pix e ainda não baixou",  # Pix com cartão ou fatura: o modelo decide
        "oi, quero ver meu saldo",  # cumprimento com assunto
        "qual é meu limite para transações via pix e quais são os meus cartões?",  # dois assuntos
        "Quero ver meu saldo e fazer um Pix",
    ],
)
def test_sem_regra_fica_para_o_modelo(triagem, texto):
    assert triagem.por_regra(texto) is None


class ClassificadorFalso:
    def __init__(self, categorias: list[str]) -> None:
        self.saida = SimpleNamespace(categorias=categorias, motivo="Teste.")

    async def ainvoke(self, mensagens):
        return self.saida


@pytest.mark.parametrize(
    ("categorias", "destinos"),
    [
        (["pix", "boas_vindas", "cartoes", "pix"], ("pix", "cartoes")),  # um especialista por assunto, na ordem
        (["fora_escopo", "conta"], ("conta",)),  # com especialista, a resposta fixa sai
        (["fora_escopo"], ("fora_escopo",)),
    ],
)
async def test_modelo_manda_um_especialista_por_assunto(triagem, categorias, destinos):
    triagem._classificador = ClassificadorFalso(categorias)
    decisao = await triagem.decidir([HumanMessage("qual meu limite do pix e quais são meus cartões?")])
    assert (decisao.destinos, decisao.por) == (destinos, "modelo")
