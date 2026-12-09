from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from copiloto.agentes.especialistas import especialistas_do_banco
from copiloto.agentes.fila import SaidaFora, saida_estruturada
from copiloto.agentes.triagem import Triagem
from copiloto.ferramentas.conexao import ferramentas_diretas
from copiloto.memoria.registro import RegistroNoStore

from .conftest import modelo


@pytest.fixture
def triagem(banco, store):
    return Triagem(
        modelo(), especialistas_do_banco(ferramentas_diretas(banco, RegistroNoStore(store)), banco)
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
        ("Me roubaram 179 no pix em um assalto", "pix"),  # conversa real da demo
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
        "perdi meu cartão e quero saber meu saldo",  # dois assuntos: a regra do cartão não pode engolir o saldo
        "Caí num golpe e mandei um Pix. Pede a devolução e me diz como fica meu saldo",
        "Caí num golpe e apareceu uma compra no meu cartão",  # golpe com produto: o especialista age
    ],
)
def test_sem_regra_fica_para_o_modelo(triagem, texto):
    assert triagem.por_regra(texto) is None


class ClassificadorFalso:
    def __init__(self, categorias: list[str], dependencias: list[tuple[str, str]] = (), fora: str = "") -> None:
        pares = [SimpleNamespace(assunto=a, espera=e) for a, e in dependencias]
        self.saida = SimpleNamespace(categorias=categorias, dependencias=pares, motivo="Teste.", fora_do_escopo=fora)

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


@pytest.mark.parametrize(
    ("categorias", "fora", "esperado"),
    [
        (["conta", "fora_escopo"], "investimentos", "investimentos"),  # o pedido de fora vai junto, para o aviso
        (["conta", "fora_escopo"], " ", "esse outro assunto"),  # sem nome, o aviso ainda sai
        (["conta"], "investimentos", ""),  # sem a categoria, o nome solto não vale
    ],
)
async def test_pedido_fora_do_escopo_junto_de_um_atendido(triagem, categorias, fora, esperado):
    triagem._classificador = ClassificadorFalso(categorias, fora=fora)
    decisao = await triagem.decidir([HumanMessage("verifique meu saldo e de boas opcoes de investimento")])
    assert decisao.destinos == ("conta",) and decisao.fora_do_escopo == esperado


@pytest.mark.parametrize(
    ("categorias", "dependencias", "destinos", "espera"),
    [
        # "cancela o Pix agendado e me diz como fica meu saldo": conta roda depois, e a resposta segue essa ordem
        (["conta", "pix"], [("conta", "pix")], ("pix", "conta"), {"conta": ["pix"]}),
        (["pix", "cartoes"], [], ("pix", "cartoes"), {}),  # independentes: nada espera
        # dependência de assunto fora da mensagem, de si mesmo ou repetida não vale
        (
            ["pix", "conta"],
            [("conta", "cartoes"), ("pix", "pix"), ("conta", "pix"), ("conta", "pix")],
            ("pix", "conta"),
            {"conta": ["pix"]},
        ),
        # ciclo: ninguém sabe quem vem antes, então os dois rodam juntos; o que espera o ciclo continua esperando
        (
            ["pix", "conta", "cartoes"],
            [("pix", "conta"), ("conta", "pix"), ("cartoes", "conta")],
            ("pix", "conta", "cartoes"),
            {"cartoes": ["conta"]},
        ),
        (["fora_escopo"], [("fora_escopo", "fora_escopo")], ("fora_escopo",), {}),
    ],
)
async def test_dependencias_do_modelo_sao_saneadas(triagem, categorias, dependencias, destinos, espera):
    triagem._classificador = ClassificadorFalso(categorias, dependencias)
    decisao = await triagem.decidir([HumanMessage("cancela o Pix agendado e me diz como fica meu saldo")])
    assert (decisao.destinos, decisao.espera) == (destinos, espera)


class _Sim(BaseModel):
    ok: bool = True


class _Modelo:
    """Só o que a fila usa do modelo: a saída estruturada, que vem pronta ou None (respondeu em texto)."""

    def __init__(self, saida: _Sim | None) -> None:
        self.saida = saida

    def with_structured_output(self, esquema):
        return RunnableLambda(lambda _: self.saida)


def test_saida_fora_do_formato_passa_a_vez_ao_proximo_da_fila():
    sem_formato, reserva = _Modelo(None), _Modelo(_Sim())
    assert saida_estruturada(sem_formato, [reserva], _Sim).invoke("oi") == _Sim()
    with pytest.raises(SaidaFora):  # sozinho, vira erro: o nó tenta de novo, em vez de quebrar adiante com None
        saida_estruturada(sem_formato, [], _Sim).invoke("oi")
