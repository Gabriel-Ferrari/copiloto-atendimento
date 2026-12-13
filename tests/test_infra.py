"""A infraestrutura na AWS, conferida no template que o `cdk synth` gera (infra/cdk.out)."""

import json
import re
from pathlib import Path

import pytest

from copiloto.config import Configuracoes

RAIZ = Path(__file__).resolve().parent.parent
TEMPLATE = RAIZ / "infra/cdk.out/Copiloto.template.json"
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # política gerenciada do CloudFront
# os especialistas que viram fila: a infra tem de acompanhar o código
ASSUNTOS = re.findall(r'nome="(\w+)"', (RAIZ / "src/copiloto/agentes/especialistas.py").read_text())


@pytest.fixture(scope="module")
def recursos() -> dict:
    if not TEMPLATE.exists():
        pytest.skip("template não existe: rode o synth (README, seção AWS)")
    return json.loads(TEMPLATE.read_text())["Resources"]


def do_tipo(recursos: dict, tipo: str) -> list[dict]:
    return [r["Properties"] for r in recursos.values() if r["Type"] == tipo]


def ids_do_tipo(recursos: dict, tipo: str) -> list[str]:
    return [i for i, r in recursos.items() if r["Type"] == tipo]


def conteiner(recursos: dict, nome: str = "web") -> dict:
    """O contêiner da API (`web`, o nome que o padrão do ECS dá) ou o do `worker`."""
    [definicao] = [
        c for t in do_tipo(recursos, "AWS::ECS::TaskDefinition") for c in t["ContainerDefinitions"] if c["Name"] == nome
    ]
    return definicao


def ambiente(recursos: dict, nome: str = "web") -> dict:
    return {e["Name"]: e["Value"] for e in conteiner(recursos, nome)["Environment"]}


def declaracoes_da_role(recursos: dict, nome: str) -> list[dict]:
    """Tudo o que a role de tarefa do contêiner pode fazer, somando as políticas presas a ela."""
    [role] = [
        t["TaskRoleArn"]["Fn::GetAtt"][0]
        for t in do_tipo(recursos, "AWS::ECS::TaskDefinition")
        if any(c["Name"] == nome for c in t["ContainerDefinitions"])
    ]
    return declaracoes(recursos, role)


def declaracoes(recursos: dict, role: str) -> list[dict]:
    return [
        d
        for p in do_tipo(recursos, "AWS::IAM::Policy")
        if {"Ref": role} in p["Roles"]
        for d in p["PolicyDocument"]["Statement"]
    ]


def filas_nomeadas(recursos: dict) -> list[str]:
    """As filas dos especialistas e as DLQs delas; as DLQs das Lambdas da trilha não têm nome fixo."""
    return [i for i in ids_do_tipo(recursos, "AWS::SQS::Queue") if "QueueName" in recursos[i]["Properties"]]


def funcao(recursos: dict, handler: str) -> dict:
    """A Lambda que roda o `handler` na imagem da API."""
    [f] = [
        p for p in do_tipo(recursos, "AWS::Lambda::Function") if p.get("ImageConfig", {}).get("Command") == [handler]
    ]
    return f


def acoes(declaracao: dict) -> list[str]:
    return declaracao["Action"] if isinstance(declaracao["Action"], list) else [declaracao["Action"]]


def test_vpc_sem_nat(recursos):
    assert not do_tipo(recursos, "AWS::EC2::NatGateway")


def test_banco_fora_da_internet_e_cifrado(recursos):
    [banco] = do_tipo(recursos, "AWS::RDS::DBInstance")
    assert banco["Engine"] == "postgres"
    assert banco["PubliclyAccessible"] is False
    assert banco["StorageEncrypted"] is True
    # a senha é gerada no Secrets Manager, nunca escrita no template
    assert "MasterUserPassword" in banco and "resolve:secretsmanager" in json.dumps(banco["MasterUserPassword"])


