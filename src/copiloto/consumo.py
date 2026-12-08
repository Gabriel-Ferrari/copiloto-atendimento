"""Tokens e custo estimado de cada atendimento, somados a cada execução do grafo.

Conta as chamadas ao modelo de chat (triagem e especialistas). Os embeddings da memória e da base de
conhecimento ficam de fora.
"""

from typing import Any

from langchain_core.messages.ai import UsageMetadata
from langgraph.store.base import BaseStore

NS_CONSUMO = ("consumo",)

# US$ por milhão de tokens: entrada, entrada lida do cache e saída (que já inclui o raciocínio).
# Nível pago da API do Gemini em 12/2026 (ai.google.dev/gemini-api/docs/pricing); o nível gratuito não cobra.
# Claude: API da Anthropic em 12/2026 (claude.com/pricing), sem nível gratuito; preço para pedidos de até 100 mil tokens.
# shortcut: preços do Bedrock (perfil global) tirados de agregadores, não da AWS; conferir em aws.amazon.com/bedrock/pricing
PRECOS = {
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "claude-haiku-5-5": (0.10, 0.01, 0.50),
    "global.anthropic.claude-haiku-5-5": (0.10, 0.01, 0.50),
    "global.amazon.nova-2-lite-v1:0": (0.30, 0.075, 2.50),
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
