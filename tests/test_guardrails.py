from copiloto.guardrails import citacoes_sem_base, mascarar, pedidos_de_dado_sensivel, prazos_e_valores_sem_fonte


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


def test_prazo_mais_especifico_que_a_base_vira_alerta():
    consultado = ["[pix/MED] A devolução sai em até 7 dias."]
    assert prazos_e_valores_sem_fonte("O valor volta em 7 dias úteis.", consultado) == ["7 dias úteis"]
    assert prazos_e_valores_sem_fonte("O valor volta em até 7 dias.", consultado) == []


def test_prazo_e_valor_em_outro_formato_nao_alertam():
    consultado = ["p-2001 06/12 R$ 1.500,00 para Carlos M.", "Bloqueio cautelar por 72 horas."]
    resposta = "O Pix de R$ 1500 (1.500,00 reais) fica bloqueado por 72h."
    assert prazos_e_valores_sem_fonte(resposta, consultado) == []


def test_valor_que_nenhuma_consulta_trouxe_vira_alerta():
    consultado = ["Segunda via do cartão: R$ 25,00."]
    resposta = "A segunda via custa R$ 30,00 (ou 25 reais no app), e a entrega leva 10 dias."
    assert prazos_e_valores_sem_fonte(resposta, consultado) == ["10 dias", "R$ 30,00"]


def test_pedido_de_senha_ou_codigo_vira_alerta_mas_orientacao_nao():
    assert pedidos_de_dado_sensivel("Para ver o saldo, preciso da sua senha ou do número do cartão.") == ["senha"]
    assert pedidos_de_dado_sensivel("Me informe o CVV e o número completo do cartão.") == ["cvv"]
    assert pedidos_de_dado_sensivel("Nunca informe sua senha a ninguém, nem a quem diz ser do banco.") == []
    assert pedidos_de_dado_sensivel("Me confirme o final do cartão que você perdeu.") == []