def test_load_balancer_interno_e_fechado_para_a_internet(recursos):
    [alb] = do_tipo(recursos, "AWS::ElasticLoadBalancingV2::LoadBalancer")
    assert alb["Scheme"] == "internal"
    regras = json.dumps(
        do_tipo(recursos, "AWS::EC2::SecurityGroup") + do_tipo(recursos, "AWS::EC2::SecurityGroupIngress")
    )
    assert "0.0.0.0/0" not in regras.replace('"CidrIp": "0.0.0.0/0", "Description": "Allow all outbound', "")
    # o ALB só escuta na 80: com match-viewer, o CloudFront tentaria a 443 e daria 504
    [origem] = do_tipo(recursos, "AWS::CloudFront::VpcOrigin")
    assert origem["VpcOriginEndpointConfig"]["OriginProtocolPolicy"] == "http-only"
    # só o security group que o CloudFront cria para o VPC origin entra no ALB, não a VPC inteira
    [entrada] = [r for r in do_tipo(recursos, "AWS::EC2::SecurityGroupIngress") if r["FromPort"] == 80]
    assert "SourceSecurityGroupId" in entrada and "CidrIp" not in entrada


def test_chaves_vem_do_secrets_manager_e_nao_do_template(recursos):
    definicao = conteiner(recursos)
    ambiente = {e["Name"]: e["Value"] for e in definicao["Environment"]}
    segredos = {s["Name"] for s in definicao["Secrets"]}
    assert {"GOOGLE_API_KEY", "TAVILY_API_KEY", "PGPASSWORD"} <= segredos
    assert not segredos & set(ambiente)
    # o link é público: sem teto, visitantes gastariam os créditos sem limite
    assert int(ambiente["TETO_DIARIO_VISITANTES"]) > 0 and int(ambiente["TETO_DIARIO_POR_ATENDENTE"]) > 0
    assert ambiente["MODELO"].startswith("bedrock_converse:")


def test_health_check_na_rota_que_nao_chama_o_modelo(recursos):
    [grupo] = do_tipo(recursos, "AWS::ElasticLoadBalancingV2::TargetGroup")
    assert grupo["HealthCheckPath"] == "/api/saude"


def _modelo_base(nome: str) -> str:
    """`bedrock_converse:us.amazon.nova-pro-v1:0` vira `amazon.nova-pro-v1:0`: o que aparece no ARN do modelo."""
    modelo = nome.removeprefix("bedrock_converse:")
    return modelo.split(".", 1)[1] if modelo.startswith(("us.", "global.")) else modelo


def _do_bedrock(fila: list[str]) -> list[str]:
    """Os modelos da fila que passam pela IAM; os do Gemini usam a chave do segredo."""
    return [_modelo_base(m) for m in fila if not m.startswith("google_genai:")]


def test_bedrock_so_para_a_fila_do_atendimento(recursos):
    # a política da API e do worker; o juiz da auditoria tem a dele (test_lambdas_da_trilha_com_menor_privilegio)
    [declaracao] = [d for d in declaracoes_da_role(recursos, "web") if "bedrock:InvokeModel" in acoes(d)]
    assert "*" not in declaracao["Resource"]
    cfg = Configuracoes(_env_file=None)
    modelos = _do_bedrock([cfg.modelo, *cfg.modelos_reserva.split(",")])
    recursos_da_api = [json.dumps(r) for r in declaracao["Resource"]]
    assert all(any(m in r for m in modelos) for r in recursos_da_api)  # nenhum modelo além da fila
    assert all(any(f"foundation-model/{m}" in r for r in recursos_da_api) for m in modelos)


def test_a_fila_da_aws_e_a_mesma_do_config(recursos):
    """Os padrões de config.py (o `make` local) e o ambiente da AWS (infra/lib/modelos.ts) não se desencontram."""
    cfg = Configuracoes(_env_file=None)
    assert ambiente(recursos)["MODELO"] == cfg.modelo
    assert ambiente(recursos)["MODELOS_RESERVA"] == cfg.modelos_reserva
    assert ambiente(recursos, "worker")["MODELOS_RESERVA"] == cfg.modelos_reserva


