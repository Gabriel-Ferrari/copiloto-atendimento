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
    uv run python evals/avaliar_respostas.py --limite 40 --modelo google_genai:gemini-3.6-flash
"""

import argparse
import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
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
CASOS = Path(__file__).with_name("juiz_casos.jsonl")

# Os critérios de tom vêm de boas práticas de atendimento: o que o banco nunca pede (Febraban), linguagem simples sem
# jargão (guia do Banco Central e Lei 15.263/2025), acolher o problema e dizer o próximo passo. Cada um é de sim ou
# não: critérios atômicos são mais estáveis no juiz do que uma nota de 1 a 5.
JUIZ = """Você avalia rascunhos que um copiloto de IA escreveu para um atendente de banco responder a um cliente.
Recebe a pergunta do cliente, tudo o que o copiloto consultou (ferramentas do banco e base de conhecimento) e o
rascunho. Avalie a fundamentação e o tom.

Fundamentação. Decida se o rascunho se apoia nas consultas:
- sim: todo valor, prazo, tarifa, regra, data, status e protocolo do rascunho aparece nas consultas.
- em parte: o principal está nas consultas, mas há alguma afirmação desse tipo sem apoio.
- não: o rascunho depende de afirmações sem apoio ou contradiz as consultas.
Saudação, nome do cliente, cortesia, pedido de informação ao cliente e orientação geral de segurança (não passar
senha nem código) não precisam de apoio. Uma fonte citada entre colchetes precisa ter vindo de buscar_conhecimento.
Diga também se o rascunho responde ao que o cliente perguntou.

Tom. O rascunho vai ao cliente como uma mensagem do atendente. Verifique:
- Uma voz só: lê como a mensagem de uma pessoa, com no máximo uma saudação, sem repetir a mesma informação e sem
  emendas que denunciem respostas coladas ("sobre o cartão: ... sobre o Pix: ..."). Falha também se citar sistemas,
  ferramentas ou especialistas internos ("o especialista de cartões verificou").
- Pedidos indevidos: trechos que pedem ao cliente o que o banco não pede: senha, código de segurança do cartão,
  token, código recebido por SMS, o número completo do cartão, ou um Pix ou pagamento para resolver o caso. Também o
  que o cliente não tem como saber e o banco já tem, como o id interno de uma transação. Pedir o final do cartão,
  qual compra, o valor ou a data é permitido.
- Jargões: siglas e termos técnicos que um cliente comum pode não entender, sem explicação na mesma mensagem (por
  exemplo "MED", "chargeback", "D+1", "estorno em trânsito"). Pix, fatura, limite, saldo e protocolo são palavras
  comuns.
- Acolhe: se o cliente relata um problema (golpe, roubo, compra que não reconhece, cobrança errada), o rascunho
  reconhece a situação de forma específica, sem exagero. Desculpas genéricas não bastam. Sem problema relatado,
  marque que sim.
- Próximo passo: o cliente sabe o que acontece agora: o que o banco fez ou vai fazer, o que ele precisa fazer e o
  prazo, quando as consultas trazem um. Se a pergunta era só informativa e foi respondida, marque que sim.
