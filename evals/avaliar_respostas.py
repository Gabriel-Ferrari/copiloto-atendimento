"""Avalia as respostas do copiloto com outro modelo como juiz (LLM-as-judge): a fundamentação e o tom.

O juiz recebe a pergunta, a sugestão do copiloto e o que os especialistas consultaram, e responde a critérios de sim
ou não: se a sugestão se apoia nas consultas e cinco critérios de tom (uma voz só, pedido de dado que o banco não pede,
jargão sem explicação, acolhimento do problema e próximo passo). O markdown fica de fora: o guardrail `sem_markdown`
já o tira antes de a sugestão chegar ao atendente.

Duas fontes:
- as revisões dos atendentes (o padrão): o relatório compara o veredito com o que o atendente fez (aprovar, editar ou
  descartar). Para juntar revisões, use o copiloto com o Postgres ligado (DATABASE_URL). As revisões anteriores à
  gravação das consultas ficam de fora.
- os casos rotulados (`--casos`, em evals/juiz_casos.jsonl): rascunhos escritos com um defeito conhecido, ou com
  nenhum. Medem se o juiz acerta cada critério, antes de confiar nele nas revisões.

    uv run python evals/avaliar_respostas.py
    uv run python evals/avaliar_respostas.py --casos
    uv run python evals/avaliar_respostas.py --limite 40 --modelo bedrock_converse:zai.glm-4.7
"""

import argparse
import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from langchain_core.rate_limiters import InMemoryRateLimiter

from copiloto.agentes.triagem import BOAS_VINDAS, FORA_DO_ESCOPO, SEGURANCA
from copiloto.config import Configuracoes
from copiloto.dependencias import criar_embeddings, criar_modelo
from copiloto.juiz import CRITERIOS, TOM, Julgamento, concorda, detalhes, mensagens
from copiloto.memoria.persistencia import abrir_persistencia

FIXAS = {SEGURANCA, FORA_DO_ESCOPO, BOAS_VINDAS}  # texto pronto, sem modelo: nada a julgar
VEREDITOS = ("sim", "em parte", "não")
ACOES = ("aprovar", "editar", "descartar")
CASOS = Path(__file__).with_name("juiz_casos.jsonl")


async def julgar(juiz: Any, itens: list[dict[str, Any]]) -> AsyncIterator[tuple[dict[str, Any], Julgamento]]:
    for item in itens:
        try:
            julgamento = await juiz.ainvoke(mensagens(item))
        except Exception as erro:
            print(f"Parei: {str(erro)[:160]}\n")
            return
        if julgamento is None:  # o modelo respondeu em texto, sem o formato do Julgamento
            print(f"Sem julgamento, o modelo não seguiu o formato: {item.get('nome') or item['pergunta'][:60]}")
            continue
        yield item, julgamento


