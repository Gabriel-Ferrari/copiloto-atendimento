"""Compara modelos de embeddings na busca da base de conhecimento (evals/busca.jsonl), com as APIs de verdade.

Cada caso é uma pergunta no jeito do cliente e o trecho da base que deveria aparecer. A busca do copiloto devolve 3
trechos (`buscar_conhecimento`), então o que importa é o certo estar entre os 3; em primeiro é melhor ainda. Rode
antes de trocar o modelo de embeddings, que obriga a reindexar a base e a memória dos clientes:
    uv run python evals/avaliar_busca.py
"""

import asyncio
import json
from pathlib import Path

from langchain_aws import BedrockEmbeddings
from langchain_core.embeddings import Embeddings
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langgraph.store.memory import InMemoryStore

from copiloto.config import Configuracoes
from copiloto.memoria.conhecimento import NS, carregar_conhecimento

CASOS = Path(__file__).with_name("busca.jsonl")


def candidatos(cfg: Configuracoes) -> dict[str, tuple[Embeddings, int]]:
    google = cfg.google_api_key.get_secret_value()
    titan = "amazon.titan-embed-text-v2:0"
    return {
        "gemini-embedding-001 (768)": (
            GoogleGenerativeAIEmbeddings(
                model="gemini-embedding-001", google_api_key=google, output_dimensionality=768
            ),
            768,
        ),
        **{
            f"titan-embed-text-v2 ({d})": (BedrockEmbeddings(model_id=titan, model_kwargs={"dimensions": d}), d)
            for d in (1024, 512, 256)
        },
    }


async def main() -> None:
    casos = [json.loads(linha) for linha in CASOS.read_text(encoding="utf-8").splitlines() if linha.strip()]
    print(f"Casos: {len(casos)}.\n")
    for nome, (embeddings, dims) in candidatos(Configuracoes()).items():
        store = InMemoryStore(index={"embed": embeddings, "dims": dims})
        await carregar_conhecimento(store)
        no_topo = entre_3 = 0
        erros = []
        for caso in casos:
            achados = [i.value["fonte"] for i in await store.asearch(NS, query=caso["pergunta"], limit=3)]
            no_topo += achados[:1] == [caso["esperado"]]
            entre_3 += caso["esperado"] in achados
            if caso["esperado"] not in achados:
                erros.append(f"   fora dos 3: {caso['pergunta']} (veio {achados[0]})")
        print(f"{nome:28} em primeiro {no_topo}/{len(casos)}, entre os 3 {entre_3}/{len(casos)}")
        print("\n".join(erros))


if __name__ == "__main__":
    asyncio.run(main())
