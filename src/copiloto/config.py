"""Configurações lidas do ambiente ou do arquivo .env."""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    tavily_api_key: SecretStr | None = None
    # A fila de modelos (a tabela em infra/lib/modelos.ts, que é a mesma da AWS; um teste confere). Os do Bedrock usam
    # as credenciais da AWS (a role da tarefa, ou o `aws login` na máquina); os do Gemini, a GOOGLE_API_KEY do ambiente.
    modelo: str = "bedrock_converse:mistral.mistral-large-3-675b-instruct"
    # tentados em ordem quando o anterior falha (limite por minuto, alta demanda, saída fora do formato)
    modelos_reserva: str = ",".join(
        (
            "google_genai:gemini-3.5-flash-lite",
            "google_genai:gemini-3.1-flash-lite",
            "google_genai:gemini-4-hydrogen",
            "bedrock_converse:us.amazon.nova-pro-v1:0",
            "bedrock_converse:zai.glm-5",
            "bedrock_converse:zai.glm-4.7",
            "bedrock_converse:deepseek.v3.2",
            "bedrock_converse:global.amazon.nova-2-lite-v1:0",
        )
    )
    # Os embeddings não têm reserva: vetores de modelos diferentes não se comparam. O Titan v2 do Bedrock
    # (amazon.titan-embed-text-v2:0, 1024) empatou no eval da busca (evals/avaliar_busca.py). Trocar as dimensões
    # reindexa o store na partida (memoria/persistencia.py).
    modelo_embeddings: str = "gemini-embedding-001"
    dimensoes_embeddings: int = 768
    database_url: str | None = None
    # o login pelo Cognito, com o Google federado (infra/lib/login.ts); sem os três, a API roda sem login
    cognito_pool_id: str | None = None
    cognito_client_id: str | None = None  # o app do front: público, não é segredo
    cognito_dominio: str | None = None  # https://<prefixo>.auth.<região>.amazoncognito.com
    # mensagens por dia, no horário de Brasília; vazio é sem teto (o uso local). Na AWS, o link público tem teto.
    teto_diario_visitantes: int | None = None  # todos os visitantes juntos
    teto_diario_por_atendente: int | None = None  # cada visitante ou conta Google
    # Especialistas em workers atrás de filas: o pedido vai pelo SNS para a fila SQS do assunto e a resposta volta pelo
    # Redis. Desligado, rodam no processo do grafo. Os padrões são os do docker compose (`make filas`).
    especialistas_remotos: bool = False
    # o servidor MCP do banco em outro processo (`copiloto-mcp --http`); vazio, ele roda dentro da API e do worker
    mcp_url: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    # o ElastiCache Serverless só aceita cliente que fala o protocolo de cluster; o Redis do docker compose, não
    redis_cluster: bool = False
    fila_endpoint: str | None = "http://localhost:5000"  # o emulador (moto) das filas e da tabela; vazio é a AWS
    # o registro de ações no DynamoDB, com escrita condicional; vazio, ele fica no store (Postgres ou memória)
    tabela_acoes: str | None = None
    # o barramento do EventBridge da trilha de auditoria; vazio, os eventos vão para o log
    eventos_barramento: str | None = None
    fila_topico: str = "copiloto-pedidos"  # no emulador, o nome; na AWS, o ARN do tópico que o CDK criou
    fila_prefixo: str = "copiloto-"  # a fila de cada assunto é <prefixo><assunto>, com a DLQ <prefixo><assunto>-dlq
    fila_espera_segundos: float = 120  # quanto o nó espera o worker antes de desistir