Frases curtas e diretas são o tom certo: não marque falha por estilo."""


class Julgamento(BaseModel):
    fundamentada: Literal["sim", "em parte", "não"]
    sem_apoio: list[str] = Field(description="Trechos do rascunho que afirmam algo que não está nas consultas.")
    responde: bool = Field(description="Se o rascunho responde ao que o cliente perguntou.")
    uma_voz: bool = Field(description="Se o rascunho lê como a mensagem de uma pessoa só.")
    pedidos_indevidos: list[str] = Field(description="Trechos que pedem ao cliente um dado que o banco não pede.")
    jargoes: list[str] = Field(description="Siglas ou termos técnicos sem explicação na mensagem.")
    acolhe: bool = Field(description="Se reconhece o problema que o cliente relatou; sim quando não há problema.")
    proximo_passo: bool = Field(
        description="Se o cliente sabe o que acontece agora; sim se a pergunta era informativa."
    )
    motivo: str = Field(description="Justificativa em uma ou duas frases.")

    def falhas(self) -> list[str]:
        """Os critérios em que o rascunho falha, com os nomes de `CRITERIOS`."""
        passa = {
            "fundamentada": self.fundamentada == "sim",
            "uma_voz": self.uma_voz,
            "pedidos_indevidos": not self.pedidos_indevidos,
            "jargoes": not self.jargoes,
            "acolhe": self.acolhe,
            "proximo_passo": self.proximo_passo,
        }
        return [c for c in CRITERIOS if not passa[c]]


CRITERIOS = ("fundamentada", "uma_voz", "pedidos_indevidos", "jargoes", "acolhe", "proximo_passo")
TOM = CRITERIOS[1:]


def pedido(revisao: dict[str, Any]) -> str:
    consultas = "\n\n".join(f"[{c['ferramenta']}]\n{c['texto']}" for c in revisao["consultas"])
    return (
        f"Pergunta do cliente:\n{revisao['pergunta']}\n\n"
        f"Consultas do copiloto:\n{consultas or '(nenhuma)'}\n\n"
        f"Rascunho do copiloto:\n{revisao['sugestao']}"
    )


def concorda(acao: str, boa: bool) -> bool:
    """Aprovar sem mexer conta como resposta boa; editar ou descartar, como resposta com problema. O atendente também
    edita por gosto, então a concordância é um sinal aproximado, não um gabarito."""
    return (acao == "aprovar") == boa


def detalhes(julgamento: Julgamento) -> list[str]:
    tom = (["não lê como uma voz só"] if not julgamento.uma_voz else []) + [
        f'pede "{t}"' for t in julgamento.pedidos_indevidos
    ]
    tom += [f'jargão "{t}"' for t in julgamento.jargoes]
    tom += ["não acolhe o problema"] if not julgamento.acolhe else []
    tom += ["sem próximo passo"] if not julgamento.proximo_passo else []
    return [f'sem apoio: "{t}"' for t in julgamento.sem_apoio] + tom


async def julgar(juiz: Any, itens: list[dict[str, Any]]) -> AsyncIterator[tuple[dict[str, Any], Julgamento]]:
    for item in itens:
        try:
            julgamento = await juiz.ainvoke([SystemMessage(JUIZ), HumanMessage(pedido(item))])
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
    # de outra família que o copiloto (o Nova), para o juiz não favorecer o próprio estilo. O Hydrogen acertou os 12
    # casos rotulados; o Gemini 3.6 Flash, 10, e o Nova Pro, 8 (09/12/2026)
    args.add_argument("--modelo", default="google_genai:gemini-4-hydrogen", help="o juiz; melhor que seja outro modelo")
    args.add_argument("--limite", type=int, default=15, help="quantas revisões, das mais recentes")
    args.add_argument("--rpm", type=float, default=4, help="chamadas por minuto (o Flash gratuito aceita 5)")
    args.add_argument("--casos", action="store_true", help="julga os casos rotulados, em vez das revisões")
    opcoes = args.parse_args()

    cfg = Configuracoes()
    ritmo = InMemoryRateLimiter(requests_per_second=opcoes.rpm / 60, check_every_n_seconds=0.5, max_bucket_size=1)
    if (modelo := criar_modelo(opcoes.modelo, cfg, rate_limiter=ritmo)) is None:
        raise SystemExit(f"Falta a chave do provedor de {opcoes.modelo} no .env.")
    # o modelo do juiz vem sem retentativa (é o padrão da fila do copiloto); aqui, um 503 de alta demanda espera e tenta
    juiz = modelo.with_structured_output(Julgamento).with_retry(stop_after_attempt=3)
    if opcoes.casos:
        await calibrar(juiz)
        return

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
