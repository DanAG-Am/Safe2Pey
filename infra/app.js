const cdk = require("aws-cdk-lib");
const path = require("path");

class Safe2PeyStack extends cdk.Stack {
  constructor(scope, id, props) {
    super(scope, id, props);
    const mode = this.node.tryGetContext("mode") || "demo";
    if (!["demo", "pey"].includes(mode)) throw new Error("mode must be demo or pey");
    const table = new cdk.aws_dynamodb.Table(this, "Safe2PeyOrders", {
      partitionKey: { name: "pk", type: cdk.aws_dynamodb.AttributeType.STRING },
      sortKey: { name: "sk", type: cdk.aws_dynamodb.AttributeType.STRING },
      billingMode: cdk.aws_dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: "expires",
      removalPolicy: cdk.RemovalPolicy.RETAIN,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
    });
    const api = new cdk.aws_apigatewayv2.HttpApi(this, "Safe2PeyApi");
    const shopifySecretArn = this.node.tryGetContext("shopifySecretArn");
    const peySecretArn = this.node.tryGetContext("peySecretArn");
    if (mode === "pey" && (!shopifySecretArn || !peySecretArn)) {
      throw new Error("pey mode requires shopifySecretArn and peySecretArn");
    }
    const handler = new cdk.aws_lambda.Function(this, "Safe2PeyHandler", {
      runtime: cdk.aws_lambda.Runtime.PYTHON_3_12,
      handler: "api.app.lambda_handler",
      code: cdk.aws_lambda.Code.fromAsset(path.join(__dirname, ".."), {
        exclude: ["infra", "tests", "node_modules", ".git", ".safe2pey.db*", "__pycache__", "*.pyc", ".env", "*.md"],
      }),
      timeout: cdk.Duration.seconds(29),
      memorySize: 256,
      environment: {
        TABLE_NAME: table.tableName,
        MODE: mode,
        BASE_URL: api.apiEndpoint,
        AI_ENABLED: mode === "pey" ? "1" : "",
        ...(shopifySecretArn ? { SHOPIFY_SECRET_ARN: shopifySecretArn } : {}),
        ...(peySecretArn ? { PEY_SECRET_ARN: peySecretArn } : {}),
      },
    });
    table.grantReadWriteData(handler);
    handler.addToRolePolicy(new cdk.aws_iam.PolicyStatement({
      actions: ["secretsmanager:CreateSecret", "secretsmanager:PutSecretValue", "secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"],
      resources: [`arn:${this.partition}:secretsmanager:${this.region}:${this.account}:secret:safe2pey/shop/*`],
    }));
    if (shopifySecretArn) cdk.aws_secretsmanager.Secret.fromSecretCompleteArn(this, "ShopifyCredentials", shopifySecretArn).grantRead(handler);
    if (peySecretArn) cdk.aws_secretsmanager.Secret.fromSecretCompleteArn(this, "PeyCredentials", peySecretArn).grantRead(handler);
    if (mode === "pey") {
      handler.addToRolePolicy(new cdk.aws_iam.PolicyStatement({
        actions: ["bedrock:InvokeModel"],
        resources: [`arn:${this.partition}:bedrock:${this.region}::foundation-model/amazon.titan-text-lite-v1`],
      }));
    }
    api.addRoutes({
      path: "/{proxy+}",
      methods: [cdk.aws_apigatewayv2.HttpMethod.ANY],
      integration: new cdk.aws_apigatewayv2_integrations.HttpLambdaIntegration("Proxy", handler),
    });
    api.addRoutes({
      path: "/",
      methods: [cdk.aws_apigatewayv2.HttpMethod.GET],
      integration: new cdk.aws_apigatewayv2_integrations.HttpLambdaIntegration("Home", handler),
    });
    new cdk.aws_events.Rule(this, "PaymentDeadlineReview", {
      schedule: cdk.aws_events.Schedule.rate(cdk.Duration.minutes(15)),
      targets: [new cdk.aws_events_targets.LambdaFunction(handler)],
    });
    new cdk.CfnOutput(this, "AppUrl", { value: api.apiEndpoint });
    new cdk.CfnOutput(this, "ShopifyWebhookUrl", { value: `${api.apiEndpoint}/webhooks/shopify` });
    new cdk.CfnOutput(this, "PeyWebhookUrl", { value: `${api.apiEndpoint}/webhooks/pey` });
    new cdk.CfnOutput(this, "ShopifyCallbackUrl", { value: `${api.apiEndpoint}/auth/callback` });
    new cdk.CfnOutput(this, "CustomerPaymentProxyUrl", { value: `${api.apiEndpoint}/proxy/payment` });
  }
}

const app = new cdk.App();
new Safe2PeyStack(app, "Safe2Pey");
