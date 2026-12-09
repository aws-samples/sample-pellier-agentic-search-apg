"""Requests to Claude Opus 5.5 and Sonnet 5.5 never ask to disable thinking.

Both models return a 400 for ``thinking: {"type": "disabled"}``. Sonnet 5.5
turns thinking off with ``{"type": "between_tools"}``; Opus 5.5 cannot turn it
off at all, so an Opus request leaves ``thinking`` out.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

from config import settings
from services.structured_extract import StructuredExtractor
from skills.registry import SkillRegistry
from skills.router import SkillRouter

REPO = Path(__file__).resolve().parents[3]
MODEL_CHECK = REPO / "scripts" / "check_model_access.py"
SONNET_THINKING_OFF = {"type": "between_tools"}


class _RecordingBedrock:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def invoke_model(self, **kwargs: Any) -> dict[str, Any]:
        self.requests.append(kwargs)
        raise RuntimeError("stub Bedrock: request recorded")


def test_structured_extraction_turns_sonnet_thinking_off_the_accepted_way() -> None:
    extractor = StructuredExtractor(region="us-east-1")
    bedrock = _RecordingBedrock()
    extractor.client = bedrock

    extractor.extract("linen shirt under $80")

    assert len(bedrock.requests) == 1
    sent = bedrock.requests[0]
    assert sent["modelId"] == settings.BEDROCK_REPORTING_MODEL
    assert json.loads(sent["body"])["thinking"] == SONNET_THINKING_OFF


def test_skill_router_turns_sonnet_thinking_off_the_accepted_way(tmp_path: Path) -> None:
    router = SkillRouter(SkillRegistry(tmp_path), model_id=settings.BEDROCK_SONNET_MODEL)

    model_config = router._get_agent().model.get_config()

    assert model_config["additional_request_fields"] == {"thinking": SONNET_THINKING_OFF}


def test_model_access_probes_send_no_thinking_setting_the_models_reject() -> None:
    spec = importlib.util.spec_from_file_location("pellier_model_check_thinking", MODEL_CHECK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    claude_probes = [
        model
        for model in module.MODELS
        if any(
            "anthropic.claude" in model_id
            for model_id in model.get("model_id_variants") or [model.get("model_id", "")]
        )
    ]

    assert {probe["model_id_variants"][0] for probe in claude_probes} == {
        settings.BEDROCK_OPUS_MODEL,
        settings.BEDROCK_SONNET_MODEL,
        "global.anthropic.claude-haiku-5-5",
    }
    for probe in claude_probes:
        assert probe["body"].get("thinking", {}).get("type") != "disabled", probe["name"]
