import base64
import json

import pytest
from httpx import ASGITransport, AsyncClient

from app.admission import REVIEW_VERSION, response
from app.main import app


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as test_client:
            yield test_client


def review(**overrides):
    return {
        "apiVersion": REVIEW_VERSION,
        "kind": "AdmissionReview",
        "request": {
            "uid": "sample-uid",
            "namespace": "digital-employee",
            "resource": {"group": "", "version": "v1", "resource": "pods"},
            "operation": "CREATE",
            "object": {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "sample"}},
            **overrides,
        },
    }


async def test_validate_returns_policy_denial(client):
    result = await client.post("/validate", json=review())
    assert result.status_code == 200
    assert result.json() == response(
        "sample-uid", allowed=False, message="app label must name a configured profile"
    )


@pytest.mark.parametrize("path", ["/mutate", "/validate"])
@pytest.mark.parametrize("override", [
    {"namespace": "digital-system"},
    {"operation": "UPDATE"},
    {"subResource": "binding"},
    {"resource": {"group": "", "version": "v1", "resource": "services"}},
])
async def test_requests_outside_scope_are_passed_through(client, path, override):
    result = await client.post(path, json=review(**override))
    assert result.status_code == 200
    assert result.json() == response("sample-uid")


async def test_missing_pod_is_an_admission_denial(client):
    result = await client.post("/validate", json=review(object=None))
    assert result.status_code == 200
    assert result.json()["response"]["uid"] == "sample-uid"
    assert result.json()["response"]["status"]["code"] == 400


@pytest.mark.parametrize("body", [{}, {"apiVersion": "admission.k8s.io/v1beta1", "kind": "AdmissionReview"}])
async def test_invalid_review_is_rejected(client, body):
    assert (await client.post("/mutate", json=body)).status_code == 422


async def test_health_and_readiness(client):
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).json() == {"status": "ready"}


async def test_json_patch_encoding():
    patch = [{"op": "add", "path": "/metadata/labels", "value": {"app": "sample"}}]
    result = response("sample-uid", patch=patch)["response"]
    assert result["patchType"] == "JSONPatch"
    assert json.loads(base64.b64decode(result["patch"])) == patch
    assert "patch" not in response("sample-uid", patch=[])["response"]


async def test_mutate_returns_applicable_and_idempotent_patch(client):
    import jsonpatch

    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"labels": {"app": "redis", "workload-type": "storage"}},
        "spec": {"containers": [{"name": "redis", "image": "redis"}]},
    }
    first = await client.post("/mutate", json=review(object=pod))
    assert first.status_code == 200
    admission = first.json()["response"]
    assert admission["uid"] == "sample-uid"
    assert admission["allowed"] is True
    assert admission["patchType"] == "JSONPatch"
    updated = jsonpatch.apply_patch(pod, json.loads(base64.b64decode(admission["patch"])))
    assert updated["spec"]["tolerations"][0]["value"] == "storage"
    second = await client.post("/mutate", json=review(object=updated))
    assert second.json() == response("sample-uid")


async def test_mutate_returns_conflict_as_an_admission_denial(client):
    pod = {
        "kind": "Pod",
        "metadata": {"labels": {"app": "embedding", "workload-type": "gpu"}},
        "spec": {"containers": [{"name": "embedding"}], "nodeSelector": {"node-pool": "general"}},
    }
    result = await client.post("/mutate", json=review(object=pod))
    assert result.status_code == 200
    assert result.json() == response(
        "sample-uid", allowed=False, message="nodeSelector conflicts with node-pool=gpu"
    )


async def test_mutate_then_validate_returns_uid_without_patch(client):
    import jsonpatch

    pod = {
        "kind": "Pod",
        "metadata": {"labels": {"app": "embedding", "workload-type": "gpu"}},
        "spec": {"schedulerName": "hami-scheduler", "containers": [
            {"name": "embedding", "resources": {"limits": {"nvidia.com/gpu": "1"}}}
        ]},
    }
    mutated = (await client.post("/mutate", json=review(object=pod))).json()["response"]
    patched = jsonpatch.apply_patch(pod, json.loads(base64.b64decode(mutated["patch"])))
    admitted = await client.post("/validate", json=review(object=patched))
    assert admitted.status_code == 200
    assert admitted.json() == response("sample-uid")
