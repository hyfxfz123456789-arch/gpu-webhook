#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mode=${1:?Usage: deploy.sh lab|base IMAGE ABSOLUTE_CERT_DIRECTORY}
image=${2:?Specify a pullable Webhook image}
certs=${3:?Specify the absolute path to the certificate directory}
case "$mode" in lab|base) ;; *) exit 2 ;; esac
[[ "$image" =~ ^[A-Za-z0-9._:/@-]+$ && "$image" != digital-admission-webhook:unconfigured ]]
[[ "$certs" = /* ]]
service=digital-admission-webhook
namespace=digital-system
openssl verify -CAfile "$certs/ca.crt" -purpose sslserver \
  -verify_hostname "$service.$namespace.svc" "$certs/tls.crt"
cmp -s <(openssl x509 -in "$certs/tls.crt" -pubkey -noout) \
  <(openssl pkey -in "$certs/tls.key" -pubout)
bundle=$(base64 -w 0 "$certs/ca.crt")

kubectl apply -f manifests/base/namespaces.yaml
kubectl -n "$namespace" create secret tls "$service-tls" --cert="$certs/tls.crt" \
  --key="$certs/tls.key" --dry-run=client -o yaml | kubectl apply -f -
kubectl kustomize "manifests/$mode" |
  sed "s|image: digital-admission-webhook:unconfigured|image: $image|" |
  kubectl apply -f -
kubectl -n "$namespace" rollout status "deployment/$service" --timeout=180s

# 注册放在最后，避免服务还未就绪时拦截目标命名空间的新 Pod。
{
  sed "s|__CA_BUNDLE__|$bundle|g" manifests/mutating-webhook.yaml
  printf '%s\n' '---'
  sed "s|__CA_BUNDLE__|$bundle|g" manifests/validating-webhook.yaml
} | kubectl apply -f -
