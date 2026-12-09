import pytest

from copiloto.consumo import custo_em_dolares


def test_custo_desconta_o_cache_e_ignora_modelo_sem_preco():
    uso = {
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "total_tokens": 1_000_000,
        "input_token_details": {"cache_read": 500_000},
    }
    assert custo_em_dolares("global.amazon.nova-2-lite-v1:0", uso) == pytest.approx(0.15 + 0.0375)
    assert custo_em_dolares("modelo-sem-preco", uso) is None
