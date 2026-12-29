"""The ``models:`` block accepts every model alias at each of its three levels."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml

SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "src" / "otaman_core" / "schemas" / "platform-schema.yaml"
)
MODELS_SCHEMA = yaml.safe_load(SCHEMA_PATH.read_text(encoding="utf-8"))["properties"]["models"]


def _blocks(model: str) -> list[dict]:
    return [
        {"default": model},
        {"by_repo": {"app": {"model": model}}},
        {"by_agent": {"app-agent": {"model": model}}},
    ]


@pytest.mark.parametrize("model", ["fable", "opus", "sonnet", "haiku", "inherit"])
def test_model_alias_accepted_at_every_level(model):
    for block in _blocks(model):
        jsonschema.validate(block, MODELS_SCHEMA)


def test_unknown_model_rejected_at_every_level():
    for block in _blocks("sooopus"):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(block, MODELS_SCHEMA)
