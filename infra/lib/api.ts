import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib/core';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as ecsPatterns from 'aws-cdk-lib/aws-ecs-patterns';
import * as elbv2 from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Construct } from 'constructs';
import { Acoes } from './acoes';
import { Banco } from './banco';
import { Filas, PREFIXO } from './filas';
import { Redis } from './redis';
import { AMBIENTE_DO_RASTREIO, ligarRastreio } from './rastreio';

/**
 * O Amazon Nova 2 Lite pelo perfil global do Bedrock: qualquer Região comercial atende, com mais vazão.
 * É da própria AWS: os modelos da Anthropic passam pelo Marketplace, que o plano Free não libera.
 */
export const PERFIL_BEDROCK = 'global.amazon.nova-2-lite-v1:0';
const MODELO_BASE = 'amazon.nova-2-lite-v1:0';
/** O reserva da fila de modelos (`modelos_reserva` em config.py), sem perfil: chamado na própria Região. */
export const RESERVA_BEDROCK = 'mistral.mistral-large-3-675b-instruct';
/** Os embeddings da memória e da base (`modelo_embeddings` em config.py), também na própria Região. */
export const MODELO_EMBEDDINGS = 'amazon.titan-embed-text-v2:0';

/**
 * Criado à mão antes do primeiro deploy, com as chaves do .env (passo a passo no README).
 * Fica fora da stack: o valor nunca passa pelo CloudFormation, e o destroy não o apaga.
 */
export const SEGREDO_CHAVES = 'copiloto/chaves';

export interface ApiProps {
    readonly vpc: ec2.IVpc;
    readonly banco: Banco;
    /** O registro de ações: as ferramentas rodam na API (sem filas) ou no worker, e a API lista as do cliente. */
    readonly acoes: Acoes;
    /** Sem eles, os especialistas rodam dentro da API (o modo do `make api` local). */
    readonly remoto?: { readonly filas: Filas; readonly redis: Redis };
    readonly googleClientId?: string;
}

/** A API FastAPI em contêiner no ECS Fargate, atrás de um ALB interno. */
export class Api extends Construct {
    readonly servico: ecsPatterns.ApplicationLoadBalancedFargateService;
    readonly logs: logs.LogGroup;
    /** A mesma imagem roda o worker dos especialistas, só com outro comando. */
    readonly imagem: ecs.ContainerImage;
    /** O que a API e o worker carregam igual: os dois abrem os mesmos modelos, banco, memória e Redis. */
    readonly ambienteComum: Record<string, string>;
    readonly segredosComuns: Record<string, ecs.Secret>;
    /** O Nova pelo Bedrock: uma política só, presa à role da API e à do worker. */
    readonly bedrock: iam.Policy;

