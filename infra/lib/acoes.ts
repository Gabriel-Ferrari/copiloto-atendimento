import * as cdk from 'aws-cdk-lib/core';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';

/**
 * O registro de ações (src/copiloto/memoria/registro.py): bloqueios, contestações e devoluções de cada cliente.
 * A chave é o cliente e `tipo#referencia`. A app grava com escrita condicional (`attribute_not_exists`): das duas
 * chamadas que chegam juntas, de dois workers, uma grava e a outra recebe o protocolo da primeira.
 */
export class Acoes extends Construct {
    readonly tabela: dynamodb.Table;

    constructor(scope: Construct, id: string) {
        super(scope, id);
        this.tabela = new dynamodb.Table(this, 'Tabela', {
            partitionKey: { name: 'cliente_id', type: dynamodb.AttributeType.STRING },
            sortKey: { name: 'acao', type: dynamodb.AttributeType.STRING },
            // Sob demanda: paga por pedido, sem capacidade parada; a demo grava poucas ações por dia.
            billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
            // A stack é destrutível (`cdk destroy` apaga tudo). Num banco de verdade: RETAIN e point-in-time recovery.
            removalPolicy: cdk.RemovalPolicy.DESTROY,
        });
    }

    /** Menor privilégio: ler uma ação, gravar uma nova e listar as do cliente. Ninguém altera nem apaga uma ação. */
    permitir(quem: iam.IGrantable): void {
        this.tabela.grant(quem, 'dynamodb:GetItem', 'dynamodb:PutItem', 'dynamodb:Query');
    }
}
