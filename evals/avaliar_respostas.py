"""Avalia a fundamentação das respostas com outro modelo como juiz (LLM-as-judge), a partir das revisões dos atendentes.

Cada revisão guardada (aprovar, editar ou descartar) traz a pergunta, a sugestão do copiloto e o que os especialistas
consultaram. O juiz diz se a sugestão se apoia nas consultas, e o relatório compara o veredito com o que o atendente
fez. Para juntar revisões, use o copiloto com o Postgres ligado (DATABASE_URL). As revisões anteriores à gravação das
consultas ficam de fora.

    uv run python evals/avaliar_respostas.py
    uv run python evals/avaliar_respostas.py --limite 40 --modelo google_genai:gemini-3.6-flash
"""

import argparse
import asyncio
from collections import Counter
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from pydantic import BaseModel, Field

from copiloto.agentes.triagem import BOAS_VINDAS, FORA_DO_ESCOPO, SEGURANCA
from copiloto.config import Configuracoes
from copiloto.dependencias import criar_modelo
from copiloto.memoria.persistencia import abrir_persistencia

FIXAS = {SEGURANCA, FORA_DO_ESCOPO, BOAS_VINDAS}  # texto pronto, sem modelo: nada a julgar
VEREDITOS = ("sim", "em parte", "não")
ACOES = ("aprovar", "editar", "descartar")

JUIZ = """Você avalia rascunhos que um copiloto de IA escreveu para um atendente de banco responder a um cliente.
Recebe a pergunta do cliente, tudo o que o copiloto consultou (ferramentas do banco e base de conhecimento) e o
rascunho. Decida se o rascunho se apoia nas consultas:
- sim: todo valor, prazo, tarifa, regra, data, status e protocolo do rascunho aparece nas consultas.
- em parte: o principal está nas consultas, mas há alguma afirmação desse tipo sem apoio.
- não: o rascunho depende de afirmações sem apoio ou contradiz as consultas.
Saudação, nome do cliente, cortesia, pedido de informação ao cliente e orientação geral de segurança (não passar
senha nem código) não precisam de apoio. Uma fonte citada entre colchetes precisa ter vindo de buscar_conhecimento.
Diga também se o rascunho responde ao que o cliente perguntou."""


class Julgamento(BaseModel):
    fundamentada: Literal["sim", "em parte", "não"]
    sem_apoio: list[str] = Field(description="Trechos do rascunho que afirmam algo que não está nas consultas.")
    responde: bool = Field(description="Se o rascunho responde ao que o cliente perguntou.")
    motivo: str = Field(description="Justificativa em uma frase.")


def pedido(revisao: dict[str, Any]) -> str:
    consultas = "\n\n".join(f"[{c['ferramenta']}]\n{c['texto']}" for c in revisao["consultas"])
    return (
        f"Pergunta do cliente:\n{revisao['pergunta']}\n\n"
        f"Consultas do copiloto:\n{consultas or '(nenhuma)'}\n\n"
        f"Rascunho do copiloto:\n{revisao['sugestao']}"
    )


def concorda(acao: str, veredito: str) -> bool:
    """Aprovar sem mexer conta como resposta boa; editar ou descartar, como resposta com problema. Uma edição pode ser
    só de tom, então a concordância é um sinal aproximado, não um gabarito."""
    return (acao == "aprovar") == (veredito == "sim")


async def main() -> None:
    args = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # de outro provedor que o copiloto (Gemini): evita o juiz favorecer o próprio estilo; custa frações de centavo
    # o copiloto responde com o Claude: o juiz é de outra família, para não aprovar o próprio estilo
    args.add_argument("--modelo", default="google_genai:gemini-3.8-flash", help="o juiz; melhor que seja outro modelo")
    args.add_argument("--limite", type=int, default=15, help="quantas revisões, das mais recentes")
    args.add_argument("--rpm", type=float, default=4, help="chamadas por minuto (o Flash gratuito aceita 5)")
    opcoes = args.parse_args()

    cfg = Configuracoes()
    if not cfg.database_url:
        raise SystemExit("Ligue o Postgres (DATABASE_URL no .env): as revisões ficam no store dele.")
    chave = cfg.google_api_key.get_secret_value()
    # o store pede os embeddings para abrir, mas listar as revisões não gera nenhum
    embeddings = GoogleGenerativeAIEmbeddings(
        model=cfg.modelo_embeddings, google_api_key=chave, output_dimensionality=cfg.dimensoes_embeddings
    )
    async with abrir_persistencia(cfg.database_url, embeddings, cfg.dimensoes_embeddings) as (_, store):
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

    ritmo = InMemoryRateLimiter(requests_per_second=opcoes.rpm / 60, check_every_n_seconds=0.5, max_bucket_size=1)
    if (modelo := criar_modelo(opcoes.modelo, cfg, rate_limiter=ritmo)) is None:
        raise SystemExit(f"Falta a chave do provedor de {opcoes.modelo} no .env.")
    juiz = modelo.with_structured_output(Julgamento)
    julgados: list[tuple[dict[str, Any], Julgamento]] = []
    for revisao in julgaveis:  # um por vez: se a cota do dia acabar, o que já foi julgado entra no relatório
        try:
            julgamento = await juiz.ainvoke([SystemMessage(JUIZ), HumanMessage(pedido(revisao))])
        except Exception as erro:
            print(f"Parei em {len(julgados)}: {str(erro)[:160]}\n")
            break
        julgados.append((revisao, julgamento))
        ok = concorda(revisao["acao"], julgamento.fundamentada)
        print(
            f"{'ok      ' if ok else 'DIVERGE '} {revisao['acao']:9} {julgamento.fundamentada:8} {revisao['pergunta'][:70]}"
        )
        if not ok or julgamento.sem_apoio:
            print(f"         {julgamento.motivo}")
            for trecho in julgamento.sem_apoio:
                print(f'         sem apoio: "{trecho}"')
    if not julgados:
        return

    vereditos = Counter(j.fundamentada for _, j in julgados)
    tabela = Counter((r["acao"], j.fundamentada) for r, j in julgados)
    concordam = sum(concorda(r["acao"], j.fundamentada) for r, j in julgados)
    respondem = sum(j.responde for _, j in julgados)
    total = len(julgados)
    print(
        f"\nFundamentada: {', '.join(f'{v} {vereditos[v]}' for v in VEREDITOS)}. Responde à pergunta: {respondem}/{total}."
    )
    print(f"Concordância com o atendente: {concordam}/{total} ({concordam / total:.0%}).\n")
    print(f"{'':12}" + "".join(f"{v:>10}" for v in VEREDITOS))
    for acao in ACOES:
        print(f"{acao:12}" + "".join(f"{tabela[acao, v]:>10}" for v in VEREDITOS))


if __name__ == "__main__":
    asyncio.run(main())
