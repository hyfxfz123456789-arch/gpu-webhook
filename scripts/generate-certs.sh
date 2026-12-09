#!/usr/bin/env bash
set -euo pipefail

output=${1:?Usage: generate-certs.sh NEW_DIRECTORY}
umask 077
mkdir -- "$output"
service=digital-admission-webhook.digital-system.svc
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 365 \
  -subj "/CN=$service CA" -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' -keyout "$output/ca.key" -out "$output/ca.crt"
openssl req -new -newkey rsa:2048 -nodes \
  -subj "/CN=$service" -keyout "$output/tls.key" -out "$output/server.csr"
printf 'subjectAltName=DNS:%s\nextendedKeyUsage=serverAuth\n' "$service" >"$output/server.ext"
openssl x509 -req -in "$output/server.csr" -CA "$output/ca.crt" -CAkey "$output/ca.key" \
  -CAcreateserial -days 180 -sha256 -extfile "$output/server.ext" -out "$output/tls.crt"
openssl verify -CAfile "$output/ca.crt" -purpose sslserver -verify_hostname "$service" "$output/tls.crt"
