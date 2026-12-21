#!/usr/bin/env python3
"""Build the modern Windows device pool from curated real-machine captures."""

import copy
import json
import re
from pathlib import Path

from camoufox.webgl import _pin, _trace, to_config

ROOT = Path(__file__).resolve().parent.parent
SOURCE = Path.home() / ".cache" / "cpm-research" / "clearcote-profiles" / "profiles"
OUTPUT = ROOT / "src" / "camoufox_pm" / "modern_fingerprints.json"
MODERN_MODEL = re.compile(r"RTX\s*(?:40|50)", re.IGNORECASE)
PCI_ID = re.compile(r"\s*\(0x[0-9a-fA-F]{8}\)\s*")


def firefox_renderer(renderer: str) -> str:
    renderer = renderer.replace(", Vulkan)", " Direct3D11 vs_5_0 ps_5_0), or similar")
    return PCI_ID.sub(" ", renderer).replace(", D3D11)", "), or similar")


def source_webgl(profile: dict, base: dict, version: str) -> dict:
    result = copy.deepcopy(base)
    source = profile["webgl"][version]
    debug = source["debug"]
    parameters = dict(source["parameters"])
    result["supportedExtensions"] = source["extensions"]
    result["contextAttributes"] = parameters.pop("WEBGL_CONTEXT_ATTRIBUTES_DEFAULTS")
    result["shaderPrecisionFormats"] = source.get("precision", result["shaderPrecisionFormats"])
    result["vendor"] = debug["UNMASKED_VENDOR_WEBGL"]
    result["renderer"] = firefox_renderer(debug["UNMASKED_RENDERER_WEBGL"])
    for parameter in result["params"].values():
        if parameter["name"] in parameters:
            parameter["value"] = parameters[parameter["name"]]
    result["params"]["7936"]["value"] = "Mozilla"
    result["params"]["7937"]["value"] = result["renderer"]
    result["params"]["7938"]["value"] = f"WebGL {version[-1]}.0"
    result["maxDrawBuffersWebgl"] = parameters.get("MAX_DRAW_BUFFERS", 8)
    return result


def convert(profile: dict, bases: tuple[dict, dict]) -> dict:
    meta = profile["meta"]
    debug = profile["webgl"]["webgl1"]["debug"]
    screen = profile["screen"]
    webgl = source_webgl(profile, bases[0], "webgl1")
    webgl2 = source_webgl(profile, bases[1], "webgl2")
    return {
        "source": meta["source"],
        "source_id": meta["id"],
        "navigator": {
            "hardwareConcurrency": profile["hardware_concurrency"],
            "deviceMemory": profile["device_memory"],
            "maxTouchPoints": 0,
        },
        "screen": {
            "availLeft": screen.get("avail_left", 0),
            "availTop": screen.get("avail_top", 0),
            "availWidth": screen["avail_width"],
            "availHeight": screen["avail_height"],
            "width": screen["width"],
            "height": screen["height"],
            "colorDepth": screen["color_depth"],
            "pixelDepth": screen["pixel_depth"],
        },
        "window": {
            "outerWidth": screen.get("outer_width") or screen["width"],
            "outerHeight": screen.get("outer_height") or screen["avail_height"],
            "screenX": 0,
            "screenY": 0,
        },
        "gpu": {
            "vendor": debug["UNMASKED_VENDOR_WEBGL"],
            "renderer": firefox_renderer(debug["UNMASKED_RENDERER_WEBGL"]),
        },
        "fonts": profile["fonts"]["detected"],
        "config": to_config(webgl, webgl2, "win"),
    }


def ysbrowser_5080() -> dict:
    webgl = json.loads(
        (Path.home() / ".cache" / "cpm-research" / "ys5080-webgl-full.json").read_text()
    )
    fonts = json.loads((SOURCE / "vinyzu-09951.json").read_text(encoding="utf-8"))["fonts"]
    return {
        "meta": {
            "id": "ysbrowser-rtx5080",
            "source": "YSbrowser 6.16 (PolyForm Noncommercial 1.0.0)",
        },
        "hardware_concurrency": 16,
        "device_memory": 8,
        "screen": {
            "avail_left": 0,
            "avail_top": 0,
            "avail_width": 2560,
            "avail_height": 1392,
            "width": 2560,
            "height": 1440,
            "outer_width": 2560,
            "outer_height": 1392,
            "color_depth": 24,
            "pixel_depth": 24,
        },
        "webgl": webgl,
        "fonts": fonts,
    }


def main() -> None:
    gpu = {
        "vendor": "Google Inc. (NVIDIA)",
        "renderer": "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or similar",
    }
    pin = _pin("gpu", gpu)
    base = _trace("webgl", "win", (pin,))[0].value
    base2 = _trace("webgl2", "win", (pin, _pin("webgl", base)))[0].value
    profiles = []
    for path in sorted(SOURCE.glob("vinyzu-*.json")):
        profile = json.loads(path.read_text(encoding="utf-8"))
        renderer = profile["webgl"]["webgl1"]["debug"]["UNMASKED_RENDERER_WEBGL"]
        if MODERN_MODEL.search(renderer) and "Direct3D11" in renderer:
            profiles.append(convert(profile, (base, base2)))
    profiles.append(convert(ysbrowser_5080(), (base, base2)))
    OUTPUT.write_text(json.dumps(profiles, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"Wrote {len(profiles)} modern device profiles to {OUTPUT}")


if __name__ == "__main__":
    main()
