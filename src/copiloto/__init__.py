"""Copiloto de atendimento bancário: agentes em LangGraph que preparam a resposta e o atendente aprova."""

import logging


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("copiloto.api.app:app", host="127.0.0.1", port=8000)
