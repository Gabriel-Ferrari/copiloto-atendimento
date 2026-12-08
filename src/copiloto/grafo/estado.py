from typing import NotRequired

from langgraph.graph import MessagesState


class Estado(MessagesState):
    """`messages` é a conversa com o cliente: só as mensagens dele e as respostas que o atendente enviou.
    O raciocínio e as ferramentas de cada especialista ficam no subgrafo dele."""

    destinos: NotRequired[list[str]]  # os assuntos da mensagem, na ordem da triagem
    fila: NotRequired[list[str]]  # os que faltam; o primeiro é o especialista que está respondendo agora
    triagem_por: NotRequired[str]
    motivo: NotRequired[str]
    sugestao: NotRequired[str | None]  # com mais de um assunto, cada especialista completa a do anterior
    alertas: NotRequired[list[str]]  # o que a revisão do atendente precisa olhar com mais cuidado
    consultas: NotRequired[list[dict[str, str]]]  # ferramenta e texto do que os especialistas desta mensagem leram
