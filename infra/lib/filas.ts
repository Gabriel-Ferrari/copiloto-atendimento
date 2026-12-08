import * as cdk from 'aws-cdk-lib/core';
import * as sns from 'aws-cdk-lib/aws-sns';
import * as subscriptions from 'aws-cdk-lib/aws-sns-subscriptions';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import { Construct } from 'constructs';

/** Os especialistas que rodam no worker (src/copiloto/agentes/especialistas.py); o teste da infra confere a lista. */
export const ASSUNTOS = ['cartoes', 'pix', 'conta'];

/** O padrão do FILA_PREFIXO da app: a fila de cada assunto é <prefixo><assunto>, e a DLQ, <prefixo><assunto>-dlq. */
export const PREFIXO = 'copiloto-';

/** Recebimentos de um pedido antes de ele ir para a DLQ (o TENTATIVAS do transporte.py). */
const TENTATIVAS = 3;

/**
 * Maior que a espera da API (FILA_ESPERA_SEGUNDOS, 120 s), com folga para a fila de modelos de reserva. Se vencer
 * com o agente ainda rodando, a mensagem reaparece para outro worker e o modelo é chamado duas vezes.
 */
const VISIBILIDADE = cdk.Duration.minutes(5);

/**
 * O caminho do pedido até o worker: a API publica no tópico com o atributo `assunto`, e cada especialista tem a sua
 * fila, inscrita com filtro nesse atributo. Na AWS, quem cria tudo é o CDK; a app só acha as filas pelo nome.
 */
export class Filas extends Construct {
    readonly topico: sns.Topic;
    readonly filas: Record<string, sqs.Queue> = {};
    readonly dlqs: Record<string, sqs.Queue> = {};

    constructor(scope: Construct, id: string) {
        super(scope, id);

        this.topico = new sns.Topic(this, 'Pedidos', { topicName: `${PREFIXO}pedidos` });

        for (const assunto of ASSUNTOS) {
            // 14 dias, o máximo: dá tempo de ver o que falhou e devolver à fila (redrive) depois de corrigir.
            const dlq = new sqs.Queue(this, `Dlq-${assunto}`, {
                queueName: `${PREFIXO}${assunto}-dlq`,
                retentionPeriod: cdk.Duration.days(14),
            });
            const fila = new sqs.Queue(this, `Fila-${assunto}`, {
                queueName: `${PREFIXO}${assunto}`,
                visibilityTimeout: VISIBILIDADE,
                // Long polling: a leitura espera até 20 s por mensagem, em vez de voltar vazia (e cobrada) na hora.
                receiveMessageWaitTime: cdk.Duration.seconds(20),
                deadLetterQueue: { queue: dlq, maxReceiveCount: TENTATIVAS },
            });
            // A inscrição já cria a policy da fila que deixa o tópico entregar nela.
            this.topico.addSubscription(
                new subscriptions.SqsSubscription(fila, {
                    // Raw: a fila recebe o corpo como a API publicou, sem o envelope do SNS.
                    rawMessageDelivery: true,
                    filterPolicy: { assunto: sns.SubscriptionFilter.stringFilter({ allowlist: [assunto] }) },
                }),
            );
            this.filas[assunto] = fila;
            this.dlqs[assunto] = dlq;
        }
    }
}
