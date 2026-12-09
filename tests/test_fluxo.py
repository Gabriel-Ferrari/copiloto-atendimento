"""O fluxo inteiro do grafo: triagem, especialista, aprovação de ação sensível, revisão e memória."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from copiloto.agentes.triagem import Decisao, Triagem
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.registro import RegistroNoStore

from .conftest import ModeloForaDoAr, chamada, modelo


def config(thread: str) -> dict:
    return {"configurable": {"thread_id": thread}}


async def nos_que_rodaram(grafo, entrada, thread: str, ana) -> list[str]:
    """Os nós na ordem em que terminaram. Entre dois `despachar` está uma onda: os especialistas que rodaram juntos."""
    return [no async for passo in grafo.astream(entrada, config(thread), context=ana) for no in passo]


def decidir(destinos: tuple[str, ...], espera: dict[str, list[str]] | None = None):
    async def decidir_(self, mensagens):
        return Decisao(destinos, "modelo", "Teste.", espera or {})

    return decidir_


async def test_pix_com_golpe_pede_aprovacao_e_registra_a_devolucao(montar, store, ana):
    grafo = montar(
        [
            chamada("solicitar_devolucao_med", transacao_id="p-2001", motivo="golpe da falsa central"),
            AIMessage("Ana, abri o pedido de devolução do Pix de R$ 1.500,00."),
        ]
    )
    entrada = {"messages": [HumanMessage("Fiz um pix de 1500 para um desconhecido, quero de volta")]}

    await grafo.ainvoke(entrada, config("t1"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t1"))).interrupts
    assert pausa.value["action_requests"][0]["name"] == "solicitar_devolucao_med"
    assert RegistroNoStore(store).buscar("c-001", "med", "p-2001") is None  # nada roda antes da aprovação

    await grafo.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config("t1"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t1"))).interrupts
    assert pausa.value["tipo"] == "revisao"
    assert pausa.value["sugestao"].startswith("Ana, abri o pedido")
    assert RegistroNoStore(store).buscar("c-001", "med", "p-2001")["protocolo"].startswith("MED-")

    final = await grafo.ainvoke(Command(resume={"acao": "aprovar"}), config("t1"), context=ana)
    assert final["messages"][-1].text == "Ana, abri o pedido de devolução do Pix de R$ 1.500,00."


async def test_pix_por_engano_pede_devolucao_voluntaria_com_o_pix_descrito(montar, store, ana):
    grafo = montar(
        [
            chamada("pedir_devolucao_por_engano", transacao_id="p-2001"),
            AIMessage("Ana, pedimos ao banco do recebedor a devolução do Pix."),
        ]
    )
    entrada = {"messages": [HumanMessage("Mandei um Pix de 1500 pra pessoa errada, pede a devolução")]}

    await grafo.ainvoke(entrada, config("t-engano"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-engano"))).interrupts
    (pedido,) = pausa.value["action_requests"]
    # o atendente confere o Pix pelo que o banco tem, não pelo id
    assert pedido["description"] == "Pix de R$ 1.500,00 para Carlos M. (chave aleatória), em 06/12."

    await grafo.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config("t-engano"), context=ana)
    assert RegistroNoStore(store).buscar("c-001", "engano", "p-2001")["protocolo"].startswith("ENG-")
    assert RegistroNoStore(store).buscar("c-001", "med", "p-2001") is None  # engano não é MED


async def test_acao_com_id_que_nao_existe_avisa_o_atendente(montar, store, ana):
    # conversa real da demo: o cliente ditou um id, e o modelo pôs ele na ação
    grafo = montar([chamada("solicitar_devolucao_med", transacao_id="19284672", motivo="assalto")])
    await grafo.ainvoke({"messages": [HumanMessage("O id do Pix é 19284672")]}, config("t-id"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-id"))).interrupts
    assert pausa.value["action_requests"][0]["description"] == (
        "Atenção: a transação 19284672 não está no extrato do cliente."
    )


async def test_acao_prometida_sem_ferramenta_vira_alerta(montar, ana):
    # conversa real da demo: o Pix escreveu "vou pedir a devolução" sem chamar a ação
    grafo = montar([AIMessage("Ana, vou pedir a devolução por golpe. Aguarde um momento.")])
    await grafo.ainvoke({"messages": [HumanMessage("O id do Pix é 19284672")]}, config("t-promessa"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-promessa"))).interrupts
    assert pausa.value["alertas"] == ["Fala de uma ação que não rodou: vou pedir a devolução"]


async def test_acao_recusada_nao_roda(montar, store, ana):
    grafo = montar(
        [
            chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"),
            AIMessage("Ana, não bloqueamos o cartão. Se quiser, fazemos isso depois."),
        ]
    )
    await grafo.ainvoke({"messages": [HumanMessage("Perdi meu cartão")]}, config("t2"), context=ana)
    recusa = {"decisions": [{"type": "reject", "message": "Cliente achou o cartão."}]}
    await grafo.ainvoke(Command(resume=recusa), config("t2"), context=ana)

    assert RegistroNoStore(store).buscar("c-001", "bloqueio", "4821") is None
    (pausa,) = (await grafo.aget_state(config("t2"))).interrupts
    assert pausa.value["tipo"] == "revisao"


async def test_cada_acao_tem_a_propria_decisao(montar, store, ana):
    duas = AIMessage(
        "",
        tool_calls=[
            {"name": "bloquear_cartao", "args": {"final_cartao": "4821", "motivo": "roubo"}, "id": "c1"},
            {"name": "abrir_contestacao", "args": {"transacao_id": "t-1002", "motivo": "não reconheço"}, "id": "c2"},
        ],
    )
    grafo = montar([duas, AIMessage("Ana, bloqueei o cartão. A contestação fica para depois.")])
    entrada = {"messages": [HumanMessage("Roubaram meu cartão e fizeram uma compra")]}
    await grafo.ainvoke(entrada, config("t6"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t6"))).interrupts
    assert [a["name"] for a in pausa.value["action_requests"]] == ["bloquear_cartao", "abrir_contestacao"]

    decisoes = [{"type": "approve"}, {"type": "reject", "message": "Cliente vai conferir a compra antes."}]
    await grafo.ainvoke(Command(resume={"decisions": decisoes}), config("t6"), context=ana)
    registro = RegistroNoStore(store)
    assert registro.buscar("c-001", "bloqueio", "4821") is not None
    assert registro.buscar("c-001", "contestacao", "t-1002") is None


async def test_acao_repetida_em_outro_atendimento_nao_duplica(montar, banco, ana):
    roteiro = [chamada("bloquear_cartao", final_cartao="4821", motivo="roubo"), AIMessage("Bloqueado.")]
    grafo = montar(roteiro * 2)
    for thread in ("t3", "t4"):
        await grafo.ainvoke({"messages": [HumanMessage("Roubaram meu cartão")]}, config(thread), context=ana)
        await grafo.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config(thread), context=ana)

    estado = await grafo.aget_state(config("t4"))
    assert banco.buscar_cliente("c-001").cartao("4821").status == "bloqueado"
    assert estado.interrupts[0].value["tipo"] == "revisao"
    acoes = await RegistroNoStore(grafo.store).listar("c-001")
    assert [a["tipo"] for a in acoes] == ["bloqueio"]


async def test_golpe_vai_para_seguranca_e_descarte_vira_feedback(montar, store, ana):
    grafo = montar()  # nenhuma chamada de modelo: regra + resposta fixa
    await grafo.ainvoke({"messages": [HumanMessage("Acho que caí num golpe")]}, config("t5"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t5"))).interrupts
    assert (pausa.value["destinos"], pausa.value["triagem_por"]) == (["seguranca"], "regra")
    assert pausa.value["sugestao"].startswith("Ana, sinto muito")

    final = await grafo.ainvoke(Command(resume={"acao": "descartar"}), config("t5"), context=ana)
    assert [m.type for m in final["messages"]] == ["human"]  # nada foi enviado ao cliente
    (feedback,) = await store.asearch(("atendentes", "atendente-teste", "feedback"))
    assert feedback.value["acao"] == "descartar"


async def test_fato_guardado_volta_no_proximo_atendimento(montar, store, ana):
    grafo = montar(
        [
            chamada("lembrar_do_cliente", fato="Prefere contato por e-mail."),
            AIMessage("Anotado, Ana."),
        ]
    )
    await grafo.ainvoke(
        {"messages": [HumanMessage("Pix: prefiro que me avisem por e-mail")]}, config("t6"), context=ana
    )
    fatos = [i.value["fato"] for i in await store.asearch(("clientes", "c-001", "memorias"), query="contato")]
    assert fatos == ["Prefere contato por e-mail."]


async def test_mais_de_um_assunto_roda_os_especialistas_em_paralelo(montar, store, ana, monkeypatch):
    monkeypatch.setattr(Triagem, "decidir", decidir(("pix", "cartoes")))
    redigida = "Ana, seu limite de Pix de dia é R$ 5.000,00, e seus cartões têm final 4821 e 1937."
    grafo = montar(
        [AIMessage(redigida)],  # a redação, depois dos dois
        pix=[chamada("consultar_limites_pix"), AIMessage("Ana, seu limite de Pix de dia é R$ 5.000,00.")],
        cartoes=[chamada("listar_cartoes"), AIMessage("Seus cartões têm final 4821 e 1937.")],
    )
    entrada = {"messages": [HumanMessage("qual meu limite do pix e quais são os meus cartões?")]}
    nos = await nos_que_rodaram(grafo, entrada, "t9", ana)

    # uma onda só: os dois entre o mesmo par de `despachar`, e o `juntar` uma vez
    assert (nos[:2], set(nos[2:4]), nos[4:]) == (
        ["triagem", "despachar"],
        {"pix", "cartoes"},
        ["despachar", "juntar", "__interrupt__"],
    )

    estado = await grafo.aget_state(config("t9"))
    (pausa,) = estado.interrupts
    # cada especialista responde só o seu assunto; a redação junta numa mensagem só, numa voz só
    assert pausa.value["sugestao"] == redigida
    assert pausa.value["destinos"] == ["pix", "cartoes"]
    assert [c["ferramenta"] for c in estado.values["consultas"]] == ["consultar_limites_pix", "listar_cartoes"]
    # o valor veio da consulta de um dos especialistas: não vira alerta no rascunho juntado
    assert pausa.value["alertas"] == []

    await grafo.ainvoke(Command(resume={"acao": "aprovar"}), config("t9"), context=ana)
    (feedback,) = await store.asearch(("atendentes", "atendente-teste", "feedback"))
    # a revisão guarda o que foi consultado: é a base para avaliar a fundamentação depois
    assert [c["ferramenta"] for c in feedback.value["consultas"]] == ["consultar_limites_pix", "listar_cartoes"]


@pytest.mark.parametrize(
    ("redacao", "sugestao", "alertas"),
    [
        # a redação falhou (os modelos todos fora): seguem as respostas de cada assunto, na ordem da triagem
        ([], "Ana, seu limite de Pix de dia é R$ 5.000,00.\n\nSeus cartões têm final 4821 e 1937.", []),
        # a redação inventou um valor: a checagem olha o texto final, não as partes
        (
            [AIMessage("Ana, seu limite de Pix de dia é R$ 9.000,00, e seus cartões têm final 4821 e 1937.")],
            "Ana, seu limite de Pix de dia é R$ 9.000,00, e seus cartões têm final 4821 e 1937.",
            ["Prazo ou valor que não veio das consultas: R$ 9.000,00"],
        ),
    ],
)
async def test_redacao_que_falha_ou_inventa(montar, ana, monkeypatch, redacao, sugestao, alertas):
    monkeypatch.setattr(Triagem, "decidir", decidir(("pix", "cartoes")))
    grafo = montar(
        redacao,
        pix=[chamada("consultar_limites_pix"), AIMessage("Ana, seu limite de Pix de dia é R$ 5.000,00.")],
        cartoes=[chamada("listar_cartoes"), AIMessage("Seus cartões têm final 4821 e 1937.")],
    )
    entrada = {"messages": [HumanMessage("qual meu limite do pix e quais são os meus cartões?")]}
    await grafo.ainvoke(entrada, config("t10"), context=ana)

    (pausa,) = (await grafo.aget_state(config("t10"))).interrupts
    assert pausa.value["sugestao"] == sugestao
    assert pausa.value["alertas"] == alertas


async def test_assunto_que_espera_outro_roda_depois_com_o_resultado_dele(store, banco, ana, monkeypatch):
    monkeypatch.setattr(Triagem, "decidir", decidir(("pix", "conta"), {"conta": ["pix"]}))
    m = modelo(
        [AIMessage("Ana, o Pix de R$ 1.500,00 foi o último. Seu saldo é R$ 3.240,55.")],  # a redação
        pix=[chamada("ultimos_pix"), AIMessage("Ana, o último Pix foi de R$ 1.500,00.")],
        conta=[chamada("consultar_saldo"), AIMessage("Seu saldo é R$ 3.240,55.")],
    )
    grafo = montar_grafo(modelo=m, banco=banco, store=store, checkpointer=InMemorySaver())
    entrada = {"messages": [HumanMessage("qual foi meu último pix e como fica meu saldo depois dele?")]}
    nos = await nos_que_rodaram(grafo, entrada, "t11", ana)

    # duas ondas, e o `juntar` uma vez só, depois da última
    assert nos == ["triagem", "despachar", "pix", "despachar", "conta", "despachar", "juntar", "__interrupt__"]
    assert "- pix: Ana, o último Pix foi de R$ 1.500,00." in m.sistemas["conta"][0]
    assert "já foi respondido" not in m.sistemas["pix"][0]
    (pausa,) = (await grafo.aget_state(config("t11"))).interrupts
    assert pausa.value["destinos"] == ["pix", "conta"]
    # a redação recebe o nome: sem ele, a saudação sai com um marcador no lugar
    assert "Primeiro nome do cliente: Ana" in m.outros[-1]


async def test_aprovacao_na_primeira_onda_segura_a_segunda(store, banco, ana, monkeypatch):
    monkeypatch.setattr(Triagem, "decidir", decidir(("pix", "conta"), {"conta": ["pix"]}))
    m = modelo(
        [AIMessage("Ana, abri o pedido de devolução do Pix de R$ 1.500,00. Seu saldo é R$ 3.240,55.")],
        pix=[
            chamada("solicitar_devolucao_med", transacao_id="p-2001", motivo="golpe"),
            AIMessage("Ana, abri o pedido de devolução do Pix de R$ 1.500,00."),
        ],
        conta=[chamada("consultar_saldo"), AIMessage("Seu saldo é R$ 3.240,55.")],
    )
    grafo = montar_grafo(modelo=m, banco=banco, store=store, checkpointer=InMemorySaver())
    entrada = {"messages": [HumanMessage("pede a devolução do pix de 1500 e me diz como fica meu saldo")]}
    await grafo.ainvoke(entrada, config("t12"), context=ana)

    (pausa,) = (await grafo.aget_state(config("t12"))).interrupts
    assert pausa.value["action_requests"][0]["name"] == "solicitar_devolucao_med"
    assert "conta" not in m.sistemas  # a segunda onda espera a aprovação

    await grafo.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config("t12"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t12"))).interrupts
    assert pausa.value["tipo"] == "revisao"
    assert "abri o pedido de devolução" in m.sistemas["conta"][0]


async def test_acao_corrigida_roda_com_os_dados_do_atendente(montar, store, banco, ana):
    grafo = montar(
        [chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"), AIMessage("Ana, bloqueei o cartão 1937.")]
    )
    await grafo.ainvoke({"messages": [HumanMessage("Perdi meu cartão de débito")]}, config("t10"), context=ana)
    corrigida = {"name": "bloquear_cartao", "args": {"final_cartao": "1937", "motivo": "perdi"}}
    await grafo.ainvoke(
        Command(resume={"decisions": [{"type": "edit", "edited_action": corrigida}]}), config("t10"), context=ana
    )

    registro = RegistroNoStore(store)
    assert registro.buscar("c-001", "bloqueio", "1937") is not None
    assert registro.buscar("c-001", "bloqueio", "4821") is None
    assert banco.buscar_cliente("c-001").cartao("4821").status == "ativo"


async def test_modelo_fora_do_ar_passa_a_vez_ao_proximo_da_fila(store, banco, ana):
    reserva = modelo(
        [
            chamada("SaidaDaTriagem", categorias=["conta"], motivo="Pergunta sobre o pacote."),  # a triagem
            AIMessage("Ana, seu pacote é o Essencial."),  # o especialista
        ]
    )
    grafo = montar_grafo(
        modelo=ModeloForaDoAr(messages=iter(())),
        reservas=[reserva],
        banco=banco,
        store=store,
        checkpointer=InMemorySaver(),
    )
    await grafo.ainvoke({"messages": [HumanMessage("Qual é a tarifa do meu pacote?")]}, config("t10"), context=ana)

    (pausa,) = (await grafo.aget_state(config("t10"))).interrupts
    assert (pausa.value["destinos"], pausa.value["triagem_por"]) == (["conta"], "modelo")
    assert pausa.value["sugestao"] == "Ana, seu pacote é o Essencial."


async def test_boas_vindas_no_meio_da_conversa_sem_novo_ola(montar, ana):
    grafo = montar()
    await grafo.ainvoke({"messages": [HumanMessage("oi")]}, config("t-oi"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-oi"))).interrupts
    assert pausa.value["sugestao"].startswith("Olá, Ana!")

    await grafo.ainvoke(Command(resume={"acao": "aprovar"}), config("t-oi"), context=ana)
    await grafo.ainvoke({"messages": [HumanMessage("bom dia")]}, config("t-oi"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-oi"))).interrupts
    # quem já está conversando não recebe outro "Olá" ("esquece", "obrigado")
    assert pausa.value["sugestao"].startswith("Certo, Ana.")


async def test_pedido_fora_do_escopo_vira_aviso_fixo_no_fim(montar, ana, monkeypatch):
    grafo = montar([AIMessage("Ana, seu saldo disponível é de R$ 2.350,00.")])
    decisao = Decisao(("conta",), "modelo", "Teste.", {}, "investimentos")

    async def decidir_(self, mensagens):
        return decisao

    monkeypatch.setattr(Triagem, "decidir", decidir_)
    entrada = {"messages": [HumanMessage("meu saldo e opções de investimento")]}
    await grafo.ainvoke(entrada, config("t-fora"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-fora"))).interrupts
    assert pausa.value["sugestao"] == (
        "Ana, seu saldo disponível é de R$ 2.350,00.\n\nO pedido sobre investimentos não é atendido por este canal."
    )


async def test_aviso_fora_do_escopo_nao_se_repete(montar, ana, monkeypatch):
    texto = "Ana, seu saldo disponível é de R$ 2.350,00. Investimentos não são atendidos por este canal."
    grafo = montar([AIMessage(texto)])

    async def decidir_(self, mensagens):
        return Decisao(("conta",), "modelo", "Teste.", {}, "investimentos")

    monkeypatch.setattr(Triagem, "decidir", decidir_)
    await grafo.ainvoke({"messages": [HumanMessage("saldo e investimentos")]}, config("t-avisado"), context=ana)
    (pausa,) = (await grafo.aget_state(config("t-avisado"))).interrupts
    assert pausa.value["sugestao"] == texto
