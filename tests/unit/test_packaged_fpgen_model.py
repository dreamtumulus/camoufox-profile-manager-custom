"""Read-only packaged BrowserForge datasets must load cleanly without runtime writes."""

import ast
import shutil
import tarfile
import zipfile
from pathlib import Path
from unittest.mock import patch

import browserforge
import pytest
from browserforge import Dataset
from camoucore.browserforge_model import Generator

SPEC = Path(__file__).resolve().parents[2] / "packaging" / "camoufox-pm.spec"
DATA_FILES = (
    "fingerprint.json.gz",
    "headers.json.gz",
    "headers-order.json",
    "manifest.json",
)


@pytest.fixture
def collected_model(tmp_path):
    source = Path(browserforge.__file__).resolve().parent / "data"
    directory = tmp_path / "browserforge" / "data"
    shutil.copytree(source, directory)
    return directory


def verify_packaged(directory):
    function = next(
        node
        for node in ast.parse(SPEC.read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "verify_packaged_browserforge_model"
    )
    namespace = {
        "Path": Path,
        "BROWSERFORGE_DATA_FILES": DATA_FILES,
        "Dataset": Dataset,
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(SPEC), "exec"), namespace)
    namespace["verify_packaged_browserforge_model"](directory)


def test_packaged_dataset_loads_and_generates_without_runtime_writes(collected_model, monkeypatch):
    verify_packaged(collected_model)
    monkeypatch.setenv("BROWSERFORGE_DATA", str(collected_model))
    with patch("os.utime", side_effect=AssertionError("Unexpected runtime write")):
        sample = Generator(seed=42).generate(browser="firefox", os="windows")
    assert sample["navigator"]["platform"] == "Win32"


@pytest.mark.parametrize("broken", ["missing-file", "empty-file", "corrupt-file"])
def test_packaging_refuses_incomplete_or_corrupt_dataset(collected_model, broken):
    target = collected_model / "fingerprint.json.gz"
    if broken == "missing-file":
        target.unlink()
    elif broken == "empty-file":
        target.write_bytes(b"")
    else:
        target.write_bytes(b"not-gzip-json")
    with pytest.raises(Exception):  # noqa: B017
        verify_packaged(collected_model)


@pytest.mark.parametrize("transport", ["installer-copytree", "tar-distribution", "artifact-zip"])
def test_packaging_transports_preserve_packaged_dataset(collected_model, tmp_path, transport):
    verify_packaged(collected_model)
    installed = tmp_path / "installed"
    if transport == "installer-copytree":
        shutil.copytree(collected_model, installed)
    else:
        archive_path = tmp_path / "bundle.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            archive.add(collected_model, arcname="installed")
        if transport == "artifact-zip":
            artifact = tmp_path / "artifact.zip"
            with zipfile.ZipFile(artifact, "w") as outer:
                outer.write(archive_path, arcname=archive_path.name)
            with zipfile.ZipFile(artifact) as outer:
                extracted = Path(outer.extract(archive_path.name, tmp_path / "downloaded"))
            assert extracted.read_bytes() == archive_path.read_bytes()
            archive_path = extracted
        with tarfile.open(archive_path) as archive:
            options = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            archive.extractall(tmp_path / "extracted", **options)
        installed = tmp_path / "extracted" / "installed"
    verify_packaged(installed)