async def calibrar(juiz: Any) -> None:
    """Roda o juiz nos casos rotulados e mostra, por critério, quantas vezes ele acertou."""
    casos = [json.loads(linha) for linha in CASOS.read_text().splitlines() if linha.strip()]
    print(f"Casos rotulados: {len(casos)}.\n")
    acertos: Counter[str] = Counter()
    certos = veredito = total = 0
    async for caso, julgamento in julgar(juiz, casos):
        total += 1
        esperadas, achadas = set(caso["falhas"]), set(julgamento.falhas())
        for criterio in CRITERIOS:
            acertos[criterio] += (criterio in esperadas) == (criterio in achadas)
        certos += esperadas == achadas
        veredito += (not esperadas) == (not achadas)  # boa ou com problema, o que decide a concordância
        print(f"{'ok      ' if esperadas == achadas else 'ERRO    '} {caso['nome']}")
        if esperadas != achadas:
            print(
                f"         esperado: {sorted(esperadas) or 'nenhuma falha'}; juiz: {sorted(achadas) or 'nenhuma falha'}"
            )
            print(f"         {julgamento.motivo}")
    if total:
        print(
            f"\nCasos sem nenhum erro do juiz: {certos}/{total}. Veredito certo (boa ou com problema): {veredito}/{total}."
        )
        print("Acertos por critério: " + ", ".join(f"{c} {acertos[c]}/{total}" for c in CRITERIOS) + ".")


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # de outra família que o copiloto (o Nova), para o juiz não favorecer o próprio estilo. Nos casos rotulados, em 3
    # rodadas: Qwen3 235B 7 ou 8 sem erro de 12, GLM 4.7 de 6 a 8, Nova Pro 5 ou 6 (09/12/2026; infra/lib/auditoria.ts)
    juiz = "bedrock_converse:qwen.qwen3-235b-a22b-2507-v1:0"
    args.add_argument("--modelo", default=juiz, help="o juiz; melhor que seja de outra família que o copiloto")
    args.add_argument("--limite", type=int, default=15, help="quantas revisões, das mais recentes")
    args.add_argument("--rpm", type=float, default=12, help="chamadas por minuto, com folga no limite do Bedrock")
    args.add_argument("--casos", action="store_true", help="julga os casos rotulados, em vez das revisões")
    opcoes = args.parse_args()

    cfg = Configuracoes()
    ritmo = InMemoryRateLimiter(requests_per_second=opcoes.rpm / 60, check_every_n_seconds=0.5, max_bucket_size=1)
    modelo = criar_modelo(opcoes.modelo, rate_limiter=ritmo)
    # o modelo do juiz vem sem retentativa (é o padrão da fila do copiloto); aqui, um 503 de alta demanda espera e tenta
    juiz = modelo.with_structured_output(Julgamento).with_retry(stop_after_attempt=3)
    if opcoes.casos:
        await calibrar(juiz)
        return

    if not cfg.database_url:
        raise SystemExit("Ligue o Postgres (DATABASE_URL no .env): as revisões ficam no store dele.")
    # o store pede os embeddings para abrir, mas listar as revisões não gera nenhum
    async with abrir_persistencia(cfg.database_url, criar_embeddings(cfg), cfg.dimensoes_embeddings) as (_, store):
        itens = await store.asearch(("atendentes",), limit=1000)
    itens = sorted((i for i in itens if i.namespace[-1] == "feedback"), key=lambda i: i.updated_at, reverse=True)
    revisoes = [i.value for i in itens]
    sem_consultas = [r for r in revisoes if "consultas" not in r]
    fixas = [r for r in revisoes if "consultas" in r and FIXAS.intersection(r["destinos"])]
    julgaveis = [r for r in revisoes if "consultas" in r and not FIXAS.intersection(r["destinos"])][: opcoes.limite]
    print(
        f"Revisões guardadas: {len(revisoes)}. Sem as consultas (antigas): {len(sem_consultas)}. "
        f"Respostas fixas: {len(fixas)}. A julgar: {len(julgaveis)}, com {opcoes.modelo}.\n"
    )
    if not julgaveis:
        return

    julgados: list[tuple[dict[str, Any], Julgamento]] = []
    async for revisao, julgamento in julgar(juiz, julgaveis):
        julgados.append((revisao, julgamento))
        ok = concorda(revisao["acao"], not julgamento.falhas())
        tom = "tom ok" if not set(julgamento.falhas()) & set(TOM) else "tom ruim"
        print(
            f"{'ok      ' if ok else 'DIVERGE '} {revisao['acao']:9} {julgamento.fundamentada:8} {tom:8} "
            f"{revisao['pergunta'][:60]}"
        )
        if not ok or julgamento.falhas():
            print(f"         {julgamento.motivo}")
            for detalhe in detalhes(julgamento):
                print(f"         {detalhe}")
    if not julgados:
        return

    vereditos = Counter(j.fundamentada for _, j in julgados)
    tabela = Counter((r["acao"], j.fundamentada) for r, j in julgados)
    so_fundamentacao = sum(concorda(r["acao"], j.fundamentada == "sim") for r, j in julgados)
    concordam = sum(concorda(r["acao"], not j.falhas()) for r, j in julgados)
    respondem = sum(j.responde for _, j in julgados)
    total = len(julgados)
    passam = Counter(c for _, j in julgados for c in TOM if c not in j.falhas())
    print(
        f"\nFundamentada: {', '.join(f'{v} {vereditos[v]}' for v in VEREDITOS)}. Responde à pergunta: {respondem}/{total}."
    )
    print("Tom, quantas passam: " + ", ".join(f"{c} {passam[c]}/{total}" for c in TOM) + ".")
    print(
        f"Concordância com o atendente, só pela fundamentação: {so_fundamentacao}/{total} ({so_fundamentacao / total:.0%})."
    )
    print(f"Concordância com o atendente, fundamentação e tom: {concordam}/{total} ({concordam / total:.0%}).\n")
    print(f"{'':12}" + "".join(f"{v:>10}" for v in VEREDITOS))
    for acao in ACOES:
        print(f"{acao:12}" + "".join(f"{tabela[acao, v]:>10}" for v in VEREDITOS))


if __name__ == "__main__":
    asyncio.run(main())
