"""Rastreio distribuído com OpenTelemetry: um pedido da API até o worker que roda o especialista, num trace só.

Ligado só com `OTEL_EXPORTER_OTLP_ENDPOINT`. Na AWS, o coletor do ADOT roda ao lado do contêiner
(infra/lib/rastreio.ts) e manda os spans ao X-Ray; local, o Jaeger do `make rastreio`. O contexto atravessa a fila
dentro do próprio pedido (o campo `rastreio`, no formato W3C traceparent), e o worker continua o trace da API.
"""

import os
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any

from opentelemetry import propagate, trace

tracer = trace.get_tracer("copiloto")


def ligar_rastreio(servico: str, app: Any = None) -> None:
    """Com a `app` do FastAPI, cada pedido HTTP começa um trace. Sem ela (o worker), só continua o que veio da API: a
    leitura da fila, de 20 em 20 segundos, não vira trace."""
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    from opentelemetry.sdk.extension.aws.trace import AwsXRayIdGenerator
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, ParentBased

    provedor = TracerProvider(
        resource=Resource.create({"service.name": servico}),
        sampler=ParentBased(ALWAYS_ON if app else ALWAYS_OFF),
        id_generator=AwsXRayIdGenerator(),  # o X-Ray recusa trace sem o instante nos primeiros 32 bits
    )
    provedor.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))  # o endpoint vem da variável
    trace.set_tracer_provider(provedor)
    BotocoreInstrumentor().instrument()  # Bedrock, SNS, SQS, DynamoDB e EventBridge viram spans
    if app:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        # sem o health check do ALB (um trace a cada 30 s) e sem um span por evento do SSE (um por pedaço do rascunho)
        FastAPIInstrumentor.instrument_app(app, excluded_urls="api/saude", exclude_spans=["send", "receive"])


def contexto_atual() -> dict[str, str]:
    """O traceparent do span atual, para ir dentro do pedido; vazio sem rastreio."""
    portador: dict[str, str] = {}
    propagate.inject(portador)
    return portador


def continuar(corpo: Mapping[str, Any], nome: str) -> AbstractContextManager[trace.Span]:
    """O span do worker, filho do span da API que publicou o pedido."""
    return tracer.start_as_current_span(
        nome, context=propagate.extract(corpo.get("rastreio") or {}), kind=trace.SpanKind.CONSUMER
    )
