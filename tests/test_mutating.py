from copy import deepcopy

import jsonpatch
import pytest

from app.config import load_settings
from app.main import DEFAULT_CONFIG
from app.mutating import GPU, GPU_CORES, GPU_MEMORY, build_patch


@pytest.fixture
def settings():
    return load_settings(DEFAULT_CONFIG)


def pod(app="frontend", workload="general", containers=None, **spec):
    return {
        "kind": "Pod",
        "metadata": {"labels": {"app": app, "workload-type": workload}},
        "spec": {"containers": [{"name": app}] if containers is None else containers, **spec},
    }


def patched(original, settings):
    before = deepcopy(original)
    patch = build_patch(original, settings)
    assert original == before
    updated = jsonpatch.apply_patch(original, patch)
    assert build_patch(updated, settings) == []
    return updated["spec"]


def terms(spec):
    return spec["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]["nodeSelectorTerms"]


def test_general_cpu_and_memory(settings):
    result = patched(pod(), settings)
    assert result["containers"][0]["resources"] == {
        "requests": {"cpu": "500m", "memory": "512Mi"},
        "limits": {"cpu": "1", "memory": "1Gi"},
    }
    assert "affinity" not in result
    assert "tolerations" not in result


def test_partial_bounds_and_auxiliary_containers(settings):
    source = pod(containers=[
        {"name": "proxy", "resources": {"requests": {"cpu": "20m"}}},
        {"name": "frontend", "resources": {"requests": {"memory": "2Gi"}, "limits": {"cpu": "200m"}}},
    ], initContainers=[
        {"name": "bootstrap"},
        {"name": "native-sidecar", "restartPolicy": "Always"},
    ])
    result = patched(source, settings)
    assert result["containers"][0] == source["spec"]["containers"][0]
    assert result["initContainers"] == source["spec"]["initContainers"]
    assert result["containers"][1]["resources"] == {
        "requests": {"cpu": "200m", "memory": "2Gi"},
        "limits": {"cpu": "200m", "memory": "2Gi"},
    }


def test_ambiguous_business_container_is_rejected(settings):
    source = pod(containers=[{"name": "proxy"}, {"name": "server"}])
    with pytest.raises(ValueError, match="business container"):
        build_patch(source, settings)


@pytest.mark.parametrize(("app", "workload"), [("milvus", "storage"), ("embedding", "gpu")])
def test_affinity_constrains_every_effective_or_branch(settings, app, workload):
    zone = {"key": "zone", "operator": "In", "values": ["east"]}
    field = {"key": "metadata.name", "operator": "In", "values": ["node-a"]}
    node_affinity = {
        "requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [zone]}, {"matchFields": [field]}, {}],
        },
        "preferredDuringSchedulingIgnoredDuringExecution": [{"weight": 5, "preference": {"matchExpressions": [zone]}}],
    }
    source = pod(app, workload, affinity={"nodeAffinity": node_affinity, "podAffinity": {"custom": []}})
    result = patched(source, settings)
    restriction = {"key": "node-pool", "operator": "In", "values": [workload]}
    assert terms(result) == [
        {"matchExpressions": [zone, restriction]},
        {"matchFields": [field], "matchExpressions": [restriction]},
        {},
    ]
    assert result["affinity"]["podAffinity"] == {"custom": []}
    assert result["affinity"]["nodeAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"] == (
        node_affinity["preferredDuringSchedulingIgnoredDuringExecution"]
    )
    assert result["tolerations"] == [
        {"key": "dedicated", "operator": "Equal", "value": workload, "effect": "NoSchedule"},
    ]


def test_correct_affinity_and_existing_tolerations_are_preserved(settings):
    source = pod("redis", "storage", tolerations=[
        {"key": "dedicated", "value": "storage", "effect": "NoSchedule"},
        {"key": "maintenance", "operator": "Exists", "effect": "NoExecute", "tolerationSeconds": 120},
    ])
    result = patched(source, settings)
    assert result["tolerations"] == source["spec"]["tolerations"]
    updated = {"kind": "Pod", "metadata": source["metadata"], "spec": result}
    assert build_patch(updated, settings) == []


