import jsonpatch
import pytest

from app.config import load_settings
from app.main import DEFAULT_CONFIG
from app.mutating import GPU, GPU_CORES, GPU_MEMORY, build_patch
from app.validating import validate_pod
from test_mutating import pod, terms


@pytest.fixture
def settings():
    return load_settings(DEFAULT_CONFIG)


def prepared(settings, name="frontend", workload="general"):
    source = pod(name, workload)
    if workload == "gpu":
        source["spec"]["containers"][0]["resources"] = {"limits": {GPU: "1"}}
        source["spec"]["schedulerName"] = "hami-scheduler"
    return jsonpatch.apply_patch(source, build_patch(source, settings))


@pytest.mark.parametrize(("name", "type"), [("frontend", "general"), ("redis", "storage"), ("embedding", "gpu")])
def test_mutated_pods_pass_validation(settings, name, type):
    validate_pod(prepared(settings, name, type), settings)


@pytest.mark.parametrize(("key", "value"), [
    (GPU, "2"), (GPU, "0"), (GPU_MEMORY, "16385"), (GPU_MEMORY, "1.1"),
    (GPU_CORES, "101"), (GPU_CORES, "0"),
])
def test_gpu_range(settings, key, value):
    source = prepared(settings, "embedding", "gpu")
    source["spec"]["containers"][0]["resources"]["limits"][key] = value
    with pytest.raises(ValueError, match=key):
        validate_pod(source, settings)


def test_gpu_resources_must_be_complete_and_consistent(settings):
    source = prepared(settings, "embedding", "gpu")
    resources = source["spec"]["containers"][0]["resources"]
    resources["requests"][GPU] = "2"
    with pytest.raises(ValueError, match="request must equal"):
        validate_pod(source, settings)
    del resources["limits"][GPU_MEMORY]
    with pytest.raises(ValueError, match="requires limits"):
        validate_pod(source, settings)


def test_business_container_resources_and_cumulative_sidecars(settings):
    source = prepared(settings)
    spec = source["spec"]
    main = spec["containers"][0]
    del main["resources"]["requests"]["cpu"]
    with pytest.raises(ValueError, match="requests.cpu"):
        validate_pod(source, settings)
    main["resources"]["requests"]["cpu"] = "500m"
    spec["initContainers"] = [
        {"name": "native-sidecar", "restartPolicy": "Always", "resources": {"limits": {"cpu": "800m"}}},
        {"name": "init", "resources": {"limits": {"cpu": "1500m"}}},
    ]
    with pytest.raises(ValueError, match="limits.cpu exceeds"):
        validate_pod(source, settings)
    spec["initContainers"][1]["resources"]["limits"]["cpu"] = "1"
    validate_pod(source, settings)


@pytest.mark.parametrize("toleration", [
    {"operator": "Exists"},
    {"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"},
    {"key": "dedicated", "value": "management"},
])
def test_general_rejects_matching_dedicated_taints(settings, toleration):
    source = prepared(settings)
    source["spec"]["tolerations"] = [toleration]
    with pytest.raises(ValueError, match="must not tolerate"):
        validate_pod(source, settings)


def test_storage_requires_toleration_and_all_affinity_branches(settings):
    source = prepared(settings, "redis", "storage")
    spec = source["spec"]
    tolerations = spec.pop("tolerations")
    with pytest.raises(ValueError, match="must tolerate"):
        validate_pod(source, settings)
    spec["tolerations"] = tolerations
    terms(spec).append({"matchExpressions": [{"key": "zone", "operator": "Exists"}]})
    with pytest.raises(ValueError, match="every required"):
        validate_pod(source, settings)
    terms(spec).pop()
    spec["nodeSelector"] = {"node-pool": "gpu"}
    with pytest.raises(ValueError, match="nodeSelector conflicts"):
        validate_pod(source, settings)


def test_scheduler_node_name_and_gpu_classification(settings):
    source = prepared(settings, "embedding", "gpu")
    spec = source["spec"]
    spec["schedulerName"] = "default-scheduler"
    with pytest.raises(ValueError, match="schedulerName"):
        validate_pod(source, settings)
    spec["schedulerName"] = "hami-scheduler"
    spec["nodeName"] = "worker-1"
    with pytest.raises(ValueError, match="nodeName"):
        validate_pod(source, settings)
    del spec["nodeName"]
    spec["containers"][0]["resources"]["limits"] = {"cpu": "4", "memory": "16Gi"}
    with pytest.raises(ValueError, match="must declare"):
        validate_pod(source, settings)
    source["metadata"]["labels"]["workload-type"] = "general"
    with pytest.raises(ValueError, match="workload-type"):
        validate_pod(source, settings)


@pytest.mark.parametrize(("field", "item", "message"), [
    ("securityContext", {"privileged": True}, "privileged"),
    ("env", [{"name": "CUDA_DISABLE_CONTROL", "value": "true"}], "CUDA_DISABLE_CONTROL"),
    ("env", [{"name": "CUDA_DISABLE_CONTROL", "valueFrom": {"secretKeyRef": {}}}], "CUDA_DISABLE_CONTROL"),
])
def test_container_security(settings, field, item, message):
    source = prepared(settings)
    source["spec"]["initContainers"] = [{"name": "init", field: item}]
    with pytest.raises(ValueError, match=message):
        validate_pod(source, settings)


def test_hami_skip_and_host_path(settings):
    source = prepared(settings)
    source["metadata"]["labels"]["hami.io/webhook"] = "ignore"
    with pytest.raises(ValueError, match="skipping"):
        validate_pod(source, settings)
    del source["metadata"]["labels"]["hami.io/webhook"]
    source["spec"]["volumes"] = [{"name": "host", "hostPath": {"path": "/dev"}}]
    with pytest.raises(ValueError, match="hostPath"):
        validate_pod(source, settings)


def test_explicit_security_configuration(settings):
    source = prepared(settings)
    source["spec"]["volumes"] = [{"name": "logs", "hostPath": {"path": "/opt/application-logs"}}]
    settings.security.allowed_host_paths = ["/opt/application-logs"]
    settings.security.blocked_env_names = ["LAB_INTERNAL_CONTROL"]
    validate_pod(source, settings)
    source["spec"]["containers"][0]["env"] = [{"name": "LAB_INTERNAL_CONTROL", "value": "1"}]
    with pytest.raises(ValueError, match="LAB_INTERNAL_CONTROL"):
        validate_pod(source, settings)
