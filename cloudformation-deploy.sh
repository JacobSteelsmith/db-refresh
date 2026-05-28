#!/bin/bash
# Deploy the CloudFormation stack.
# Fill in the parameter values below before running.

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
REGION="us-east-1"   # Change to your region
REGISTRY="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"

aws cloudformation deploy \
    --template-file template.yaml \
    --stack-name db-refresh \
    --capabilities CAPABILITY_IAM \
    --parameter-overrides \
        ProductionSecretArn="arn:aws:secretsmanager:${REGION}:${ACCOUNT_ID}:secret:prod/myapp/db-XXXXXX" \
        TestSecretArn="arn:aws:secretsmanager:${REGION}:${ACCOUNT_ID}:secret:test/myapp/db-XXXXXX" \
        VpcId="vpc-XXXXXXXX" \
        SubnetIds="subnet-XXXXXXXX,subnet-YYYYYYYY" \
        ImageUri="${REGISTRY}/db-refresh:latest" \
        Databases="myapp,myapp_reporting" \
        RefreshMinAcu="16"
        # Add encryption key ARN overrides here if your column_registry
        # defines ENCRYPTION_KEY_ENV_VARS entries.
        # Example:
        #   MyAppEncKeyArn="arn:aws:secretsmanager:${REGION}:${ACCOUNT_ID}:secret:prod/myapp/enc_key-XXXXXX"
