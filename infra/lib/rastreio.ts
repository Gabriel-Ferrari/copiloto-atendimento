import * as ecs from 'aws-cdk-lib/aws-ecs';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as logs from 'aws-cdk-lib/aws-logs';

/** O coletor do ADOT (a distribuição da AWS do OpenTelemetry Collector), com versão fixa. */
const COLETOR = 'public.ecr.aws/aws-observability/aws-otel-collector:v0.51.0';

/** Onde a app manda os spans (src/copiloto/rastreio.py): o coletor na mesma tarefa, que divide o localhost. */
export const AMBIENTE_DO_RASTREIO = { OTEL_EXPORTER_OTLP_ENDPOINT: 'http://localhost:4318' };

/**
 * Põe o coletor ao lado do contêiner da app: recebe os spans por OTLP e manda ao X-Ray. A config `ecs-xray.yaml`
 * vem na imagem e só cuida de traces. Não é essencial: se ele cair, a app segue no ar, só sem rastreio.
 */
export function ligarRastreio(tarefa: ecs.TaskDefinition, grupo: logs.ILogGroup): void {
    tarefa.addContainer('coletor', {
        image: ecs.ContainerImage.fromRegistry(COLETOR),
        command: ['--config=/etc/ecs/ecs-xray.yaml'],
        essential: false,
        memoryReservationMiB: 64, // uns 40 MB parado; sai da folga da tarefa
        logging: ecs.LogDrivers.awsLogs({ streamPrefix: 'coletor', logGroup: grupo }),
    });
    // Gravar traces e ler as regras de amostragem. O X-Ray não tem permissão por recurso: a política gerenciada já é
    // o mínimo.
    tarefa.taskRole.addManagedPolicy(iam.ManagedPolicy.fromAwsManagedPolicyName('AWSXrayWriteOnlyAccess'));
}
