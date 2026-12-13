"""Tokens e custo estimado de cada atendimento, somados a cada execução do grafo.

Conta as chamadas ao modelo de chat (triagem e especialistas). Os embeddings da memória e da base de
conhecimento ficam de fora.
"""

from typing import Any

from langchain_core.messages.ai import UsageMetadata
from langgraph.store.base import BaseStore

NS_CONSUMO = ("consumo",)

# US$ por milhão de tokens: entrada, entrada lida do cache e saída (que já inclui o raciocínio).
# Mistral Large 3 no Bedrock: US$ 0,50 e 1,50 (aws.amazon.com/bedrock/pricing, 12/2026), sem desconto de cache.
# Gemini: o nível pago (ai.google.dev/gemini-api/docs/pricing, 12/2026); o gratuito não cobra.
# Os outros da fila (GLM, DeepSeek) ficam sem preço: quando um deles responde, o painel mostra só os tokens.
# shortcut: preços do Bedrock (perfil global) tirados de agregadores, não da AWS; conferir em aws.amazon.com/bedrock/pricing
PRECOS = {
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "global.amazon.nova-2-lite-v1:0": (0.30, 0.075, 2.50),
    "mistral.mistral-large-3-675b-instruct": (0.50, 0.50, 1.50),
    "us.amazon.nova-pro-v1:0": (0.80, 0.20, 3.20),
}


def custo_em_dolares(modelo: str, uso: UsageMetadata) -> float | None:
    """None quando o modelo não está na tabela de preços."""
    if (preco := PRECOS.get(modelo)) is None:
        return None
    entrada, cache, saida = preco
    do_cache = uso.get("input_token_details", {}).get("cache_read", 0)
    return ((uso["input_tokens"] - do_cache) * entrada + do_cache * cache + uso["output_tokens"] * saida) / 1_000_000


async def consumo_do_atendimento(store: BaseStore, atendimento_id: str) -> dict[str, Any] | None:
    item = await store.aget(NS_CONSUMO, atendimento_id)
    return item.value if item else None


async def somar_consumo(store: BaseStore, atendimento_id: str, por_modelo: dict[str, UsageMetadata]) -> dict[str, Any]:
    """Acumula o uso de uma execução no total do atendimento. O custo vira None se algum modelo não tiver preço."""
    total = await consumo_do_atendimento(store, atendimento_id) or {
        "tokens_entrada": 0,
        "tokens_saida": 0,
        "custo_usd": 0.0,
    }
    for modelo, uso in por_modelo.items():
        custo = custo_em_dolares(modelo, uso)
        total = {
            "tokens_entrada": total["tokens_entrada"] + uso["input_tokens"],
            "tokens_saida": total["tokens_saida"] + uso["output_tokens"],
            "custo_usd": None if custo is None or total["custo_usd"] is None else total["custo_usd"] + custo,
        }
    await store.aput(NS_CONSUMO, atendimento_id, total, index=False)
    return total
