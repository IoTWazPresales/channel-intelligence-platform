"""Comparability validation and class ids. No database and no seeded weights."""

from __future__ import annotations

import json

import pytest

from app.services import tenant_settings as settings
from app.services.competition.comparability import normalise_class, parse_quantity


class RecordingSession:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def execute(self, _statement, params):
        self.calls.append(params)
        return self

    def first(self):
        return None


def _config() -> dict:
    # A complete object for the validator. These numbers are the test's, not a product default.
    return {
        "attributes": [
            {"key": "cpu_class", "weight": 0.5, "required": True, "match": "class"},
            {"key": "gpu_class", "weight": 0.1, "required": True, "match": "class"},
            {"key": "ram_gb", "weight": 0.1, "required": False, "match": "number_tolerance", "tolerance": 0},
            {"key": "storage_gb", "weight": 0.1, "required": False, "match": "number_tolerance", "tolerance": 0},
            {"key": "screen_inches", "weight": 0.1, "required": True, "match": "number_tolerance", "tolerance": 0.1},
            {
                "key": "price_band",
                "weight": 0.1,
                "required": True,
                "match": "band",
                "tolerance_pct": 15,
                "currency": "zar",
                "basis": "same_retailer_shelf",
            },
        ],
        "approval": {"auto_min": 0.9, "review_min": 0.7},
        "class_corrections": {"Plain Chip 1": "plain:chip:1"},
        "excluded_brand_names": ["  House  Brand  "],
    }


def test_missing_comparability_is_unset_and_registered():
    session = RecordingSession()
    assert settings.KEY_COMPETITION_COMPARABILITY in settings.SETTING_VALIDATORS
    assert settings.get_setting(session, "tenant-a", settings.KEY_COMPETITION_COMPARABILITY) is None
    assert session.calls == [{"t": "tenant-a", "k": "competition.comparability"}]


def test_comparability_saves_a_complete_object_and_clears():
    session = RecordingSession()
    clean = settings.set_setting(
        session, "tenant-a", settings.KEY_COMPETITION_COMPARABILITY, _config(), actor="steward"
    )
    assert clean["attributes"][0] == {"key": "cpu_class", "weight": 0.5, "required": True, "match": "class"}
    assert clean["attributes"][5]["currency"] == "ZAR"
    assert clean["class_corrections"] == {"plain chip 1": "plain:chip:1"}
    assert clean["excluded_brand_names"] == ["House Brand"]
    assert clean["competitor_brand_names"] == []
    assert clean["sites"] == []
    assert clean["category_labels"] == []
    assert json.loads(session.calls[0]["v"])["approval"] == {"auto_min": 0.9, "review_min": 0.7}
    assert settings.set_setting(session, "tenant-a", settings.KEY_COMPETITION_COMPARABILITY, None, actor=None) is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda cfg: cfg["attributes"][0].__setitem__("weight", 0.6),
        lambda cfg: cfg["attributes"][0].__setitem__("match", "jaccard"),
        lambda cfg: cfg.__setitem__("classes", {"cpu_class": []}),
        lambda cfg: cfg["attributes"][0].__setitem__("tokens", ["i7"]),
        lambda cfg: cfg["attributes"][2].__setitem__("tokens", ["16gb"]),
        lambda cfg: cfg["attributes"][0].__setitem__("weight", float("nan")),
        lambda cfg: cfg["approval"].__setitem__("review_min", 0.95),
        lambda cfg: cfg["attributes"][5].__setitem__("basis", "landed_cost"),
        lambda cfg: cfg.__setitem__("sites", ["https://shop.example.test/p"]),
    ],
)
def test_comparability_rejects_before_sql(mutate):
    session = RecordingSession()
    cfg = _config()
    mutate(cfg)
    with pytest.raises(ValueError):
        settings.set_setting(session, "tenant-a", settings.KEY_COMPETITION_COMPARABILITY, cfg, actor=None)
    assert session.calls == []


