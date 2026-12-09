import base64
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

REVIEW_VERSION = "admission.k8s.io/v1"


class Resource(BaseModel):
    model_config = ConfigDict(strict=True)
    group: str
    version: str
    resource: str


class AdmissionRequest(BaseModel):
    model_config = ConfigDict(strict=True, populate_by_name=True)
    uid: Annotated[str, StringConstraints(min_length=1)]
    operation: Literal["CREATE", "UPDATE", "DELETE", "CONNECT"]
    resource: Resource
    namespace: str = ""
    subresource: str = Field(default="", alias="subResource")
    object: dict[str, Any] | None = None

    def applies_to(self, namespace: str) -> bool:
        return (
            self.namespace == namespace
            and self.operation == "CREATE"
            and self.resource == Resource(group="", version="v1", resource="pods")
            and not self.subresource
        )


class AdmissionReview(BaseModel):
    apiVersion: Literal["admission.k8s.io/v1"]
    kind: Literal["AdmissionReview"]
    request: AdmissionRequest


def response(uid: str, *, allowed: bool = True, message: str = "",
             code: int = 403, patch: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"uid": uid, "allowed": allowed}
    if not allowed:
        result["status"] = {"code": code, "message": message}
    elif patch:
        result["patchType"] = "JSONPatch"
        result["patch"] = base64.b64encode(json.dumps(patch).encode()).decode("ascii")
    return {"apiVersion": REVIEW_VERSION, "kind": "AdmissionReview", "response": result}
