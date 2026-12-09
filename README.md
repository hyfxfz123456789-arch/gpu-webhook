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

测试将 JSON Patch 应用到原始 Pod 后再调用 Mutating，检查补丁的幂等性。当前验证使用本地 AdmissionReview 和 GPU 模拟输入。`/validate` 仍返回策略尚未启用的准入拒绝，集群接入需等 Validating 和部署阶段完成。
