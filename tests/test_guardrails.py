from copiloto.guardrails import citacoes_sem_base, mascarar


def test_mascara_cartao_e_mantem_os_quatro_ultimos():
    assert mascarar("meu cartão 4111 1111 1111 4821 sumiu") == "meu cartão **** 4821 sumiu"


def test_mascara_cpf_com_e_sem_pontos():
    assert mascarar("CPF 123.456.789-09 ou 12345678909") == "CPF ***.***.***-** ou ***.***.***-**"


def test_nao_mexe_em_valor_nem_telefone():
    texto = "paguei R$ 1.500,00, meu telefone é 11 98765-4321"
    assert mascarar(texto) == texto


def test_citacao_inventada_vira_alerta():
    consultado = ["[cartoes/Contestação de compra não reconhecida] O cliente pode contestar em até 90 dias."]
    resposta = (
        "Prazo de 90 dias [cartoes/Contestação de compra não reconhecida] e crédito em 2 dias [Regulamento, item 4.2]."
    )
    assert citacoes_sem_base(resposta, consultado) == ["Regulamento, item 4.2"]
    assert citacoes_sem_base("Sem citação nenhuma.", []) == []
