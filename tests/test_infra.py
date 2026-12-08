"""A infraestrutura na AWS, conferida no template que o `cdk synth` gera (infra/cdk.out)."""

import json
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parent.parent / "infra/cdk.out/Copiloto.template.json"
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # política gerenciada do CloudFront


@pytest.fixture(scope="module")
def recursos() -> dict:
    if not TEMPLATE.exists():
        pytest.skip("template não existe: rode o synth (README, seção AWS)")
    return json.loads(TEMPLATE.read_text())["Resources"]


def do_tipo(recursos: dict, tipo: str) -> list[dict]:
    return [r["Properties"] for r in recursos.values() if r["Type"] == tipo]


def conteiner(recursos: dict) -> dict:
    [tarefa] = do_tipo(recursos, "AWS::ECS::TaskDefinition")
    [definicao] = tarefa["ContainerDefinitions"]
    return definicao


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


def test_bedrock_so_para_o_modelo_da_api(recursos):
    politicas = [
        d
        for p in do_tipo(recursos, "AWS::IAM::Policy")
        for d in p["PolicyDocument"]["Statement"]
        if "bedrock:InvokeModel" in d["Action"]
    ]
    [declaracao] = politicas
    assert "*" not in declaracao["Resource"]
    assert all("nova-2-lite" in json.dumps(r) for r in declaracao["Resource"])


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
