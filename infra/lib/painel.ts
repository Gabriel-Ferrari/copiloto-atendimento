import * as cdk from 'aws-cdk-lib/core';
import * as cloudwatch from 'aws-cdk-lib/aws-cloudwatch';
import { HttpCodeElb, HttpCodeTarget } from 'aws-cdk-lib/aws-elasticloadbalancingv2';
import { Construct } from 'constructs';
import { Api } from './api';
import { Banco } from './banco';

export interface PainelProps {
    readonly api: Api;
    readonly banco: Banco;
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

/** Painel do CloudWatch: o copiloto inteiro numa tela, do pedido que chega ao modelo que responde. */
export class Painel extends Construct {
    readonly painel: cloudwatch.Dashboard;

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

        // Os avisos da API: modelo que falhou e passou a vez na fila, token recusado, exceções.
        this.painel.addWidgets(
            new cloudwatch.LogQueryWidget({
                title: 'Avisos e erros da API',
                width: 24,
                height: 8,
                logGroupNames: [props.api.logs.logGroupName],
                queryLines: [
                    'fields @timestamp, @message',
                    'filter @message like /WARNING|ERROR|Traceback|Exception/',
                    'sort @timestamp desc',
                    'limit 50',
                ],
            }),
        );
    }
}