def test_cloudfront_entrega_a_api_sem_cache_e_so_em_https(recursos):
    [distribuicao] = do_tipo(recursos, "AWS::CloudFront::Distribution")
    config = distribuicao["DistributionConfig"]
    [api] = config["CacheBehaviors"]
    assert api["PathPattern"] == "/api/*"
    assert api["CachePolicyId"] == CACHING_DISABLED
    assert api["Compress"] is False  # o SSE sai evento a evento
    assert {"POST", "DELETE"} <= set(api["AllowedMethods"])
    assert config["DefaultCacheBehavior"]["ViewerProtocolPolicy"] == api["ViewerProtocolPolicy"] == "redirect-to-https"
    assert do_tipo(recursos, "AWS::CloudFront::VpcOrigin")


def test_bucket_do_front_privado(recursos):
    [bucket] = do_tipo(recursos, "AWS::S3::Bucket")
    bloqueio = bucket["PublicAccessBlockConfiguration"]
    assert all(
        bloqueio[k] for k in ("BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls", "RestrictPublicBuckets")
    )


def test_logs_com_prazo_e_painel(recursos):
    assert all(g["RetentionInDays"] == 7 for g in do_tipo(recursos, "AWS::Logs::LogGroup"))
    [painel] = do_tipo(recursos, "AWS::CloudWatch::Dashboard")
    assert painel["DashboardName"] == "Copiloto"


def test_uma_fila_por_especialista_com_dlq_e_redrive(recursos):
    assert ASSUNTOS, "a lista de especialistas mudou de formato: atualize a regex"
    filas = {recursos[i]["Properties"]["QueueName"]: i for i in filas_nomeadas(recursos)}
    # os nomes são o contrato com o worker, que acha a fila pelo FILA_PREFIXO
    assert set(filas) == {f"copiloto-{a}" for a in ASSUNTOS} | {f"copiloto-{a}-dlq" for a in ASSUNTOS}
    for assunto in ASSUNTOS:
        fila = recursos[filas[f"copiloto-{assunto}"]]["Properties"]
        assert fila["RedrivePolicy"] == {
            "deadLetterTargetArn": {"Fn::GetAtt": [filas[f"copiloto-{assunto}-dlq"], "Arn"]},
            "maxReceiveCount": 3,
        }
        assert fila["VisibilityTimeout"] > 120  # mais que a espera da API: o agente termina antes de a mensagem voltar
        assert fila["ReceiveMessageWaitTimeSeconds"] == 20  # long polling
    assert ambiente(recursos)["FILA_PREFIXO"] == ambiente(recursos, "worker")["FILA_PREFIXO"] == "copiloto-"


def test_topico_entrega_cada_assunto_so_na_sua_fila(recursos):
    [topico] = ids_do_tipo(recursos, "AWS::SNS::Topic")
    assert recursos[topico]["Properties"]["TopicName"] == "copiloto-pedidos"
    nome_da_fila = {i: recursos[i]["Properties"]["QueueName"] for i in filas_nomeadas(recursos)}
    inscricoes = do_tipo(recursos, "AWS::SNS::Subscription")
    assert len(inscricoes) == len(ASSUNTOS)
    for inscricao in inscricoes:
        assert inscricao["TopicArn"] == {"Ref": topico}
        assert inscricao["Protocol"] == "sqs" and inscricao["RawMessageDelivery"] is True
        fila = nome_da_fila[inscricao["Endpoint"]["Fn::GetAtt"][0]]
        assert inscricao["FilterPolicy"] == {"assunto": [fila.removeprefix("copiloto-")]}
        assert inscricao.get("FilterPolicyScope", "MessageAttributes") == "MessageAttributes"