def test_class_id_uses_the_model_span_and_a_steward_correction():
    assert normalise_class("Intel Core i7-1355U") == "i7-1355u"
    assert normalise_class("Core i7-1355U") == "i7-1355u"
    assert normalise_class("Intel Core i5 1235U") == "i5-1235u"
    assert normalise_class("Intel Core i5-1235U") == "i5-1235u"
    assert normalise_class("AMD Ryzen 7 7735HS") == "7-7735hs"
    assert normalise_class("NVIDIA GeForce RTX 4060 8GB") == "4060"
    assert normalise_class("RTX 4060") == "4060"
    assert normalise_class("RTX 4060 8GB") == "4060"
    assert normalise_class("RTX 4060 8 GB") == "4060"
    assert normalise_class("8GB RTX 4060") == "4060"
    assert normalise_class("8 GB RTX 4060") == "4060"
    assert normalise_class("NVIDIA GeForce RTX 4060 8 GB") == "4060"
    assert normalise_class("NVIDIA GeForce RTX 4060") == "4060"
    assert normalise_class("8GB NVIDIA GeForce RTX 4060") == "4060"
    assert normalise_class("8 GB NVIDIA GeForce RTX 4060") == "4060"
    assert normalise_class("NVIDIA GeForce RTX 4060 Ti") == "4060-ti"
    assert normalise_class("RTX 4060 Ti") == "4060-ti"
    assert normalise_class("RTX 4060 Ti 8 GB") == "4060-ti"
    assert normalise_class("NVIDIA GeForce RTX 4060 Ti 8 GB") == "4060-ti"
    assert normalise_class("Apple M3 Pro") == "m3-pro"
    assert normalise_class("Apple M3 Pro 18 GB") == "m3-pro"
    assert normalise_class("Apple M3") == "m3"
    assert normalise_class("Core i5") == "i5"
    assert normalise_class("laptop") is None
    assert normalise_class("16 GB") is None
    assert normalise_class("16") is None
    assert normalise_class("RAM 16 GB") is None
    assert normalise_class("Intel Core i7-1355U", {"intel core i7-1355u": "kept:model:1"}) == "kept:model:1"


def test_class_id_leaves_out_spec_noise_without_a_name_list():
    """8G, a memory-type word, a bare amount, and the word "in" do not split the id."""
    assert normalise_class("RTX 4060 8G") == "4060"
    assert normalise_class("RTX 4060 8 G") == "4060"
    assert normalise_class("8G RTX 4060") == "4060"
    assert normalise_class("RTX 4060 GDDR6") == "4060"
    assert normalise_class("RTX 4060 8 GB GDDR6") == "4060"
    assert normalise_class("RTX 4060 8G GDDR6") == "4060"
    assert normalise_class("RTX 4060 Ti GDDR6") == "4060-ti"
    assert normalise_class("NVIDIA GeForce RTX 4060 Ti 8G GDDR6") == "4060-ti"
    assert normalise_class("RTX 4060") != normalise_class("RTX 4060 Ti")
    assert normalise_class("RTX 4060 in 8GB") == "4060"
    assert normalise_class("RTX 4060 in 8 GB") == "4060"
    assert normalise_class("RTX 4060 in") == "4060"
    assert normalise_class("RTX 4060 16") == "4060"
    assert normalise_class("RTX 4060 8") == "4060"
    assert normalise_class("RAM 16") is None
    assert normalise_class("RAM 12") is None
    assert normalise_class("RAM 24") is None
    assert normalise_class("RAM 128") is None
    assert normalise_class("16") is None
    assert normalise_class("16 GB") is None
    assert normalise_class("GDDR6") is None
    assert normalise_class("DDR5") is None
    assert normalise_class("AMD Ryzen 7 7735HS") == "7-7735hs"
    assert normalise_class("AMD Ryzen 7 7735HS LPDDR5X") == "7-7735hs"
    assert normalise_class("AMD Ryzen 5 7640HS") == "5-7640hs"
    assert normalise_class("AMD Ryzen 3 7320U") == "3-7320u"
    assert normalise_class("RTX 4090") == "4090"
    assert normalise_class("RTX 4080") == "4080"
    assert normalise_class("UHD 630") == "630"
    assert parse_quantity("8G") == 8
    assert parse_quantity("8g") == 8


def test_quantity_keeps_gb_and_inches_and_does_not_convert_other_units():
    assert parse_quantity("16 GB") == 16
    assert parse_quantity("15.6\"") == 15.6
    assert parse_quantity("15.6-inch") == 15.6
    assert parse_quantity("1 TB") is None
    assert parse_quantity("15.6 cm") is None
