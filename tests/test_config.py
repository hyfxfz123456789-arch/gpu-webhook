import asyncio
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.config import Settings, load_settings
from app.main import DEFAULT_CONFIG, app
from app.quantity import quantity


def test_default_profile_config():
    settings = load_settings(DEFAULT_CONFIG)
    assert len(settings.profiles) == 14
    assert settings.profiles["embedding"].gpu_memory_default == 8192
    assert settings.profiles["milvus"].workload_type == "storage"


@pytest.mark.parametrize("invalid", [
    {"requests": {"cpu": "9", "memory": "512Mi"}},
    {"limits": {"cpu": "abc", "memory": "512Mi"}},
    {"gpu_memory_default": 8192},
])
def test_invalid_resources_fail_config_validation(invalid):
    settings = load_settings(DEFAULT_CONFIG).model_dump()
    settings["profiles"]["frontend"].update(invalid)
    with pytest.raises(ValidationError):
        Settings.model_validate(settings)


def test_startup_fails_with_invalid_config(monkeypatch, tmp_path):
    config = tmp_path / "invalid.yaml"
    config.write_text("namespace: digital-employee\n")
    monkeypatch.setenv("ADMISSION_CONFIG", str(config))
    async def start():
        async with app.router.lifespan_context(app):
            pytest.fail("the server accepted invalid configuration")

    with pytest.raises(ValidationError):
        asyncio.run(start())


@pytest.mark.parametrize(("value", "exact"), [
    ("500m", "0.5"),
    ("512Mi", "536870912"),
    ("1.5Gi", "1610612736"),
    ("2e3", "2000"),
])
def test_parse_profile_quantities(value, exact):
    assert quantity(value) == Decimal(exact)
