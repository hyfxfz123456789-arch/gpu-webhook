from .mutating import (
    GPU, GPU_CORES, GPU_KEYS, GPU_MEMORY, business_container, classify,
    matches_label, resource_quantity, validate_gpu_keys,
)


def validate_pod(pod, settings):
    app, profile, spec = classify(pod, settings)
    if spec.get("nodeName"):
        raise ValueError("spec.nodeName is forbidden on Pod CREATE")
    gpu_workload = profile.workload_type == "gpu"
    scheduler = settings.scheduler.gpu if gpu_workload else settings.scheduler.default
    if (spec.get("schedulerName") or "default-scheduler") != scheduler:
        raise ValueError(f"schedulerName must be {scheduler!r}")

    check_scheduling(spec, profile.workload_type, settings.node_pools)
    check_security(pod, spec, settings.security)
    check_resources(spec, profile, business_container(spec["containers"], app))


def check_scheduling(spec, workload, pools):
    for name in ("gpu", "storage", "management"):
        pool = getattr(pools, name)
        tolerated = any(tolerates(item, pool) for item in spec.get("tolerations") or [])
        if tolerated and workload != name:
            raise ValueError(f"{workload} workload must not tolerate the {name} taint")
        if workload == name:
            if not tolerated:
                raise ValueError(f"{name} workload must tolerate its dedicated taint")
            require_pool_affinity(spec, pool)


def tolerates(item, pool):
    if item.get("effect") not in (None, "", pool.taint_effect):
        return False
    key = item.get("key") or ""
    if item.get("operator") == "Exists":
        return key in ("", pool.taint_key)
    return (
        item.get("operator") in (None, "", "Equal")
        and key == pool.taint_key
        and item.get("value", "") == pool.taint_value
    )


def require_pool_affinity(spec, pool):
    selector = spec.get("nodeSelector") or {}
    if pool.label_key in selector and selector[pool.label_key] != pool.label_value:
        raise ValueError(f"nodeSelector conflicts with {pool.label_key}={pool.label_value}")
    affinity = (spec.get("affinity") or {}).get("nodeAffinity") or {}
    required = affinity.get("requiredDuringSchedulingIgnoredDuringExecution") or {}
    branches = [
        term for term in required.get("nodeSelectorTerms") or []
        if term.get("matchExpressions") or term.get("matchFields")
    ]
    if not branches:
        raise ValueError("required node affinity must contain a nonempty selector term")

    # 每个有效分支都要能独立约束到专用节点池。
    for term in branches:
        checks = [item for item in term.get("matchExpressions") or [] if item.get("key") == pool.label_key]
        inclusion = [set(item.get("values") or []) for item in checks if item.get("operator") == "In"]
        if any(not matches_label(item, pool.label_value) for item in checks):
            raise ValueError(f"node affinity conflicts with {pool.label_key}={pool.label_value}")
        if not inclusion or {
            value for value in set.intersection(*inclusion)
            if all(matches_label(item, value) for item in checks)
        } != {pool.label_value}:
            raise ValueError(f"every required node affinity branch must restrict {pool.label_key}={pool.label_value}")


def check_resources(spec, profile, primary):
    if spec.get("resources"):
        raise ValueError("Pod-level resources are not supported by this resource policy")
    groups = (
        (spec["containers"], "containers"),
        (spec.get("initContainers") or [], "initContainers"),
    )
    gpu_requested = False
    for containers, group in groups:
        for index, container in enumerate(containers):
            resources = container.get("resources") or {}
            limits = resources.get("limits") or {}
            requests = resources.get("requests") or {}
            for name in ("cpu", "memory"):
                if group == "containers" and index == primary and (name not in requests or name not in limits):
                    raise ValueError(f"business container requires requests.{name} and limits.{name}")
                if name in limits and resource_quantity(requests.get(name, "0")) > resource_quantity(limits[name]):
                    raise ValueError(f"container {container.get('name')!r}: {name} request exceeds limit")
            gpu_requested |= check_gpu(requests, limits, profile)
    if profile.workload_type == "gpu" and not gpu_requested:
        raise ValueError("GPU workload must declare nvidia.com/gpu")
    for name in ("cpu", "memory"):
        ceiling = resource_quantity(getattr(profile.maximum, name))
        for section in ("requests", "limits"):
            if effective_total(spec, section, name) > ceiling:
                raise ValueError(f"Pod {section}.{name} exceeds maximum {getattr(profile.maximum, name)}")


def effective_total(spec, section, name):
    def amount(container):
        resources = container.get("resources") or {}
        return resource_quantity((resources.get(section) or {}).get(name, "0"))

    # 原生 Sidecar 会与后续 Init Container 和业务容器同时运行。
    sidecars = peak_init = 0
    for container in spec.get("initContainers") or []:
        value = amount(container)
        if container.get("restartPolicy") == "Always":
            sidecars += value
            peak_init = max(peak_init, sidecars)
        else:
            peak_init = max(peak_init, sidecars + value)
    steady = sidecars + sum(amount(container) for container in spec["containers"])
    overhead = resource_quantity((spec.get("overhead") or {}).get(name, "0"))
    return max(steady, peak_init) + overhead


def check_gpu(requests, limits, profile):
    keys = requests.keys() | limits.keys()
    validate_gpu_keys(keys)
    gpu_keys = keys & GPU_KEYS
    if not gpu_keys:
        return False
    if profile.workload_type != "gpu":
        raise ValueError("only GPU workloads may request GPU resources")
    if not GPU_KEYS <= limits.keys():
        raise ValueError("GPU container requires limits for GPU count, memory and cores")
    bounds = {GPU: 1, GPU_MEMORY: profile.gpu_memory_max, GPU_CORES: 100}
    for key, maximum in bounds.items():
        value = resource_quantity(limits[key])
        if value != value.to_integral_value() or not 1 <= value <= maximum:
            raise ValueError(f"{key} must be an integer between 1 and {maximum}")
        if key in requests and resource_quantity(requests[key]) != value:
            raise ValueError(f"{key} request must equal its limit")
    return True


def check_security(pod, spec, security):
    metadata = pod.get("metadata") or {}
    for kind in ("labels", "annotations"):
        if str((metadata.get(kind) or {}).get("hami.io/webhook", "")).lower() == "ignore":
            raise ValueError(f"metadata.{kind} requests skipping the HAMi webhook")

    for volume in spec.get("volumes") or []:
        host_path = volume.get("hostPath")
        if host_path is not None and host_path.get("path") not in security.allowed_host_paths:
            raise ValueError("hostPath is not allowlisted")

    for group in ("containers", "initContainers", "ephemeralContainers"):
        for container in spec.get(group) or []:
            if (container.get("securityContext") or {}).get("privileged") is True:
                raise ValueError(f"privileged container {container.get('name')!r} is forbidden")
            for env in container.get("env") or []:
                name = env.get("name")
                if name in security.blocked_env_names:
                    raise ValueError(f"environment variable {name} is forbidden by the configured policy")
                if name == "CUDA_DISABLE_CONTROL" and (
                    "valueFrom" in env or str(env.get("value", "")).strip().lower() in {"1", "true", "yes", "on"}
                ):
                    raise ValueError("CUDA_DISABLE_CONTROL must not disable GPU controls")
