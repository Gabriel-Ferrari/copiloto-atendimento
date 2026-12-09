import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib/core';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import { Platform } from 'aws-cdk-lib/aws-ecr-assets';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';
import { Api } from './api';

/**
 * O juiz da Lambda, de outra família que o copiloto (o Nova), para não favorecer o próprio estilo. Na calibração
 * (evals/juiz_casos.jsonl, 3 rodadas), o Qwen3 235B foi o mais certeiro do Bedrock: 7 ou 8 casos sem erro de 12, e o
 * veredito certo em 11. Se ele falhar (limite, alta demanda), julga a reserva, o GLM 4.7 (6 a 8 de 12, veredito em
 * 10). O Nova Pro fez 5 ou 6 e saiu do formato num caso. Os dois rodam na Região da stack, sem perfil.
 */
export const MODELO_JUIZ = 'qwen.qwen3-235b-a22b-2507-v1:0';
const RESERVA_JUIZ = 'zai.glm-4.7';

export interface AuditoriaProps {
    readonly api: Api;
}

/**
 * A trilha de auditoria (src/copiloto/auditoria.py): a API publica no barramento o que acontece com as ações
 * (proposta, decidida, executada) e as revisões; uma Lambda grava tudo no DynamoDB, e outra julga cada revisão fora do
 * caminho do atendente e publica o julgamento de volta, para a trilha. As duas rodam na imagem da API.
 */
export class Auditoria extends Construct {
    readonly barramento: events.EventBus;
    readonly tabela: dynamodb.Table;
    readonly trilha: lambda.Function;
    readonly juiz: lambda.Function;

    constructor(scope: Construct, id: string, props: AuditoriaProps) {
        super(scope, id);
        const { api } = props;

        this.barramento = new events.EventBus(this, 'Barramento');
        this.tabela = new dynamodb.Table(this, 'Trilha', {
            // a trilha de um atendimento numa consulta só, em ordem: `instante#tipo#id do evento`
            partitionKey: { name: 'atendimento_id', type: dynamodb.AttributeType.STRING },
            sortKey: { name: 'evento', type: dynamodb.AttributeType.STRING },
            billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
            // destrutível como o resto da stack; numa trilha de verdade: RETAIN, point-in-time recovery e TTL
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        this.trilha = this.lambda('Gravacao', 'copiloto.lambdas.trilha.handler', {
            memorySize: 512,
            timeout: cdk.Duration.seconds(30),
            environment: { TABELA_TRILHA: this.tabela.tableName },
        });
        this.juiz = this.lambda('Juiz', 'copiloto.lambdas.juiz.handler', {
            memorySize: 1024, // o langchain inteiro carrega na partida
            timeout: cdk.Duration.minutes(2), // o modelo com até 3 tentativas
            environment: {
                MODELO_JUIZ: `bedrock_converse:${MODELO_JUIZ}`,
                RESERVA_JUIZ: `bedrock_converse:${RESERVA_JUIZ}`,
                EVENTOS_BARRAMENTO: this.barramento.eventBusName,
            },
        });

        // Tudo o que vem do copiloto vai para a trilha, inclusive o julgamento que o próprio juiz publica.
        new events.Rule(this, 'ParaATrilha', {
            eventBus: this.barramento,
            eventPattern: { source: ['copiloto'] },
            targets: [new targets.LambdaFunction(this.trilha)],
        });
        // Só as revisões que passaram pelo modelo: as respostas fixas (boas-vindas, segurança) não têm o que julgar.
        new events.Rule(this, 'ParaOJuiz', {
            eventBus: this.barramento,
            eventPattern: { source: ['copiloto'], detailType: ['revisao.registrada'], detail: { julgar: [true] } },
            targets: [new targets.LambdaFunction(this.juiz)],
        });

        // Menor privilégio: a API publica, a gravação só grava item novo, o juiz publica o julgamento e chama só os
        // dois modelos dele.
        const papelDaApi = api.servico.taskDefinition.taskRole;
        this.barramento.grantPutEventsTo(papelDaApi);
        api.servico.taskDefinition.defaultContainer!.addEnvironment('EVENTOS_BARRAMENTO', this.barramento.eventBusName);
        this.tabela.grant(this.trilha, 'dynamodb:PutItem');
        this.barramento.grantPutEventsTo(this.juiz);
        const stack = cdk.Stack.of(this);
        this.juiz.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ['bedrock:InvokeModel'],
                resources: [MODELO_JUIZ, RESERVA_JUIZ].map(
                    (modelo) => `arn:aws:bedrock:${stack.region}::foundation-model/${modelo}`,
                ),
            }),
        );
    }

    /**
     * Uma Lambda na imagem da API (Dockerfile na raiz, a mesma publicada no ECR), com o cliente de runtime da Lambda
     * no lugar do uvicorn. Evento que falha depois das tentativas da Lambda (2) vai para uma DLQ, não some.
     */
    private lambda(id: string, handler: string, props: Partial<lambda.DockerImageFunctionProps>): lambda.Function {
        return new lambda.DockerImageFunction(this, id, {
            code: lambda.DockerImageCode.fromImageAsset(path.join(__dirname, '../..'), {
                platform: Platform.LINUX_AMD64,
                entrypoint: ['python', '-m', 'awslambdaric'],
                cmd: [handler],
            }),
            architecture: lambda.Architecture.X86_64,
            deadLetterQueueEnabled: true,
            logGroup: new logs.LogGroup(this, `${id}Logs`, {
                retention: logs.RetentionDays.ONE_WEEK,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }),
            ...props,
        });
    }
}
