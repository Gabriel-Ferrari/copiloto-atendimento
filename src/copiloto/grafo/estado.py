from typing import Annotated, Any, NotRequired, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import MessagesState


def juntar_partes(atuais: dict[str, Any] | None, novas: dict[str, Any] | None) -> dict[str, Any]:
    """Os especialistas rodam em paralelo e cada um devolve a sua parte. None (a triagem, a cada mensagem) zera."""
    return {} if novas is None else {**(atuais or {}), **novas}


class Estado(MessagesState):
    """`messages` é a conversa com o cliente: só as mensagens dele e as respostas que o atendente enviou.
    O raciocínio e as ferramentas de cada especialista ficam no subgrafo dele."""

    destinos: NotRequired[list[str]]  # os assuntos da mensagem, na ordem da triagem
    espera: NotRequired[dict[str, list[str]]]  # assunto → os assuntos que respondem antes dele (as ondas)
    triagem_por: NotRequired[str]
    motivo: NotRequired[str]
    # assunto → o que o especialista escreveu, o que consultou e o contexto do cliente que ele recebeu
    partes: NotRequired[Annotated[dict[str, Any], juntar_partes]]
    sugestao: NotRequired[str | None]  # as partes juntadas, na ordem da triagem
    alertas: NotRequired[list[str]]  # o que a revisão do atendente precisa olhar com mais cuidado
    consultas: NotRequired[list[dict[str, str]]]  # ferramenta e texto do que os especialistas desta mensagem leram
    fora_do_escopo: NotRequired[str]  # o pedido que este canal não atende, ao lado dos atendidos; vazio se não houver


class Pedido(TypedDict):
    """O que o despacho manda a cada especialista (Send): a conversa, todos os assuntos da mensagem e o que os
    assuntos que ele esperava já responderam nesta mensagem."""

    messages: list[AnyMessage]
    destinos: list[str]
    anteriores: NotRequired[dict[str, str]]  # assunto → texto da resposta dele
    fora_do_escopo: NotRequired[str]  # o especialista não responde essa parte: o aviso entra fixo no juntar
