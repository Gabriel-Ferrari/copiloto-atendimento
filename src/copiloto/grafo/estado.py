from typing import NotRequired

from langgraph.graph import MessagesState


class Estado(MessagesState):
    """`messages` é a conversa com o cliente: só as mensagens dele e as respostas que o atendente enviou.
    O raciocínio e as ferramentas de cada especialista ficam no subgrafo dele."""

    destino: NotRequired[str]
    triagem_por: NotRequired[str]
    motivo: NotRequired[str]
    sugestao: NotRequired[str | None]
    alertas: NotRequired[list[str]]  # o que a revisão do atendente precisa olhar com mais cuidado
