import pytest

from copiloto.consumo import custo_em_dolares


def test_custo_desconta_o_cache_e_ignora_modelo_sem_preco():
    uso = {
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "total_tokens": 1_000_000,
        "input_token_details": {"cache_read": 500_000},
    }
    assert custo_em_dolares("gemini-3.5-flash-lite", uso) == pytest.approx(0.15 + 0.015)
    assert custo_em_dolares("modelo-sem-preco", uso) is None