    constructor(scope: Construct, id: string, props: ApiProps) {
        super(scope, id);
        const { vpc, banco, acoes, remoto } = props;
        const stack = cdk.Stack.of(this);

        // Interno, nas subnets sem rota para a internet: só o CloudFront chega nele (VPC origin, no site.ts).
        const alb = new elbv2.ApplicationLoadBalancer(this, 'Alb', {
            vpc,
            internetFacing: false,
            vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
        });
        // A entrada do CloudFront (VPC origin) é liberada no Site, depois que a origem existe.

        this.logs = new logs.LogGroup(this, 'Logs', {
            retention: logs.RetentionDays.ONE_WEEK,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        const chaves = secretsmanager.Secret.fromSecretNameV2(this, 'Chaves', SEGREDO_CHAVES);
        const credenciaisDoBanco = banco.instancia.secret!;

        // O CDK constrói a imagem com o Docker local (Dockerfile na raiz) e publica no ECR do bootstrap.
        this.imagem = ecs.ContainerImage.fromAsset(path.join(__dirname, '../..'), { platform: Platform.LINUX_AMD64 });
        this.ambienteComum = {
            MODELO: `bedrock_converse:${PERFIL_BEDROCK}`,
            AWS_DEFAULT_REGION: stack.region,
            // libpq: uma URL vazia, e o resto (host, usuário, senha) nas variáveis PG* abaixo
            DATABASE_URL: 'postgresql://',
            PGSSLMODE: 'require', // o RDS com Postgres 15+ só aceita conexão cifrada
            TABELA_ACOES: acoes.tabela.tableName,
            // Vazio é a AWS de verdade, para as filas e a tabela; sem a variável, o padrão da app aponta para o
            // emulador (localhost:5000).
            FILA_ENDPOINT: '',
            ...(remoto && { REDIS_URL: remoto.redis.url, FILA_PREFIXO: PREFIXO }),
            ...AMBIENTE_DO_RASTREIO, // a API e o worker mandam spans ao coletor da própria tarefa
        };
        // Lidos do Secrets Manager quando a tarefa sobe: não aparecem no template nem no console do ECS.
        this.segredosComuns = {
            TAVILY_API_KEY: ecs.Secret.fromSecretsManager(chaves, 'TAVILY_API_KEY'),
            PGHOST: ecs.Secret.fromSecretsManager(credenciaisDoBanco, 'host'),
            PGPORT: ecs.Secret.fromSecretsManager(credenciaisDoBanco, 'port'),
            PGDATABASE: ecs.Secret.fromSecretsManager(credenciaisDoBanco, 'dbname'),
            PGUSER: ecs.Secret.fromSecretsManager(credenciaisDoBanco, 'username'),
            PGPASSWORD: ecs.Secret.fromSecretsManager(credenciaisDoBanco, 'password'),
        };

        this.servico = new ecsPatterns.ApplicationLoadBalancedFargateService(this, 'Servico', {
            cluster: new ecs.Cluster(this, 'Cluster', { vpc }),
            loadBalancer: alb,
            openListener: false, // a regra acima já diz quem entra
            // 0,25 vCPU e 1 GB: a API usa uns 200 MB parada; o resto é folga para os atendimentos.
            cpu: 256,
            memoryLimitMiB: 1024,
            runtimePlatform: {
                cpuArchitecture: ecs.CpuArchitecture.X86_64, // a imagem é construída numa máquina x86
                operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
            },
            desiredCount: 1,
            minHealthyPercent: 100, // no deploy, sobe a tarefa nova antes de derrubar a antiga
            healthCheckGracePeriod: cdk.Duration.seconds(120), // o primeiro start indexa a base de conhecimento
            taskImageOptions: {
                image: this.imagem,
                containerPort: 8000,
                logDriver: ecs.LogDrivers.awsLogs({ streamPrefix: 'api', logGroup: this.logs }),
                environment: {
                    ...this.ambienteComum,
                    ...(props.googleClientId ? { GOOGLE_CLIENT_ID: props.googleClientId } : {}),
                    // O link é público: visitantes não gastam os créditos sem limite (mensagens por dia).
                    TETO_DIARIO_VISITANTES: '200',
                    TETO_DIARIO_POR_ATENDENTE: '30',
                    // Os especialistas rodam no worker: o grafo publica o pedido no tópico e espera a resposta
                    // no Redis.
                    ...(remoto && { ESPECIALISTAS_REMOTOS: 'true', FILA_TOPICO: remoto.filas.topico.topicArn }),
                },
                secrets: this.segredosComuns,
            },
            // Sem NAT, a tarefa precisa de IP público para chegar ao ECR, ao Bedrock e à busca na web.
            assignPublicIp: true,
            taskSubnets: { subnetType: ec2.SubnetType.PUBLIC },
            circuitBreaker: { rollback: true }, // deploy que não fica saudável volta sozinho
        });

        // Responde sem tocar no modelo nem no banco: um Bedrock lento não derruba a tarefa.
        this.servico.targetGroup.configureHealthCheck({ path: '/api/saude' });
        // Desligar uma tarefa espera as conexões abertas; 10 s em vez de 300 s deixa deploy e destroy rápidos.
        this.servico.targetGroup.setAttribute('deregistration_delay.timeout_seconds', '10');

        banco.instancia.connections.allowDefaultPortFrom(this.servico.service, 'API');
        acoes.permitir(this.servico.taskDefinition.taskRole);
        ligarRastreio(this.servico.taskDefinition, this.logs);
        if (remoto) {
            remoto.redis.conexoes.allowDefaultPortFrom(this.servico.service, 'API');
            // Da fila, a API só publica no tópico: quem publica escolhe o cliente do atendimento, então mais ninguém.
            remoto.filas.topico.grantPublish(this.servico.taskDefinition.taskRole);
        }

        // Só o Nova, pelo perfil global, o Mistral reserva e o Titan dos embeddings. O perfil pode mandar o pedido
        // para outra Região, por isso o modelo base do Nova vai com Região curinga; os outros rodam na da stack.
        this.bedrock = new iam.Policy(this, 'Bedrock', {
            statements: [
                new iam.PolicyStatement({
                    actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
                    resources: [
                        `arn:aws:bedrock:${stack.region}:${stack.account}:inference-profile/${PERFIL_BEDROCK}`,
                        `arn:aws:bedrock:*::foundation-model/${MODELO_BASE}*`,
                        `arn:aws:bedrock:${stack.region}::foundation-model/${RESERVA_BEDROCK}`,
                        `arn:aws:bedrock:${stack.region}::foundation-model/${MODELO_EMBEDDINGS}`,
                    ],
                }),
            ],
        });
        this.bedrock.attachToRole(this.servico.taskDefinition.taskRole);
    }
}
