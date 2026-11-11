"""Behaviour tests for the config loader (validation rules, not the chosen values)."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mgtg.config import MUTMUT_STATUSES, is_tbd, load_config

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"


def _write(tmp_path: Path, data: dict) -> Path:
    p = tmp_path / "config.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


@pytest.fixture
def raw() -> dict:
    return yaml.safe_load(REPO_CONFIG.read_text(encoding="utf-8"))


def test_repo_config_is_valid():
    cfg = load_config(REPO_CONFIG)
    assert set(cfg.mutation.status_mapping) == set(MUTMUT_STATUSES)


def test_unknown_key_is_rejected(tmp_path, raw):
    raw["budget"]["typo"] = 1
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, raw))


def test_non_positive_budget_is_rejected(tmp_path, raw):
    raw["budget"]["B"] = 0
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, raw))


def test_status_mapping_must_cover_every_mutmut_status(tmp_path, raw):
    del raw["mutation"]["status_mapping"]["no_tests"]
    with pytest.raises(ValidationError, match="missing"):
        load_config(_write(tmp_path, raw))


def test_status_mapping_rejects_unknown_status(tmp_path, raw):
    raw["mutation"]["status_mapping"]["exploded"] = "killed"
    with pytest.raises(ValidationError, match="unknown"):
        load_config(_write(tmp_path, raw))


def test_status_mapping_only_allows_killed_or_survived(tmp_path, raw):
    raw["mutation"]["status_mapping"]["timeout"] = "maybe"
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, raw))


def test_tbd_price_is_accepted_and_detectable(tmp_path, raw):
    raw["prices_usd_per_mtok"]["closed"]["input"] = "TBD"
    cfg = load_config(_write(tmp_path, raw))
    assert is_tbd(cfg.prices_usd_per_mtok.closed.input)


def test_numeric_price_is_not_tbd(tmp_path, raw):
    raw["prices_usd_per_mtok"]["closed"]["input"] = 1.5
    cfg = load_config(_write(tmp_path, raw))
    assert not is_tbd(cfg.prices_usd_per_mtok.closed.input)


def test_config_is_immutable():
    cfg = load_config(REPO_CONFIG)
    with pytest.raises(ValidationError):
        cfg.budget.B = 99


def test_partial_long_context_pricing_is_rejected(tmp_path, raw):
    price = raw["prices_usd_per_mtok"]["closed"]
    price.pop("output_long_context", None)
    price["long_context_threshold_tokens"] = 1000
    price["input_long_context"] = 1.0
    with pytest.raises(ValidationError, match="long-context"):
        load_config(_write(tmp_path, raw))


def test_bad_dataset_checksum_format_is_rejected(tmp_path, raw):
    raw["subjects"]["humaneval"]["sha256"] = "not-a-hash"
    with pytest.raises(ValidationError):
        load_config(_write(tmp_path, raw))
