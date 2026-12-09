"""Avalia a triagem contra um conjunto de referência (evals/triagem.jsonl), com o modelo de verdade.

Confere os assuntos e, nos casos com mais de um, quem espera quem ("espera"; sem ela, ninguém espera). Os casos com
"historico" são conversas de vários turnos: a triagem recebe as mensagens anteriores do cliente e do atendente, como
no atendimento, e só acerta se levar a conversa em conta ("sim", "e do Pix?").
Rode antes e depois de mexer no prompt, nas descrições dos especialistas ou nas regras:
    uv run python evals/avaliar_triagem.py
"""

import asyncio
import json
from collections import Counter
from pathlib import Path

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langgraph.store.memory import InMemoryStore

from copiloto.agentes.especialistas import especialistas_do_banco
from copiloto.agentes.triagem import Triagem
from copiloto.config import Configuracoes
from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dependencias import criar_modelo
from copiloto.ferramentas.conexao import ferramentas_diretas
from copiloto.memoria.registro import RegistroNoStore

CASOS = Path(__file__).with_name("triagem.jsonl")
PAPEIS = {"cliente": HumanMessage, "atendente": AIMessage}  # no grafo, a resposta enviada vira uma AIMessage


def conversa(caso: dict) -> list[AnyMessage]:
    """As mensagens anteriores do caso, em ordem, e a última mensagem do cliente."""
    return [PAPEIS[papel](texto) for papel, texto in caso.get("historico", [])] + [HumanMessage(caso["texto"])]


async def main() -> None:
    cfg = Configuracoes()
    # o Gemini gratuito aceita 15 chamadas por minuto: 12 por minuto deixa folga para a tela aberta ao lado
    ritmo = InMemoryRateLimiter(requests_per_second=0.2, max_bucket_size=1)
    if (modelo := criar_modelo(cfg.modelo, cfg, rate_limiter=ritmo)) is None:
        raise SystemExit(f"Falta a chave do provedor de {cfg.modelo}.")
    banco = BancoEmMemoria.do_arquivo()
    especialistas = especialistas_do_banco(ferramentas_diretas(banco, RegistroNoStore(InMemoryStore())), banco)
    triagem = Triagem(modelo, especialistas)

    casos = [json.loads(linha) for linha in CASOS.read_text(encoding="utf-8").splitlines() if linha.strip()]
    decisoes = await asyncio.gather(*(triagem.decidir(conversa(c)) for c in casos))

    total, certos = Counter(), Counter()
    dependencias = []  # com mais de um assunto: acertou também quem espera quem (sem "espera", ninguém espera)
    for caso, decisao in zip(casos, decisoes, strict=True):
        # um assunto: "esperado" é o destino; mais de um: a lista, em qualquer ordem
        esperado = caso["esperado"] if isinstance(caso["esperado"], list) else [caso["esperado"]]
        ok = set(decisao.destinos) == set(esperado)
        grupo = caso.get("grupo", "base")
        total[grupo] += 1
        certos[grupo] += ok
        marca = "ok  " if ok else "ERRO"
        antes = f"(depois de: {caso['historico'][-1][1][:50]}) " if caso.get("historico") else ""
        linha = f"{marca} [{decisao.por:6}] {'+'.join(esperado):14} -> {'+'.join(decisao.destinos):14} {antes}{caso['texto']}"
        if len(esperado) > 1:
            dependencias.append(decisao.espera == caso.get("espera", {}))
            linha += f"\n     espera {caso.get('espera', {})} -> {decisao.espera}{'' if dependencias[-1] else '  ERRO'}"
        print(linha)
    acertos = sum(certos.values())
    por_regra = sum(d.por == "regra" for d in decisoes)
    print(f"\nAcerto: {acertos}/{len(casos)} ({acertos / len(casos):.0%}). Decididos por regra: {por_regra}.")
    print("Por grupo: " + ", ".join(f"{g} {certos[g]}/{n}" for g, n in total.items()))
    print(f"Dependências, nos casos com mais de um assunto: {sum(dependencias)}/{len(dependencias)}.")


if __name__ == "__main__":
    asyncio.run(main())
