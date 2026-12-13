# Atalhos. `make` sozinho sobe tudo local; `make help` lista o resto.
.PHONY: dev api front banco filas rastreio worker parar sessao-aws studio juiz check lint synth test segredo deploy deploy-google deploy-github destroy help

dev: banco sessao-aws web/node_modules ## sobe banco, API (8000) e front (4200) num terminal só; Ctrl+C para
	$(MAKE) -j2 api front

api: ## só a API em http://127.0.0.1:8000
	uv run copiloto

front: web/node_modules ## só o front em http://localhost:4200
	cd web && npm start

banco: ## Postgres com pgvector no Docker (porta 5433)
	docker compose up -d --wait

# O moto e o Redis ficam no perfil `filas` do docker compose: o `make banco` (e o `make dev`) não sobe os dois.
filas: ## emulador do SNS e do SQS (moto, porta 5000) e Redis (6379), para os especialistas em workers
	docker compose --profile filas up -d --wait moto redis

rastreio: ## Jaeger local (traces em http://localhost:16686); liga com OTEL_EXPORTER_OTLP_ENDPOINT no .env
	docker compose --profile rastreio up -d --wait jaeger

worker: filas sessao-aws ## worker dos especialistas (ASSUNTOS=pix,cartoes para só alguns); a API usa com ESPECIALISTAS_REMOTOS=true
	uv run copiloto-worker $(if $(ASSUNTOS),--assuntos $(ASSUNTOS))

parar: ## para o Postgres, o moto, o Redis e o Jaeger (API, front e worker param com Ctrl+C)
	docker compose --profile filas --profile rastreio stop

# A sessão do `aws login` expira: só abre o navegador quando ela venceu.
sessao-aws:
	@aws sts get-caller-identity >/dev/null 2>&1 || aws login

studio: sessao-aws ## abre o grafo no LangGraph Studio (langgraph dev, porta 2024)
	uv run langgraph dev --allow-blocking  # a montagem lê a base e o banco fictício do disco, sem async

juiz: sessao-aws ## roda o juiz (LLM-as-judge) nas revisões mais recentes guardadas no Postgres
	uv run python evals/avaliar_respostas.py

check: lint synth test ## o que o CI roda, antes de commitar

lint:
	uv run ruff check .
	uv run ruff format --check .
	cd infra && npx tsc

synth: web/node_modules infra/node_modules
	cd web && npx ng build
	cd infra && npx cdk synth --quiet -c googleClientId=exemplo.apps.googleusercontent.com  # o template com o Cognito, para os testes

test: web/node_modules
	uv run pytest
	cd web && npx ng test --watch=false

# Cria o segredo com as chaves do .env, ou atualiza se já existir; o comando não mostra as chaves.
# Depois de atualizar, a tarefa no ar só lê o valor novo quando reinicia (um deploy novo, por exemplo).
segredo: sessao-aws ## guarda GOOGLE_API_KEY, TAVILY_API_KEY e GOOGLE_CLIENT_SECRET do .env no Secrets Manager
	@if aws secretsmanager describe-secret --secret-id copiloto/chaves >/dev/null 2>&1; \
		then acao="put-secret-value --secret-id"; else acao="create-secret --name"; fi; \
	uv run python -c "import json; from dotenv import dotenv_values as v; e = v('.env'); \
		print(json.dumps({k: e.get(k) or '' for k in ('GOOGLE_API_KEY', 'TAVILY_API_KEY', 'GOOGLE_CLIENT_SECRET')}))" \
	| aws secretsmanager $$acao copiloto/chaves --secret-string file:///dev/stdin --query Name --output text

deploy: sessao-aws synth ## publica na AWS só com visitantes (uns 20 min na primeira vez)
	cd infra && npx cdk deploy Copiloto

deploy-google: sessao-aws synth ## publica na AWS com o login do Google (GOOGLE_CLIENT_ID do .env)
	cd infra && npx cdk deploy Copiloto -c googleClientId=$$(grep ^GOOGLE_CLIENT_ID ../.env | cut -d= -f2)

deploy-github: sessao-aws synth ## uma vez: a role que o GitHub Actions assume para publicar (OIDC, sem chave)
	cd infra && npx cdk deploy CopilotoGithub

destroy: sessao-aws ## apaga a stack na AWS (RDS, Fargate e ALB cobram por hora); o segredo fica
	cd infra && npx cdk destroy Copiloto

# Instala as dependências do Node só quando o package-lock.json muda.
web/node_modules infra/node_modules: %/node_modules: %/package-lock.json
	cd $* && npm ci
	@touch $@

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | expand -t 16
