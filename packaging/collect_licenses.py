# SPDX-License-Identifier: GPL-3.0-only
"""Write THIRD_PARTY_LICENSES.txt: the full licence texts of what the executable bundles.

The bridge's runtime dependencies (``mitcad-axis-bridge[app]``, followed
recursively), PyInstaller's bootloader and Python itself. Licence files are
found in each distribution's metadata (``License-File`` and the usual names,
in ``*.dist-info/licenses/`` too).
"""
from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

ROOT = "mitcad-axis-bridge"
EXTRA = ["pyinstaller"]  # its bootloader runs inside the executable
LICENCE_NAME = re.compile(r"(^|/)(licen[cs]e|copying|notice|authors)[^/]*$", re.IGNORECASE)


def _name(requirement: str) -> str:
    return re.split(r"[\s;<>=!~\[(]", requirement, maxsplit=1)[0].strip()


def bundled() -> list[metadata.Distribution]:
    seen: dict[str, metadata.Distribution] = {}
    pending = [(ROOT, {"app"})] + [(name, set()) for name in EXTRA]
    while pending:
        name, extras = pending.pop()
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        seen[key] = dist
        for requirement in dist.requires or []:
            if _wanted(requirement, extras):
                pending.append((_name(requirement), set()))
    return sorted(seen.values(), key=lambda d: d.metadata["Name"].lower())


def _wanted(requirement: str, extras: set[str]) -> bool:
    """A requirement installed here, with these extras of its distribution."""
    if ";" not in requirement:
        return True
    marker = requirement.split(";", 1)[1]
    try:
        from packaging.markers import Marker
        parsed = Marker(marker)
        return any(parsed.evaluate({"extra": extra}) for extra in (extras or {""}))
    except Exception:
        return "extra" not in marker


def licence_texts(dist: metadata.Distribution) -> list[tuple[str, str]]:
    texts = []
    for file in dist.files or []:
        if LICENCE_NAME.search(file.as_posix()) and "/tests/" not in file.as_posix():
            try:
                texts.append((file.as_posix(), Path(dist.locate_file(file)).read_text("utf-8", "replace")))
            except OSError:
                continue
    return texts


def main(output: str) -> int:
    parts = ["Software bundled in mitcad-axis-bridge.exe, with its licence texts.\n"]
    missing = []
    for dist in bundled():
        name, version = dist.metadata["Name"], dist.version
        licence = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        licence = licence.splitlines()[0] if licence else "see the text below"
        parts.append("=" * 78 + f"\n{name} {version}\nLicence: {licence}\n" + "=" * 78 + "\n")
        texts = licence_texts(dist)
        if not texts:
            missing.append(name)
        for path, text in texts:
            parts.append(f"--- {path} ---\n{text.rstrip()}\n")
    python_licence = Path(sys.base_prefix) / "LICENSE.txt"
    if python_licence.is_file():
        parts.append("=" * 78 + f"\nPython {sys.version.split()[0]}\n" + "=" * 78 + "\n"
                     + python_licence.read_text("utf-8", "replace"))
    else:
        missing.append("Python")
    Path(output).write_text("\n".join(parts), encoding="utf-8")
    if missing:
        print("No licence text found for: " + ", ".join(missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "THIRD_PARTY_LICENSES.txt"))