@pytest.mark.parametrize("expression", [
    {"key": "node-pool", "operator": "In", "values": ["general"]},
    {"key": "node-pool", "operator": "NotIn", "values": ["storage"]},
    {"key": "node-pool", "operator": "DoesNotExist"},
])
def test_affinity_conflicts_are_rejected(settings, expression):
    source = pod("redis", "storage", affinity={"nodeAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": {
            "nodeSelectorTerms": [{"matchExpressions": [expression]}],
        },
    }})
    with pytest.raises(ValueError, match="node affinity conflicts"):
        build_patch(source, settings)


def test_conflicting_node_selector_is_rejected(settings):
    with pytest.raises(ValueError, match="nodeSelector conflicts"):
        build_patch(pod("redis", "storage", nodeSelector={"node-pool": "general"}), settings)


@pytest.mark.parametrize("empty", [[], [{}], [{"matchExpressions": [], "matchFields": []}]])
def test_empty_required_affinity_is_not_widened(settings, empty):
    source = pod("redis", "storage", affinity={"nodeAffinity": {
        "requiredDuringSchedulingIgnoredDuringExecution": {"nodeSelectorTerms": empty},
    }})
    with pytest.raises(ValueError, match="nonempty selector term"):
        build_patch(source, settings)


def test_gpu_defaults_only_touch_containers_with_gpu(settings):
    source = pod("embedding", "gpu", containers=[
        {"name": "embedding", "resources": {"limits": {GPU: "1", GPU_MEMORY: "6000"}}},
        {"name": "proxy"},
    ], initContainers=[
        {"name": "gpu-bootstrap", "resources": {"limits": {GPU: 1}}},
        {"name": "bootstrap"},
    ], schedulerName="hami-scheduler")
    result = patched(source, settings)
    assert result["containers"][0]["resources"]["limits"] == {
        "cpu": "4", "memory": "16Gi", GPU: "1", GPU_MEMORY: "6000", GPU_CORES: 40,
    }
    assert result["initContainers"][0]["resources"] == {
        "limits": {GPU: 1, GPU_MEMORY: 8192, GPU_CORES: 40},
    }
    assert result["containers"][1] == {"name": "proxy"}
    assert result["initContainers"][1] == {"name": "bootstrap"}
    assert result["schedulerName"] == "hami-scheduler"


def test_gpu_values_present_in_requests_are_used_for_missing_limits(settings):
    source = pod("embedding", "gpu", containers=[{
        "name": "embedding",
        "resources": {"requests": {GPU_MEMORY: "9000"}, "limits": {GPU: "1"}},
    }])
    result = patched(source, settings)
    resources = result["containers"][0]["resources"]
    assert resources["requests"][GPU_MEMORY] == "9000"
    assert resources["limits"][GPU_MEMORY] == "9000"


def test_gpu_defaults_can_be_delegated(settings):
    settings = settings.model_copy(update={"inject_gpu_defaults": False})
    source = pod("qwen", "gpu", containers=[{"name": "qwen", "resources": {"limits": {GPU: 1}}}])
    result = patched(source, settings)
    assert result["containers"][0]["resources"]["limits"] == {"cpu": "8", "memory": "32Gi", GPU: 1}


@pytest.mark.parametrize("limits", [{GPU: 1, "nvidia.com/mig-1g.5gb": 1}, {GPU_MEMORY: 8192}])
def test_unsupported_gpu_declarations_are_rejected(settings, limits):
    source = pod("embedding", "gpu", containers=[{"name": "embedding", "resources": {"limits": limits}}])
    with pytest.raises(ValueError, match="GPU"):
        build_patch(source, settings)


def test_general_workload_cannot_request_gpu(settings):
    source = pod(containers=[{"name": "frontend", "resources": {"limits": {GPU: 1}}}])
    with pytest.raises(ValueError, match="only GPU workloads"):
        build_patch(source, settings)
