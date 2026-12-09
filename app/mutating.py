from copy import deepcopy
from typing import Any

from .config import DedicatedPool, Profile, Settings
from .quantity import quantity

GPU = "nvidia.com/gpu"
GPU_MEMORY = "nvidia.com/gpumem"
GPU_CORES = "nvidia.com/gpucores"
GPU_KEYS = {GPU, GPU_MEMORY, GPU_CORES}


def build_patch(pod: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    app_name, profile, spec = classify(pod, settings)
    primary = business_container(spec["containers"], app_name)

    patch = []
    if profile.workload_type != "general":
        pool = getattr(settings.node_pools, profile.workload_type)
        affinity = dedicated_affinity(spec, pool)
        if affinity != spec.get("affinity"):
            patch.append(add("/spec/affinity", affinity))
        toleration = dedicated_toleration(pool)
        tolerations = spec.get("tolerations") or []
        if not any(same_toleration(item, toleration) for item in tolerations):
            patch.append(add("/spec/tolerations", [*tolerations, toleration]))

    for field in ("containers", "initContainers"):
        for index, container in enumerate(spec.get(field) or []):
            original = container.get("resources") or {}
            resources = deepcopy(original)
            if field == "containers" and index == primary:
                fill_cpu_memory(resources, profile)
            fill_gpu(resources, profile, settings.inject_gpu_defaults)
            if resources != original:
                patch.append(add(f"/spec/{field}/{index}/resources", resources))
    return patch


def classify(pod, settings):
    labels = (pod.get("metadata") or {}).get("labels") or {}
    app_name = labels.get("app")
    profile = settings.profiles.get(app_name)
    if profile is None:
        raise ValueError("app label must name a configured profile")
    if labels.get("workload-type") != profile.workload_type:
        raise ValueError(f"workload-type must be {profile.workload_type!r} for app {app_name!r}")
    spec = pod.get("spec")
    if not isinstance(spec, dict) or not spec.get("containers"):
        raise ValueError("Pod spec.containers must contain a business container")
    return app_name, profile, spec


def business_container(containers, app_name):
    if len(containers) == 1:
        return 0
    matching = [index for index, container in enumerate(containers) if container.get("name") == app_name]
    if len(matching) != 1:
        raise ValueError("multi-container Pods must name the business container after the app label")
    return matching[0]


def add(path: str, value: Any) -> dict[str, Any]:
    return {"op": "add", "path": path, "value": value}


def dedicated_affinity(spec: dict[str, Any], pool: DedicatedPool) -> dict[str, Any]:
    node_selector = spec.get("nodeSelector") or {}
    if pool.label_key in node_selector and node_selector[pool.label_key] != pool.label_value:
        raise ValueError(f"nodeSelector conflicts with {pool.label_key}={pool.label_value}")

    affinity = deepcopy(spec.get("affinity") or {})
    node_affinity = affinity.get("nodeAffinity") or {}
    affinity["nodeAffinity"] = node_affinity
    required = node_affinity.get("requiredDuringSchedulingIgnoredDuringExecution")
    restriction = {"key": pool.label_key, "operator": "In", "values": [pool.label_value]}
    if required is None:
        node_affinity["requiredDuringSchedulingIgnoredDuringExecution"] = {
            "nodeSelectorTerms": [{"matchExpressions": [restriction]}],
        }
        return affinity

    terms = required.get("nodeSelectorTerms") or []
    effective = [term for term in terms if term.get("matchExpressions") or term.get("matchFields")]
    if not effective:
        raise ValueError("required node affinity must contain a nonempty selector term")

    # OR 分支之间不能新增可匹配范围，节点池约束必须和每个有效分支做 AND。
    for term in effective:
        expressions = term.get("matchExpressions") or []
        pool_constraints = [item for item in expressions if item.get("key") == pool.label_key]
        if any(not matches_label(item, pool.label_value) for item in pool_constraints):
            raise ValueError(f"node affinity conflicts with {pool.label_key}={pool.label_value}")
        if restriction not in expressions:
            term["matchExpressions"] = [*expressions, restriction]
    return affinity


def matches_label(requirement: dict[str, Any], label_value: str) -> bool:
    operator = requirement.get("operator")
    values = requirement.get("values") or []
    if operator == "In":
        return label_value in values
    if operator == "NotIn":
        return label_value not in values
    if operator == "Exists":
        return True
    if operator in {"Gt", "Lt"} and len(values) == 1:
        try:
            actual, threshold = int(label_value), int(values[0])
        except (TypeError, ValueError):
            return False
        return actual > threshold if operator == "Gt" else actual < threshold
    return False


def dedicated_toleration(pool: DedicatedPool) -> dict[str, str]:
    return {"key": pool.taint_key, "operator": "Equal", "value": pool.taint_value, "effect": pool.taint_effect}


def same_toleration(item: dict[str, Any], expected: dict[str, str]) -> bool:
    # Kubernetes 把省略的 operator 视为 Equal。
    return all(item.get(key, "Equal" if key == "operator" else "") == value for key, value in expected.items())


def fill_cpu_memory(resources: dict[str, Any], profile: Profile) -> None:
    requests = resources.get("requests") or {}
    limits = resources.get("limits") or {}
    for name in ("cpu", "memory"):
        default_request = getattr(profile.requests, name)
        default_limit = getattr(profile.limits, name)
        if name not in requests:
            limit = limits.get(name, default_limit)
            requests[name] = min((default_request, limit), key=resource_quantity)
        if name not in limits:
            limits[name] = max((default_limit, requests[name]), key=resource_quantity)
        if resource_quantity(requests[name]) > resource_quantity(limits[name]):
            raise ValueError(f"{name} request exceeds its limit")
    resources["requests"], resources["limits"] = requests, limits


def resource_quantity(value: Any):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("resource quantity must be a number or a string")
    result = quantity(str(value))
    if result < 0:
        raise ValueError("resource quantity cannot be negative")
    return result


def fill_gpu(resources: dict[str, Any], profile: Profile, enabled: bool) -> None:
    requests = resources.get("requests") or {}
    limits = resources.get("limits") or {}
    keys = requests.keys() | limits.keys()
    validate_gpu_keys(keys)

    gpu_declared = any(GPU in section and resource_quantity(section[GPU]) > 0 for section in (requests, limits))
    if not gpu_declared:
        if keys & {GPU_MEMORY, GPU_CORES}:
            raise ValueError("GPU memory and cores require an explicit GPU request")
        return
    if profile.workload_type != "gpu":
        raise ValueError("only GPU workloads may request a GPU")
    if not enabled:
        return

    # 只给已申请 GPU 的容器补值，保留用户或其他准入控制器提供的值。
    for key, default in ((GPU_MEMORY, profile.gpu_memory_default), (GPU_CORES, profile.gpu_cores_default)):
        if key not in limits:
            limits[key] = requests.get(key, default)
    resources["limits"] = limits

def validate_gpu_keys(keys):
    other_gpu = []
    for key in keys - GPU_KEYS:
        domain, _, name = key.partition("/")
        if domain == "nvidia.com" or ("/" in key and ("gpu" in domain.lower() or "gpu" in name.lower())):
            other_gpu.append(key)
    if other_gpu:
        raise ValueError(f"unsupported GPU resources: {', '.join(sorted(other_gpu))}")
