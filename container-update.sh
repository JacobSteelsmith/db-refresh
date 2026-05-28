#!/bin/bash
# Build and push the container image to ECR.

ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
REGION="us-east-1"   # Change to your region
REGISTRY="${ACCOUNT_ID}.dkr.ecr.${REGION}.amazonaws.com"

aws ecr get-login-password --region "${REGION}" | docker login --username AWS --password-stdin "${REGISTRY}"

docker build -t db-refresh .
docker tag db-refresh:latest "${REGISTRY}/db-refresh:latest"
docker push "${REGISTRY}/db-refresh:latest"
