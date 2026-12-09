from pathlib import Path, PurePosixPath
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .quantity import quantity

Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$", max_length=63)]
Workload = Literal["general", "storage", "gpu"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ResourcePair(StrictModel):
    cpu: str
    memory: str


class Profile(StrictModel):
    workload_type: Workload
    requests: ResourcePair
    limits: ResourcePair
    maximum: ResourcePair
    gpu_memory_default: int | None = Field(default=None, gt=0)
    gpu_cores_default: int | None = Field(default=None, ge=1, le=100)
    gpu_memory_max: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check_values(self):
        for resource in ("cpu", "memory"):
            requested, limit, maximum = (
                quantity(getattr(bounds, resource))
                for bounds in (self.requests, self.limits, self.maximum)
            )
            if not 0 < requested <= limit <= maximum:
                raise ValueError(f"{resource} must satisfy 0 < request <= limit <= maximum")
        values = (self.gpu_memory_default, self.gpu_cores_default, self.gpu_memory_max)
        if self.workload_type == "gpu":
            if any(value is None for value in values):
                raise ValueError("GPU profiles require GPU defaults and a memory ceiling")
            if self.gpu_memory_default > self.gpu_memory_max:
                raise ValueError("GPU default memory exceeds its ceiling")
        elif any(value is not None for value in values):
            raise ValueError("GPU settings are only allowed in GPU profiles")
        return self


class DedicatedPool(StrictModel):
    label_key: Annotated[str, StringConstraints(min_length=1)]
    label_value: Name
    taint_key: Annotated[str, StringConstraints(min_length=1)]
    taint_value: Name
    taint_effect: Literal["NoSchedule"]


class NodePools(StrictModel):
    management: DedicatedPool
    storage: DedicatedPool
    gpu: DedicatedPool


class Schedulers(StrictModel):
    default: Name
    gpu: Name


class Security(StrictModel):
    allowed_host_paths: list[str] = Field(default_factory=list)
    blocked_env_names: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_host_paths(self):
        for path in self.allowed_host_paths:
            normalized = PurePosixPath(path)
            if not normalized.is_absolute() or ".." in normalized.parts or str(normalized) != path or path == "/":
                raise ValueError("allowed_host_paths must contain canonical absolute paths below /")
        return self


class Settings(StrictModel):
    security: Security = Field(default_factory=Security)
    inject_gpu_defaults: bool = True
    namespace: Name
    scheduler: Schedulers
    node_pools: NodePools
    profiles: dict[Name, Profile] = Field(min_length=1)

    @model_validator(mode="after")
    def check_distinct_pools(self):
        pools = (self.node_pools.management, self.node_pools.storage, self.node_pools.gpu)
        if len({(pool.label_key, pool.label_value) for pool in pools}) != len(pools):
            raise ValueError("dedicated pools must have distinct node labels")
        if len({(pool.taint_key, pool.taint_value, pool.taint_effect) for pool in pools}) != len(pools):
            raise ValueError("dedicated pools must have distinct taints")
        if self.scheduler.default == self.scheduler.gpu:
            raise ValueError("default and GPU schedulers must be distinct")
        return self


def load_settings(path: Path) -> Settings:
    # 启动时验证完整配置，出错时让进程启动失败。
    return Settings.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
