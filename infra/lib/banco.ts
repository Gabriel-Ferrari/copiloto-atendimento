import * as cdk from 'aws-cdk-lib/core';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as rds from 'aws-cdk-lib/aws-rds';
import { Construct } from 'constructs';

export interface BancoProps {
    readonly vpc: ec2.IVpc;
}

/**
 * Postgres com pgvector: memória curta (checkpointer do LangGraph) e longa (store com busca semântica).
 * A extensão `vector` já vem no RDS; o `store.setup()` da API a cria no primeiro start.
 */
export class Banco extends Construct {
    readonly instancia: rds.DatabaseInstance;

    constructor(scope: Construct, id: string, props: BancoProps) {
        super(scope, id);

        this.instancia = new rds.DatabaseInstance(this, 'Postgres', {
            engine: rds.DatabaseInstanceEngine.postgres({ version: rds.PostgresEngineVersion.VER_17 }),
            instanceType: ec2.InstanceType.of(ec2.InstanceClass.T4G, ec2.InstanceSize.MICRO), // a menor
            vpc: props.vpc,
            vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED },
            publiclyAccessible: false,
            databaseName: 'copiloto',
            // Usuário e senha gerados num segredo do Secrets Manager: ninguém digita nem vê a senha.
            credentials: rds.Credentials.fromGeneratedSecret('copiloto'),
            allocatedStorage: 20,
            storageType: rds.StorageType.GP3,
            storageEncrypted: true,
            multiAz: false, // shortcut: uma zona só; para produção, multiAz: true (o dobro do preço)
            backupRetention: cdk.Duration.days(1),
            deleteAutomatedBackups: true,
            // Projeto de demonstração: o destroy apaga o banco sem snapshot (um snapshot esquecido cobra por mês).
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            deletionProtection: false,
        });
    }
}
