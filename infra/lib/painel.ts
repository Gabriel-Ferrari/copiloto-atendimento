import * as cdk from 'aws-cdk-lib/core';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import { HttpCodeElb, HttpCodeTarget } from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import { Construct } from 'constructs';
import { Acoes } from './acoes';
import { Api } from './api';
import { Auditoria } from './auditoria';
import { Banco } from './banco';
import { Filas } from './filas';
import { Redis } from './redis';
import { Worker } from './worker';

export interface PainelProps {
    readonly api: Api;
    readonly banco: Banco;
    readonly acoes: Acoes;
    readonly auditoria: Auditoria;
    /** Filas, Redis e worker: só com os especialistas remotos. */
    readonly remoto?: { readonly filas: Filas; readonly redis: Redis; readonly worker: Worker };
}

const CINCO_MIN = cdk.Duration.minutes(5);

/** Uma métrica do Bedrock para cada modelo chamado (o nome do perfil vem da própria métrica). */
function bedrock(metrica: string, estatistica: string, rotulo: string): cloudwatch.SearchExpression {
    return new cloudwatch.SearchExpression({
        expression: `SEARCH('{AWS/Bedrock,ModelId} MetricName="${metrica}"', '${estatistica}', 300)`,
        label: rotulo,
        period: CINCO_MIN,
    });
}

/** Uma linha por assunto, com o nome da fila como rótulo. */
function porFila(filas: Record<string, sqs.Queue>, metrica: (fila: sqs.Queue, rotulo: string) => cloudwatch.IMetric) {
    return Object.entries(filas).map(([assunto, fila]) => metrica(fila, assunto));
}

/** O pico em cada 5 min: a fila que encheu e esvaziou no intervalo não some do gráfico. */
function maximo(rotulo: string): cloudwatch.MetricOptions {
    return { period: CINCO_MIN, statistic: 'Maximum', label: rotulo };
}

/** Uma métrica do nó do ElastiCache (dimensão `CacheClusterId`). */
function redis(no: string, metrica: string, estatistica: string, rotulo: string): cloudwatch.Metric {
    return new cloudwatch.Metric({
        namespace: 'AWS/ElastiCache',
        metricName: metrica,
        dimensionsMap: { CacheClusterId: no },
        statistic: estatistica,
        label: rotulo,
        period: CINCO_MIN,
    });
}

/** Painel do CloudWatch: o copiloto inteiro numa tela, do pedido que chega ao modelo que responde. */
export class Painel extends Construct {
    readonly painel: cloudwatch.Dashboard;
    /** Um pedido na DLQ é um atendimento que falhou 3 vezes no worker: o atendente viu o erro. */
    readonly alarmeDaDlq?: cloudwatch.Alarm;