def test_redis_fora_da_internet_e_com_tls(recursos):
    [cache] = do_tipo(recursos, "AWS::ElastiCache::ReplicationGroup")
    assert cache["Engine"] == "valkey" and cache["TransitEncryptionEnabled"] and cache["AtRestEncryptionEnabled"]
    [subnets] = do_tipo(recursos, "AWS::ElastiCache::SubnetGroup")
    assert all("privada" in s["Ref"] for s in subnets["SubnetIds"])
    [grupo] = cache["SecurityGroupIds"]
    regras = [r for r in do_tipo(recursos, "AWS::EC2::SecurityGroupIngress") if r["GroupId"] == grupo]
    # só a API e o worker, pelo security group de cada um, e só na 6379
    assert len(regras) == 2
    assert all(
        r["FromPort"] == r["ToPort"] == 6379 and "SourceSecurityGroupId" in r and "CidrIp" not in r for r in regras
    )
    assert "SecurityGroupIngress" not in recursos[grupo["Fn::GetAtt"][0]]["Properties"]
    for nome in ("web", "worker"):
        assert ambiente(recursos, nome)["REDIS_URL"]["Fn::Join"][1][0] == "rediss://"
        # o nó não usa modo cluster: o cliente comum do redis-py basta
        assert "REDIS_CLUSTER" not in ambiente(recursos, nome)


def test_worker_sem_load_balancer_com_a_imagem_da_api(recursos):
    servicos = do_tipo(recursos, "AWS::ECS::Service")
    [worker] = [s for s in servicos if not s.get("LoadBalancers")]
    assert len(servicos) == 2
    assert worker["NetworkConfiguration"]["AwsvpcConfiguration"]["AssignPublicIp"] == "ENABLED"  # sem NAT
    definicao = conteiner(recursos, "worker")
    assert definicao["Image"] == conteiner(recursos)["Image"]
    assert definicao["Command"] == ["copiloto-worker"]
    assert "PortMappings" not in definicao or not definicao["PortMappings"]
    # vazio é a AWS de verdade; sem ele, a app procuraria o emulador
    assert ambiente(recursos, "worker")["FILA_ENDPOINT"] == ""
    assert {"GOOGLE_API_KEY", "TAVILY_API_KEY", "PGPASSWORD"} <= {s["Name"] for s in definicao["Secrets"]}
    # o banco abre a porta para a API e para o worker
    [banco] = do_tipo(recursos, "AWS::RDS::DBInstance")
    [grupo_do_banco] = banco["VPCSecurityGroups"]
    assert len([r for r in do_tipo(recursos, "AWS::EC2::SecurityGroupIngress") if r["GroupId"] == grupo_do_banco]) == 2


def test_worker_escala_pela_profundidade_das_filas(recursos):
    [alvo] = do_tipo(recursos, "AWS::ApplicationAutoScaling::ScalableTarget")
    assert (alvo["MinCapacity"], alvo["MaxCapacity"]) == (1, 3)
    politicas = set(ids_do_tipo(recursos, "AWS::ApplicationAutoScaling::ScalingPolicy"))
    alarmes = [
        a
        for a in do_tipo(recursos, "AWS::CloudWatch::Alarm")
        if {x["Ref"] for x in a.get("AlarmActions", [])} & politicas
    ]
    assert len(alarmes) == 2  # um para crescer, outro para encolher
    for alarme in alarmes:
        filas = {
            m["MetricStat"]["Metric"]["Dimensions"][0]["Value"]["Fn::GetAtt"][0]
            for m in alarme["Metrics"]
            if "MetricStat" in m
        }
        assert {m["MetricStat"]["Metric"]["MetricName"] for m in alarme["Metrics"] if "MetricStat" in m} == {
            "ApproximateNumberOfMessagesVisible"
        }
        assert {recursos[f]["Properties"]["QueueName"] for f in filas} == {f"copiloto-{a}" for a in ASSUNTOS}


