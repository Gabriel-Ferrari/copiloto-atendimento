import pytest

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
    ],
)
def test_regras_decidem_sem_chamar_o_modelo(triagem, texto, destino):
    decisao = triagem.por_regra(texto)
    assert (decisao.destino, decisao.por) == (destino, "regra")


def test_sem_regra_fica_para_o_modelo(triagem):
    assert triagem.por_regra("Qual é a tarifa do meu pacote?") is None