    constructor(scope: Construct, id: string, props: PainelProps) {
        super(scope, id);
        const { servico } = props.api;
        const banco = props.banco.instancia;
        const largura = 8;

        this.painel = new cloudwatch.Dashboard(this, 'Painel', {
            dashboardName: 'Copiloto',
            defaultInterval: cdk.Duration.hours(3),
        });

        this.painel.addWidgets(
            new cloudwatch.GraphWidget({
                title: 'Pedidos à API',
                width: largura,
                left: [servico.loadBalancer.metrics.requestCount({ period: CINCO_MIN, label: 'pedidos' })],
                right: [
                    servico.targetGroup.metrics.httpCodeTarget(HttpCodeTarget.TARGET_5XX_COUNT, {
                        period: CINCO_MIN,
                        label: 'erros 5xx da API',
                    }),
                    servico.loadBalancer.metrics.httpCodeElb(HttpCodeElb.ELB_5XX_COUNT, {
                        period: CINCO_MIN,
                        label: '5xx do ALB (sem tarefa saudável)',
                    }),
                ],
            }),
            new cloudwatch.GraphWidget({
                title: 'Bedrock: chamadas e limites',
                width: largura,
                left: [bedrock('Invocations', 'Sum', 'chamadas')],
                right: [
                    bedrock('InvocationThrottles', 'Sum', 'barradas por limite'),
                    bedrock('InvocationClientErrors', 'Sum', 'erros do pedido'),
                    bedrock('InvocationServerErrors', 'Sum', 'erros do Bedrock'),
                ],
            }),
            new cloudwatch.GraphWidget({
                title: 'Bedrock: tokens e latência',
                width: largura,
                left: [bedrock('InputTokenCount', 'Sum', 'tokens de entrada'), bedrock('OutputTokenCount', 'Sum', 'tokens de saída')],
                right: [bedrock('InvocationLatency', 'p90', 'latência p90 (ms)')],
            }),
        );

        this.painel.addWidgets(
            new cloudwatch.GraphWidget({
                title: 'Tarefa da API (Fargate)',
                width: largura,
                left: [
                    servico.service.metricCpuUtilization({ period: CINCO_MIN, label: 'CPU %' }),
                    servico.service.metricMemoryUtilization({ period: CINCO_MIN, label: 'memória %' }),
                ],
            }),
            new cloudwatch.GraphWidget({
                title: 'Banco (RDS)',
                width: largura,
                left: [banco.metricCPUUtilization({ period: CINCO_MIN, label: 'CPU %' })],
                right: [banco.metricDatabaseConnections({ period: CINCO_MIN, label: 'conexões' })],
            }),
            new cloudwatch.SingleValueWidget({
                title: 'Espaço livre no banco',
                width: largura,
                metrics: [banco.metricFreeStorageSpace({ period: CINCO_MIN, label: 'bytes livres' })],
            }),
        );

        this.painel.addWidgets(
            new cloudwatch.GraphWidget({
                title: 'API: tempo de resposta e tarefas saudáveis',
                width: props.remoto ? 12 : 24,
                left: [
                    servico.targetGroup.metrics.targetResponseTime({ period: CINCO_MIN, statistic: 'p90', label: 'p90 (s)' }),
                ],
                right: [
                    servico.targetGroup.metrics.healthyHostCount({ period: CINCO_MIN, statistic: 'Minimum', label: 'tarefas saudáveis' }),
                    servico.targetGroup.metrics.unhealthyHostCount({ period: CINCO_MIN, statistic: 'Maximum', label: 'tarefas com problema' }),
                ],
            }),
        );

        if (props.remoto) {
            const { filas: { topico, filas, dlqs }, redis: redisDoPainel, worker } = props.remoto;
            this.painel.addWidgets(
                new cloudwatch.GraphWidget({
                    title: 'SNS: pedidos da API para as filas',
                    width: 12,
                    left: [
                        topico.metricNumberOfMessagesPublished({ period: CINCO_MIN, label: 'publicados pela API' }),
                        topico.metricNumberOfNotificationsDelivered({ period: CINCO_MIN, label: 'entregues às filas' }),
                    ],
                    right: [topico.metricNumberOfNotificationsFailed({ period: CINCO_MIN, label: 'falhas de entrega' })],
                }),
            );

            // As filas dos especialistas: o que espera o worker, há quanto tempo, e o que ele está rodando agora.
            this.painel.addWidgets(
                new cloudwatch.GraphWidget({
                    title: 'Filas: pedidos esperando o worker',
                    width: largura,
                    left: porFila(filas, (fila, rotulo) => fila.metricApproximateNumberOfMessagesVisible(maximo(rotulo))),
                }),
                new cloudwatch.GraphWidget({
                    title: 'Filas: idade do pedido mais antigo (s)',
                    width: largura,
                    left: porFila(filas, (fila, rotulo) => fila.metricApproximateAgeOfOldestMessage(maximo(rotulo))),
                }),
                new cloudwatch.GraphWidget({
                    title: 'Filas: pedidos em processamento',
                    width: largura,
                    left: porFila(filas, (fila, rotulo) => fila.metricApproximateNumberOfMessagesNotVisible(maximo(rotulo))),
                }),
            );

            // Sem assinatura de e-mail: o alarme aparece no painel e no console. Para avisar alguém, é um tópico SNS
            // na ação dele.
            const minuto = cdk.Duration.minutes(1);
            this.alarmeDaDlq = new cloudwatch.Alarm(this, 'DlqComPedido', {
                alarmName: 'copiloto-dlq-com-pedido',
                alarmDescription: 'Um pedido falhou 3 vezes no worker e foi para a DLQ do assunto.',
                metric: new cloudwatch.MathExpression({
                    expression: `SUM([${Object.keys(dlqs).map((_, i) => `d${i}`).join(', ')}])`,
                    usingMetrics: Object.fromEntries(
                        Object.values(dlqs).map((dlq, i) => [
                            `d${i}`,
                            dlq.metricApproximateNumberOfMessagesVisible({ period: minuto, statistic: 'Maximum' }),
                        ]),
                    ),
                    label: 'pedidos nas DLQs',
                    period: minuto,
                }),
                threshold: 1,
                comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
                evaluationPeriods: 1,
                // Fila parada não publica métrica: sem dado é sem pedido na DLQ.
                treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
            });

            this.painel.addWidgets(
                new cloudwatch.GraphWidget({
                    title: 'DLQ: pedidos que falharam 3 vezes',
                    width: largura,
                    left: porFila(dlqs, (dlq, rotulo) => dlq.metricApproximateNumberOfMessagesVisible(maximo(rotulo))),
                    leftAnnotations: [{ value: 1, label: 'alarme', color: cloudwatch.Color.RED }],
                }),
                new cloudwatch.GraphWidget({
                    title: 'Tarefas do worker (Fargate)',
                    width: largura,
                    left: [
                        worker.servico.metricCpuUtilization({ period: CINCO_MIN, label: 'CPU %' }),
                        worker.servico.metricMemoryUtilization({ period: CINCO_MIN, label: 'memória %' }),
                    ],
                }),
                new cloudwatch.GraphWidget({
                    title: 'Redis (ElastiCache, Valkey)',
                    width: largura,
                    left: [
                        redis(redisDoPainel.no, 'EngineCPUUtilization', 'Maximum', 'CPU do Valkey %'),
                        redis(redisDoPainel.no, 'DatabaseMemoryUsagePercentage', 'Maximum', 'memória usada %'),
                    ],
                    right: [redis(redisDoPainel.no, 'CurrConnections', 'Maximum', 'conexões (API e worker)')],
                }),
            );
        }

        // A escrita condicional barrada é a mesma ação pedida de novo (outro atendimento ou dois workers juntos).
        const { tabela } = props.acoes;
        this.painel.addWidgets(
            new cloudwatch.GraphWidget({
                title: 'Registro de ações (DynamoDB)',
                width: 24,
                left: [
                    tabela.metricConsumedWriteCapacityUnits({ period: CINCO_MIN, statistic: 'Sum', label: 'gravações (WCU)' }),
                    tabela.metricConsumedReadCapacityUnits({ period: CINCO_MIN, statistic: 'Sum', label: 'leituras (RCU)' }),
                ],
                right: [
                    tabela.metric('ConditionalCheckFailedRequests', {
                        period: CINCO_MIN,
                        statistic: 'Sum',
                        label: 'ação repetida barrada',
                    }),
                ],
            }),
        );

        // O juiz assíncrono (src/copiloto/lambdas/juiz.py), pelas métricas EMF do log: a concordância com o atendente
        // (aprovar sem mexer é resposta boa) e quantas sugestões falharam em cada critério. Ao lado, as duas Lambdas.
        const { trilha, juiz } = props.auditoria;
        const doJuiz = (metricName: string, statistic: string, label: string) =>
            new cloudwatch.Metric({ namespace: 'Copiloto/Juiz', metricName, statistic, label, period: cdk.Duration.hours(1) });
        this.painel.addWidgets(
            new cloudwatch.GraphWidget({
                title: 'Juiz: concordância com o atendente (%)',
                width: largura,
                left: [
                    new cloudwatch.MathExpression({
                        expression: '100 * concorda',
                        usingMetrics: { concorda: doJuiz('Concorda', 'Average', 'concorda') },
                        label: 'concordância',
                        period: cdk.Duration.hours(1),
                    }),
                ],
                leftYAxis: { min: 0, max: 100 },
            }),
            new cloudwatch.GraphWidget({
                title: 'Juiz: sugestões com falha, por critério',
                width: largura,
                stacked: true,
                left: ['fundamentada', 'uma_voz', 'pedidos_indevidos', 'jargoes', 'acolhe', 'proximo_passo'].map((c) =>
                    doJuiz(`Falha_${c}`, 'Sum', c),
                ),
            }),
            new cloudwatch.GraphWidget({
                title: 'Lambdas da trilha: execuções e erros',
                width: largura,
                left: [
                    trilha.metricInvocations({ period: CINCO_MIN, label: 'trilha' }),
                    juiz.metricInvocations({ period: CINCO_MIN, label: 'juiz' }),
                ],
                right: [
                    trilha.metricErrors({ period: CINCO_MIN, label: 'erros da trilha' }),
                    juiz.metricErrors({ period: CINCO_MIN, label: 'erros do juiz' }),
                ],
            }),
        );

        // Os avisos da API e do worker: modelo que falhou e passou a vez na fila, token recusado, exceções. O
        // @logStream diz de onde veio (api/… ou worker/…).
        this.painel.addWidgets(
            new cloudwatch.LogQueryWidget({
                title: 'Avisos e erros da API e do worker',
                width: 24,
                height: 8,
                logGroupNames: [props.api.logs.logGroupName, ...(props.remoto ? [props.remoto.worker.logs.logGroupName] : [])],
                queryLines: [
                    'fields @timestamp, @logStream, @message',
                    'filter @message like /WARNING|ERROR|Traceback|Exception/',
                    'sort @timestamp desc',
                    'limit 50',
                ],
            }),
        );
    }
}