def test_api_so_publica_no_topico_e_o_worker_so_consome(recursos):
    [topico] = ids_do_tipo(recursos, "AWS::SNS::Topic")
    da_api = declaracoes_da_role(recursos, "web")
    assert [d for d in da_api if any(a.startswith(("sns:", "sqs:")) for a in acoes(d))] == [
        {"Action": "sns:Publish", "Effect": "Allow", "Resource": {"Ref": topico}}
    ]
    assert ambiente(recursos)["ESPECIALISTAS_REMOTOS"] == "true"
    assert ambiente(recursos)["FILA_TOPICO"] == {"Ref": topico}
    assert ambiente(recursos)["FILA_ENDPOINT"] == ""

    do_worker = declaracoes_da_role(recursos, "worker")
    sqs = [d for d in do_worker if any(a.startswith("sqs:") for a in acoes(d))]
    assert {a for d in sqs for a in acoes(d)} == {
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:ChangeMessageVisibility",
        "sqs:GetQueueUrl",
        "sqs:GetQueueAttributes",
    }
    filas = {i for i in filas_nomeadas(recursos) if not recursos[i]["Properties"]["QueueName"].endswith("-dlq")}
    assert {r["Fn::GetAtt"][0] for d in sqs for r in d["Resource"]} == filas
    assert not any(a.startswith("sns:") for d in do_worker for a in acoes(d))
    # o Bedrock é a mesma política da API, presa às duas roles
    assert any("bedrock:InvokeModel" in acoes(d) for d in do_worker)


def test_registro_de_acoes_no_dynamodb_com_menor_privilegio(recursos):
    [tabela_id] = [i for i in ids_do_tipo(recursos, "AWS::DynamoDB::Table") if "Acoes" in i]
    tabela = recursos[tabela_id]["Properties"]
    # as chaves que o registro.py usa na escrita condicional
    assert tabela["KeySchema"] == [
        {"AttributeName": "cliente_id", "KeyType": "HASH"},
        {"AttributeName": "acao", "KeyType": "RANGE"},
    ]
    assert tabela["BillingMode"] == "PAY_PER_REQUEST"
    for nome in ("web", "worker"):
        assert ambiente(recursos, nome)["TABELA_ACOES"] == {"Ref": tabela_id}
        dynamo = [d for d in declaracoes_da_role(recursos, nome) if any(a.startswith("dynamodb:") for a in acoes(d))]
        # ler, gravar uma nova e listar; ninguém altera nem apaga uma ação
        assert {a for d in dynamo for a in acoes(d)} == {"dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query"}
        assert all(r == {"Fn::GetAtt": [tabela_id, "Arn"]} for d in dynamo for r in _lista(d["Resource"]))


def test_worker_tem_tempo_de_terminar_o_que_pegou(recursos):
    # o ECS manda SIGTERM e espera isto antes do SIGKILL; o padrão (30 s) é menos que um agente lento
    assert conteiner(recursos, "worker")["StopTimeout"] == 120


def _lista(valor):
    return valor if isinstance(valor, list) else [valor]


