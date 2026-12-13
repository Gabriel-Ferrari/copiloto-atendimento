import * as cdk from 'aws-cdk-lib/core';
import * as appscaling from 'aws-cdk-lib/aws-applicationautoscaling';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as logs from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';
import { Acoes } from './acoes';
import { Api } from './api';
import { Banco } from './banco';
import { Filas } from './filas';
import { Redis } from './redis';
import { ligarRastreio } from './rastreio';

export interface WorkerProps {
    readonly api: Api;
    readonly acoes: Acoes;
    readonly banco: Banco;
    readonly filas: Filas;
    readonly redis: Redis;
}

/**
 * O worker dos especialistas: a mesma imagem da API com outro comando. Lê as filas, roda o agente e responde pelo
 * Redis. Não recebe conexão de ninguém, então não tem load balancer.
 */
export class Worker extends Construct {
    readonly servico: ecs.FargateService;
    readonly logs: logs.LogGroup;

    constructor(scope: Construct, id: string, props: WorkerProps) {
        super(scope, id);
        const { api, acoes, banco, filas, redis } = props;

        this.logs = new logs.LogGroup(this, 'Logs', {
            retention: logs.RetentionDays.ONE_WEEK,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });

        // Como a API: 0,25 vCPU e 1 GB. Cada tarefa roda até 10 pedidos de cada fila ao mesmo tempo.
        const tarefa = new ecs.FargateTaskDefinition(this, 'Tarefa', {
            cpu: 256,
            memoryLimitMiB: 1024,
            runtimePlatform: {
                cpuArchitecture: ecs.CpuArchitecture.X86_64,
                operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
            },
        });
        tarefa.addContainer('worker', {
            image: api.imagem,
            command: ['copiloto-worker'], // todos os especialistas; o pyproject liga o comando ao worker.py
            logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'worker', logGroup: this.logs }),
            // Os mesmos modelos, banco, chaves e Redis da API; o worker não publica no tópico.
            environment: api.ambienteComum,
            secrets: api.segredosComuns,
            // Ao parar a tarefa (deploy, menos tarefas), o ECS manda SIGTERM e espera isto antes do SIGKILL: o worker
            // termina os pedidos que pegou (o máximo do Fargate; o padrão é 30 s, menos que um agente lento).
            stopTimeout: cdk.Duration.seconds(120),
        });

        this.servico = new ecs.FargateService(this, 'Servico', {
            cluster: api.servico.cluster,
            taskDefinition: tarefa,
            // Sem NAT, como a API: o IP público leva ao SQS, ao Bedrock, ao Gemini e à busca na web. Nada entra
            // por ele (sem regra de entrada no security group).
            assignPublicIp: true,
            vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
            minHealthyPercent: 100, // no deploy, a tarefa nova sobe antes de a antiga parar de ler as filas
            circuitBreaker: { rollback: true },
        });

        // Menor privilégio: ler, apagar e devolver mensagens (receive, delete, change visibility, get url e
        // attributes) só nas filas dos especialistas. As DLQs ficam de fora: quem mexe nelas é gente.
        for (const fila of Object.values(filas.filas)) {
            fila.grantConsumeMessages(tarefa.taskRole);
        }
        api.bedrock.attachToRole(tarefa.taskRole);
        acoes.permitir(tarefa.taskRole); // as ferramentas dos especialistas rodam aqui
        ligarRastreio(tarefa, this.logs); // o trace que começou na API continua aqui
        banco.instancia.connections.allowDefaultPortFrom(this.servico, 'Worker');
        redis.conexoes.allowDefaultPortFrom(this.servico, 'Worker');

        // Escala pela fila: mensagem visível é pedido que nenhum worker pegou ainda. Cada leitura traz até 10 por
        // fila, e a próxima só sai quando essas terminam; 5 esperando por um minuto já é fila andando devagar.
        const minuto = cdk.Duration.minutes(1);
        const esperando = new cloudwatch.MathExpression({
            expression: `SUM([${Object.keys(filas.filas).map((_, i) => `m${i}`).join(', ')}])`,
            usingMetrics: Object.fromEntries(
                Object.values(filas.filas).map((fila, i) => [
                    `m${i}`,
                    fila.metricApproximateNumberOfMessagesVisible({ period: minuto, statistic: 'Maximum' }),
                ]),
            ),
            label: 'pedidos esperando o worker',
            period: minuto,
        });
        this.servico.autoScaleTaskCount({ minCapacity: 1, maxCapacity: 3 }).scaleOnMetric('PelaFila', {
            metric: esperando,
            scalingSteps: [
                { upper: 0, change: -1 }, // fila vazia: devolve uma tarefa (até o mínimo de 1)
                { lower: 5, change: +1 },
                { lower: 20, change: +2 },
            ],
            adjustmentType: appscaling.AdjustmentType.CHANGE_IN_CAPACITY,
            metricAggregationType: appscaling.MetricAggregationType.MAXIMUM,
            cooldown: cdk.Duration.minutes(2), // o tempo de uma tarefa nova subir e começar a ler
        });

        // A API só passa a mandar os especialistas para as filas depois que o worker está de pé.
        api.servico.service.node.defaultChild!.node.addDependency(this.servico.node.defaultChild!);
    }
}
