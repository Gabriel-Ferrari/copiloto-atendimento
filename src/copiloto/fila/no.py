"""O nó do especialista no modo remoto: o mesmo contrato do `no_especialista`, com o agente rodando num worker."""

from dataclasses import asdict

from langgraph.config import get_config, get_stream_writer
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from copiloto.dominio import Contexto
from copiloto.fila.transporte import Transporte, pedido_para_json
from copiloto.grafo.estado import Pedido


def no_especialista_remoto(assunto: str, transporte: Transporte):
    async def especialista(pedido: Pedido, runtime: Runtime[Contexto]) -> dict:
        configuravel = get_config()["configurable"]
        # a tarefa do nó (checkpoint_ns) se repete quando ele roda de novo (retomada, retentativa) e muda a cada
        # mensagem: é a conversa do agente no worker
        conversa = f"{configuravel['thread_id']}:{configuravel['checkpoint_ns']}"
        corpo = {
            "assunto": assunto,
            "conversa": conversa,
            "contexto": asdict(runtime.context),
            "pedido": pedido_para_json(pedido),
        }
        # os passos, o rascunho e o consumo do agente no worker chegam antes da resposta: vão para o stream do grafo,
        # e a API os trata como os do subgrafo no modo local
        escrever = get_stream_writer()
        passo, decisoes = 0, None
        while True:
            resposta = await transporte.pedir({**corpo, "passo": passo, "decisoes": decisoes}, escrever)
            if "pausa" not in resposta:
                return {"partes": {assunto: resposta["parte"]}}
            # a pausa do agente vira pausa do grafo, no formato do HumanInTheLoopMiddleware que a API já entende. Ao
            # retomar, o nó refaz as pausas em ordem e o interrupt devolve a decisão de cada uma; as respostas
            # guardadas no Redis evitam pedir ao worker o que ele já respondeu
            decisoes = interrupt(resposta["pausa"])
            passo += 1

    return especialista
