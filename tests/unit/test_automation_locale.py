"""Automation identities keep their regional locale and a base-language fallback."""

import importlib.util
from pathlib import Path

import pytest
from camoucore.locales import handle_locales


@pytest.fixture(scope="module")
def automation_network():
    path = Path(__file__).resolve().parents[2] / "automation" / "engine" / "network.py"
    spec = importlib.util.spec_from_file_location("cpm_automation_network", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "locale,expected",
    [
        ("en-US", ["en-US", "en"]),
        ("de-DE", ["de-DE", "de"]),
        ("zh-CN", ["zh-CN", "zh"]),
        ("en", ["en"]),
    ],
)
def test_locale_preferences_include_the_base_language(automation_network, locale, expected):
    assert automation_network.locale_preferences(locale) == expected


def test_camoufox_receives_the_full_language_chain(automation_network):
    config = {}
    handle_locales(automation_network.locale_preferences("en-US"), config)

    assert config["locale:language"] == "en"
    assert config["locale:region"] == "US"
    assert config["locale:all"] == "en-US, en"
