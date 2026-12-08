"""Avalia a triagem contra um conjunto de referência (evals/triagem.jsonl), com o modelo de verdade.

Rode antes e depois de mexer no prompt, nas descrições dos especialistas ou nas regras:
    uv run python evals/avaliar_triagem.py
"""

import asyncio
import json
from collections import Counter
from pathlib import Path

from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langgraph.store.memory import InMemoryStore

from copiloto.agentes.especialistas import especialistas_do_banco
from copiloto.agentes.triagem import Triagem
from copiloto.config import Configuracoes
from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.memoria.registro import RegistroDeAcoes

CASOS = Path(__file__).with_name("triagem.jsonl")


async def main() -> None:
    cfg = Configuracoes()
    # o plano gratuito aceita 15 chamadas por minuto: 12 por minuto deixa folga para a tela aberta ao lado
    ritmo = InMemoryRateLimiter(requests_per_second=0.2, max_bucket_size=1)
    modelo = init_chat_model(cfg.modelo, google_api_key=cfg.google_api_key.get_secret_value(), rate_limiter=ritmo)
    especialistas = especialistas_do_banco(BancoEmMemoria.do_arquivo(), RegistroDeAcoes(InMemoryStore()))
    triagem = Triagem(modelo, especialistas)

    casos = [json.loads(linha) for linha in CASOS.read_text(encoding="utf-8").splitlines() if linha.strip()]
    decisoes = await asyncio.gather(*(triagem.decidir([HumanMessage(c["texto"])]) for c in casos))

    total, certos = Counter(), Counter()
    for caso, decisao in zip(casos, decisoes, strict=True):
        ok = decisao.destino == caso["esperado"]
        grupo = caso.get("grupo", "base")
        total[grupo] += 1
        certos[grupo] += ok
        marca = "ok  " if ok else "ERRO"
        print(f"{marca} [{decisao.por:6}] {caso['esperado']:11} -> {decisao.destino:11} {caso['texto']}")
    acertos = sum(certos.values())
    por_regra = sum(d.por == "regra" for d in decisoes)
    print(f"\nAcerto: {acertos}/{len(casos)} ({acertos / len(casos):.0%}). Decididos por regra: {por_regra}.")
    print("Por grupo: " + ", ".join(f"{g} {certos[g]}/{n}" for g, n in total.items()))


if __name__ == "__main__":
    asyncio.run(main())