def test_alarme_quando_a_dlq_recebe_pedido(recursos):
    [alarme] = [a for a in do_tipo(recursos, "AWS::CloudWatch::Alarm") if "dlq" in a.get("AlarmName", "")]
    assert alarme["Threshold"] == 1 and alarme["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
    assert not alarme.get("AlarmActions")  # sem assinatura de e-mail: só o estado no CloudWatch
    filas = {
        m["MetricStat"]["Metric"]["Dimensions"][0]["Value"]["Fn::GetAtt"][0]
        for m in alarme["Metrics"]
        if "MetricStat" in m
    }
    assert {recursos[f]["Properties"]["QueueName"] for f in filas} == {f"copiloto-{a}-dlq" for a in ASSUNTOS}


TRILHA, JUIZ = "copiloto.lambdas.trilha.handler", "copiloto.lambdas.juiz.handler"


def test_trilha_de_auditoria_pelo_barramento(recursos):
    [barramento] = ids_do_tipo(recursos, "AWS::Events::EventBus")
    regras = do_tipo(recursos, "AWS::Events::Rule")
    assert all(r["EventBusName"] == {"Ref": barramento} for r in regras)
    padroes = [r["EventPattern"] for r in regras]
    assert {"source": ["copiloto"]} in padroes  # tudo para a trilha
    # para o juiz, só a revisão que passou pelo modelo
    assert {"source": ["copiloto"], "detail-type": ["revisao.registrada"], "detail": {"julgar": [True]}} in padroes
    # quem publica é a API; o worker não
    assert ambiente(recursos)["EVENTOS_BARRAMENTO"] == {"Ref": barramento}
    assert any("events:PutEvents" in acoes(d) for d in declaracoes_da_role(recursos, "web"))
    assert not any("events:PutEvents" in acoes(d) for d in declaracoes_da_role(recursos, "worker"))


def test_lambdas_na_imagem_da_api_com_dlq(recursos):
    imagem = conteiner(recursos)["Image"]
    for handler in (TRILHA, JUIZ):
        f = funcao(recursos, handler)
        assert f["Code"]["ImageUri"] == imagem  # a mesma imagem, publicada uma vez
        assert f["ImageConfig"]["EntryPoint"] == ["python", "-m", "awslambdaric"]
        assert "DeadLetterConfig" in f  # evento que falha nas tentativas não some


def test_lambdas_da_trilha_com_menor_privilegio(recursos):
    def permissoes(handler: str) -> set[str]:
        role = funcao(recursos, handler)["Role"]["Fn::GetAtt"][0]
        return {a for d in declaracoes(recursos, role) for a in acoes(d)} - {"sqs:SendMessage"}  # a DLQ

    assert permissoes(TRILHA) == {"dynamodb:PutItem"}  # grava item novo; não lê, não altera, não apaga
    assert permissoes(JUIZ) == {
        "events:PutEvents",
        "secretsmanager:GetSecretValue",
        "secretsmanager:DescribeSecret",
        "bedrock:InvokeModel",
    }
    role = funcao(recursos, JUIZ)["Role"]["Fn::GetAtt"][0]
    [bedrock] = [d for d in declaracoes(recursos, role) if "bedrock:InvokeModel" in acoes(d)]
    ambiente = funcao(recursos, JUIZ)["Environment"]["Variables"]
    fila = [ambiente["MODELO_JUIZ"], *ambiente["RESERVAS_JUIZ"].split(",")]
    assert fila[:2] == ["bedrock_converse:global.amazon.ergo-1.0", "google_genai:gemini-4-hydrogen"] and len(fila) == 6
    assert "GOOGLE_API_KEY" not in ambiente  # lida do segredo na partida: nunca no template
    recursos_do_juiz = [json.dumps(r) for r in _lista(bedrock["Resource"])]  # só a fila do juiz
    modelos = _do_bedrock(fila)
    assert all(any(m in r for m in modelos) for r in recursos_do_juiz)
    assert all(any(f"foundation-model/{m}" in r for r in recursos_do_juiz) for m in modelos)


@pytest.mark.parametrize("nome", ["web", "worker"])
def test_coletor_do_rastreio_ao_lado_da_app(recursos, nome):
    [tarefa] = [
        t
        for t in do_tipo(recursos, "AWS::ECS::TaskDefinition")
        if any(c["Name"] == nome for c in t["ContainerDefinitions"])
    ]
    [coletor] = [c for c in tarefa["ContainerDefinitions"] if c["Name"] == "coletor"]
    assert coletor["Image"].startswith("public.ecr.aws/aws-observability/aws-otel-collector:v")  # versão fixa
    assert coletor["Essential"] is False  # o coletor caído não derruba a app
    assert ambiente(recursos, nome)["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://localhost:4318"
    gerenciadas = recursos[tarefa["TaskRoleArn"]["Fn::GetAtt"][0]]["Properties"]["ManagedPolicyArns"]
    assert any("AWSXrayWriteOnlyAccess" in json.dumps(g) for g in gerenciadas)


@pytest.fixture(scope="module")
def github() -> dict:
    template = RAIZ / "infra/cdk.out/CopilotoGithub.template.json"
    if not template.exists():
        pytest.skip("template não existe: rode o synth (README, seção AWS)")
    return json.loads(template.read_text())["Resources"]


def test_github_so_publica_pelo_ambiente_producao_do_repositorio(github):
    [provedor] = do_tipo(github, "AWS::IAM::OIDCProvider")
    assert provedor == {"ClientIdList": ["sts.amazonaws.com"], "Url": "https://token.actions.githubusercontent.com"}
    [role] = do_tipo(github, "AWS::IAM::Role")
    [confianca] = role["AssumeRolePolicyDocument"]["Statement"]
    assert confianca["Action"] == "sts:AssumeRoleWithWebIdentity"
    # sem o ambiente no sub, qualquer branch ou pull request assumiria a role
    assert confianca["Condition"] == {
        "StringEquals": {
            "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
            # o formato imutável, com os IDs do dono e do repositório: é o que o GitHub manda neste repositório
            "token.actions.githubusercontent.com:sub": (
                "repo:Gabriel-Ferrari@54036147/copiloto-atendimento@1487646270:environment:producao"
            ),
        }
    }
    assert role["MaxSessionDuration"] == 3600 and "ManagedPolicyArns" not in role


def test_github_so_assume_as_roles_do_bootstrap_do_cdk(github):
    [role] = ids_do_tipo(github, "AWS::IAM::Role")
    [declaracao] = declaracoes(github, role)
    assert declaracao["Action"] == ["sts:AssumeRole", "sts:TagSession"]
    # sem conta no synth (o CI), o ARN vem num Fn::Join: o nome da role fica num pedaço de texto só
    roles = re.findall(r"role/cdk-hnb659fds-([a-z-]+)-role-", json.dumps(declaracao["Resource"]))
    assert len(declaracao["Resource"]) == 4
    assert roles == ["deploy", "file-publishing", "image-publishing", "lookup"]


def test_login_pelo_cognito_so_com_o_google_e_sem_segredo_no_template(recursos):
    [pool] = do_tipo(recursos, "AWS::Cognito::UserPool")
    assert pool["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"] is True  # ninguém cria conta: só pelo Google
    [google] = do_tipo(recursos, "AWS::Cognito::UserPoolIdentityProvider")
    assert google["ProviderName"] == "Google"
    # referência dinâmica: o CloudFormation lê o segredo no deploy, e o valor nunca entra no template
    assert google["ProviderDetails"]["client_secret"].startswith("{{resolve:secretsmanager:copiloto/chaves:")
    [cliente] = do_tipo(recursos, "AWS::Cognito::UserPoolClient")
    assert cliente["GenerateSecret"] is False  # o front é público: PKCE, sem segredo
    assert cliente["AllowedOAuthFlows"] == ["code"] and cliente["SupportedIdentityProviders"] == ["Google"]
    assert not any("PASSWORD" in f for f in cliente.get("ExplicitAuthFlows", []))  # nada de usuário e senha
    retornos = json.dumps(cliente["CallbackURLs"])
    assert "http://localhost:4200/" in retornos and "DomainName" in retornos  # o local e o CloudFront
    assert set(ambiente(recursos)) >= {"COGNITO_POOL_ID", "COGNITO_CLIENT_ID", "COGNITO_DOMINIO"}
    assert "GOOGLE_CLIENT_ID" not in ambiente(recursos)  # a API confere o token do Cognito, não o do Google
