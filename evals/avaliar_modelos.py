"""Compara modelos no atendimento inteiro: cada um atende as mesmas conversas, sozinho, e o juiz julga as sugestões.

A triagem (avaliar_triagem.py) mede só para onde vai o pedido. Aqui entram as ferramentas, a redação e os guardrails:
aparece o modelo que consulta errado, inventa um valor, sai do formato ou demora. As ações sensíveis são aprovadas,
como faria o atendente, até a revisão da resposta. É o que ordena a fila de modelos (`modelos_reserva` em config.py).
    uv run python evals/avaliar_modelos.py bedrock_converse:zai.glm-5 bedrock_converse:deepseek.v3.2
"""

import argparse
import asyncio
import time
from typing import Any

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from copiloto.api.eventos import config_do, executar, retomada
from copiloto.config import Configuracoes
from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dependencias import criar_embeddings, criar_modelo
from copiloto.dominio import Contexto
from copiloto.grafo.montagem import montar_grafo
from copiloto.grafo.nos import registro_da_revisao
from copiloto.juiz import Julgamento, mensagens
from copiloto.memoria.conhecimento import carregar_conhecimento

# (cliente, primeira mensagem): ações sensíveis, base de conhecimento, consultas, vários assuntos e fora do escopo
CONVERSAS = [
    ("c-001", "Perdi meu cartão final 4821, pode bloquear?"),
    ("c-001", "Caí num golpe do Pix ontem, como faço pra ter o dinheiro de volta?"),
    ("c-002", "Qual o limite disponível do meu cartão?"),
    ("c-003", "Quanto tenho de saldo e quanto pago de tarifa no meu pacote?"),
    ("c-001", "Não reconheço uma compra no cartão, quero contestar"),
    ("c-002", "Quero aumentar meu limite do Pix à noite e saber meu saldo"),
    ("c-003", "Me ajuda a investir num CDB? E qual o limite do meu cartão?"),
    ("c-001", "Agendei um Pix sem querer, dá pra cancelar? Em quanto tempo cai?"),
]
ATENDENTE = "atendente-avaliacao"


async def atender(grafo: Any, conversa: int, cliente: str, texto: str) -> dict[str, Any]:
    """Até a revisão: aprova cada ação sensível pedida no caminho. Devolve o registro da revisão, ou o erro."""
    atendimento = f"modelos-{conversa}"
    contexto = Contexto(cliente_id=cliente, atendente_id=ATENDENTE)
    entrada: Any = {"messages": [HumanMessage(texto)]}
    for _ in range(4):  # cada volta é uma pausa: ações e, por fim, a revisão
        pendente = None
        async for evento in executar(grafo, entrada, contexto, atendimento):
            if evento.event == "erro":
                return {"erro": evento.data["mensagem"]}
            if evento.event == "pendente":
                pendente = evento.data
        if pendente is None:
            return {"erro": "terminou sem revisão"}
        if pendente["tipo"] == "revisao":
            estado = (await grafo.aget_state(config_do(atendimento))).values
            return registro_da_revisao(estado, {"acao": "aprovar"})
        entrada = Command(resume=retomada([(a, {"type": "approve"}) for a in pendente["acoes"]]))
    return {"erro": "pausas demais"}


async def base(cfg: Configuracoes) -> InMemoryStore:
    """Um store por modelo: a memória do cliente que um grava não aparece para o outro."""
    store = InMemoryStore(index={"embed": criar_embeddings(cfg), "dims": cfg.dimensoes_embeddings})
    await carregar_conhecimento(store)
    return store


async def avaliar(nome: str, store: InMemoryStore, juiz: Any) -> str:
    grafo = montar_grafo(
        modelo=criar_modelo(nome), banco=BancoEmMemoria.do_arquivo(), store=store, checkpointer=InMemorySaver()
    )
    linhas, boas, alertas, erros, segundos = [], 0, 0, 0, 0.0
    for i, (cliente, texto) in enumerate(CONVERSAS):
        inicio = time.monotonic()
        registro = await atender(grafo, i, cliente, texto)
        segundos += time.monotonic() - inicio
        if "erro" in registro:
            erros += 1
            linhas.append(f"  ERRO  {texto[:50]}: {registro['erro'][:80]}")
            continue
        alertas += len(registro["alertas"])
        try:
            julgamento: Julgamento | None = await juiz.ainvoke(mensagens(registro))
        except Exception as erro:
            julgamento = None
            linhas.append(f"  juiz falhou: {str(erro)[:80]}")
        falhas = julgamento.falhas() if julgamento else ["sem julgamento"]
        boas += not falhas
        marca = "boa " if not falhas else "    "
        linhas.append(
            f"  {marca}  {texto[:50]:50} falhas: {', '.join(falhas) or '-'}; alertas: {len(registro['alertas'])}"
        )
    resumo = (
        f"{nome}: {boas}/{len(CONVERSAS)} sem falha no juiz, {alertas} alertas dos guardrails, {erros} erros, "
        f"{segundos / len(CONVERSAS):.0f} s por conversa"
    )
    return "\n".join([resumo, *linhas])


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    args.add_argument("modelos", nargs="+", help="os candidatos, cada um sozinho, sem reserva")
    # o mais certeiro na calibração (evals/avaliar_respostas.py --casos); melhor que não esteja entre os candidatos
    args.add_argument("--juiz", default="bedrock_converse:global.amazon.ergo-1.0")
    opcoes = args.parse_args()
    load_dotenv()  # a GOOGLE_API_KEY: o SDK do Gemini lê do ambiente
    cfg = Configuracoes(database_url=None)
    juiz = criar_modelo(opcoes.juiz).with_structured_output(Julgamento).with_retry(stop_after_attempt=3)
    stores = [await base(cfg) for _ in opcoes.modelos]  # um de cada vez: os embeddings têm limite por minuto
    for resultado in await asyncio.gather(*(avaliar(m, s, juiz) for m, s in zip(opcoes.modelos, stores, strict=True))):
        print(resultado, end="\n\n")


if __name__ == "__main__":
    asyncio.run(main())
