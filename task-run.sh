#!/bin/bash
# Manually trigger the Fargate refresh task.

TASK_DEF=$(aws cloudformation describe-stacks --stack-name db-refresh \
    --query "Stacks[0].Outputs[?OutputKey=='TaskDefinitionArn'].OutputValue" --output text)

TASK_SG=$(aws cloudformation describe-stacks --stack-name db-refresh \
    --query "Stacks[0].Outputs[?OutputKey=='TaskSecurityGroupId'].OutputValue" --output text)

# Replace with your subnet IDs
SUBNETS="subnet-XXXXXXXX,subnet-YYYYYYYY"

aws ecs run-task \
    --cluster db-refresh \
    --task-definition "${TASK_DEF}" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[${SUBNETS}],securityGroups=[${TASK_SG}],assignPublicIp=ENABLED}"
