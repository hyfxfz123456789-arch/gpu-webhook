# Digital Admission Webhook

Python 3.12 和 FastAPI 实现的 Kubernetes Admission Webhook。目标范围是 `digital-employee` 中的 Pod CREATE。部署类资源生成的 Pod 进入相同范围，Pod Binding 及其他子资源请求直接放行。

## 本地运行

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-test.txt
python -m pytest -q
uvicorn app.main:app --host 127.0.0.1 --port 8443
```

`/healthz` 和 `/readyz` 在服务成功启动后可用。服务启动时加载 `config/profiles.yaml`，可用 `ADMISSION_CONFIG` 指定挂载后的配置文件。配置错误会阻止服务启动。

## Mutating 规则

`/mutate` 接收 AdmissionReview v1，回传请求 UID。需要修改时返回 Base64 编码的 JSON Patch。

- GPU 和存储 Pod 的每个有效 required node affinity 分支都会增加对应的节点池约束，已有兼容条件和其他 affinity 会保留。遇到节点池冲突时返回准入拒绝。
- GPU 和存储 Pod 会补齐专用污点的精确容忍。普通 Pod 只应用业务容器资源默认值。
- 单容器 Pod 的普通容器是业务容器。多容器 Pod 用与 `app` 标签同名的普通容器匹配业务模板。其他普通容器、Sidecar 和 Init Container 保留自己的 CPU 和内存配置。
- 当 CPU 或内存只填写一侧，缺失的另一侧会参考模板补齐，同时保持 Request 不超过 Limit。显式资源配置不会被覆盖。资源上限检查留给 Validating 阶段。
- 只有显式申请 `nvidia.com/gpu` 的 GPU 工作负载容器才会补显存和算力。已提供的值和调度器名称会保留。GPU 默认值可由 `inject_gpu_defaults` 关闭，以便由 HAMi 管理默认值。

配置包含 14 个业务模板。CPU、内存上限按默认 Limit 的两倍初始化。GPU 显存上限属于实验值，实际准入前应按 HAMi 上报的可分配显存校准。本文示例开启 Webhook 自己的 GPU 补值，HAMi 联合部署应使用单一默认值来源，并验证实际版本与调用顺序。

## 验证状态

```bash
python -m pytest -q
python -m pytest -q tests/test_mutating.py tests/test_admission.py
```

测试将 JSON Patch 应用到原始 Pod 后再调用 Mutating 和 Validating，检查幂等性及最终准入结果。当前验证使用本地 AdmissionReview 和 GPU 模拟输入。

## Validating 规则

`/validate` 接收变更后的 Pod。准入响应包含原始 UID 和允许或拒绝结果。

- 验证业务标签、GPU 声明和调度器，检查每个有效 required affinity 分支及专用污点容忍，并拒绝 Pod CREATE 指定 `nodeName`。
- 验证业务容器 CPU、内存字段及 GPU 数量、显存和算力；按普通容器、原生 Sidecar、Init Container 运行峰值和 Pod overhead 计算资源上限。当前策略拒绝 Pod 级 `spec.resources`。
- 拒绝 privileged、未列入 `security.allowed_host_paths` 的 HostPath、`hami.io/webhook=ignore`、显式关闭 GPU 控制的 `CUDA_DISABLE_CONTROL`，以及 `security.blocked_env_names` 中的环境变量。默认不允许 HostPath，HAMi 版本特定的内部环境变量名单需在集成前确认。Webhook 只使用 AdmissionReview 送来的 Pod，不解析 Secret、ConfigMap 或 `envFrom` 指向的环境变量。

HAMi 尚需按实际版本验证其注入配置、策略开关和显示的 GPU 上报值。集群部署和端到端演练属于后续阶段。

## Kubernetes 部署文件

两份注册声明位于 `manifests/mutating-webhook.yaml` 和
`manifests/validating-webhook.yaml`。它们只匹配 `digital-employee`
中的 Pod CREATE，分别指向 Service 的 `/mutate` 和 `/validate`。
注册模板中的 `__CA_BUNDLE__` 由部署脚本替换为实际 CA。

`manifests/base` 的 Deployment 使用 3 个副本，要求有 3 个符合条件的
management 节点。`manifests/lab` 使用 1 个副本，适合没有专用节点池的实验集群。
Kustomize 使用 `config/profiles.yaml` 生成 ConfigMap，配置变更会触发 Deployment 滚动更新。

先构建并推送 Dockerfile 生成的镜像。如果使用私有仓库，请在
`digital-system` 中为 Deployment 使用的 ServiceAccount 配置镜像拉取凭据。
首次部署生成一套证书，后续部署复用同一目录。

```bash
bash scripts/generate-certs.sh "$PWD/certs"
bash scripts/deploy.sh lab REGISTRY/PROJECT/gpu-webhook:VERSION "$PWD/certs"
```

部署脚本在 Deployment 就绪后才注册准入规则。注册后，若 Webhook 无法访问，
Kubernetes 会按 `failurePolicy: Fail` 拒绝目标命名空间的新 Pod。
验收时可用 `kubectl create --dry-run=server -f POD.yaml -o yaml` 观察准入结果。
需要解除准入时，先移除两份 WebhookConfiguration，再停服务。
