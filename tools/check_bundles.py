"""Verify the third-party files that ship inside this folder.

micchain carries its plugins (plugins/ + downloads/), the VB-Cable installer
(cable/) and the offline pip wheels (wheels/) so a copy runs without a network
connection. That only works while those files are the exact ones the app
expects, so this script re-checks the checksums and reports what is missing.

    .venv\\Scripts\\python.exe tools\\check_bundles.py

Exit code 0 = everything matches, 1 = something is missing or modified.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import main as core
except ModuleNotFoundError as exc:  # minihost lives in .venv, not in system Python
    raise SystemExit(
        f"{exc.name} is not installed in this interpreter - run the check with\n"
        r"    .venv\Scripts\python.exe tools\check_bundles.py"
    ) from exc

# SHA256 of the official, unmodified VB-Cable driver pack shipped in cable/.
CABLE_ARCHIVE = ROOT / "cable" / "VBCABLE_Driver_Pack43.zip"
CABLE_SHA256 = "66fd0a4d9f4896ff41632b7e3d53892c085c4561f53e8ae8d0f0bc10eedd1cdd"

problems: list[str] = []


def check_archive(label: str, path: Path, expected: str) -> None:
    if not path.exists():
        problems.append(f"{label}: {path.relative_to(ROOT)} is missing")
        print(f"  {label:<8} MISSING  {path.relative_to(ROOT)}")
        return
    if not expected:
        print(f"  {label:<8} ok       {path.name} (no checksum pinned)")
        return
    actual = core.file_sha256(path)
    if actual.casefold() != expected.casefold():
        problems.append(f"{label}: {path.name} has the wrong SHA256")
        print(f"  {label:<8} MODIFIED {path.name}")
        print(f"           expected {expected}")
        print(f"           got      {actual}")
        return
    print(f"  {label:<8} ok       {path.name}")


print("Plugins")
for source in core.PLUGIN_SOURCES:
    archive = ROOT / "downloads" / source["archive"]
    check_archive(source["name"], archive, source.get("sha256", ""))
    bundle = ROOT / "plugins" / source["bundle"]
    if bundle.exists():
        print(f"  {source['name']:<8} installed {Path('plugins') / source['bundle']}")
    else:
        problems.append(f"{source['name']}: plugins/{source['bundle']} is missing")
        print(f"  {source['name']:<8} MISSING  plugins/{source['bundle']}")

print("Virtual cable")
check_archive("VB-Cable", CABLE_ARCHIVE, CABLE_SHA256)
setup = core.cable_installer()
if setup is None:
    problems.append("VB-Cable: cable/VB-Cable/ has no setup program")
    print("  setup    MISSING  cable/VB-Cable/VBCABLE_Setup_x64.exe")
else:
    print(f"  setup    ok       {setup.relative_to(ROOT)}")

print("Offline wheels")
wheels = sorted((ROOT / "wheels").glob("*.whl")) if (ROOT / "wheels").is_dir() else []
if not wheels:
    problems.append("wheels/: no .whl files - setup.bat would need the network")
    print("  wheels   MISSING  (setup.bat would need the network)")
else:
    total = sum(wheel.stat().st_size for wheel in wheels) / 1048576
    versions = sorted({w.name.split("-")[0] for w in wheels})
    print(f"  wheels   ok       {len(wheels)} files, {total:.0f} MB ({', '.join(versions)})")

print()
if problems:
    print(f"{len(problems)} problem(s):")
    for problem in problems:
        print(f"  - {problem}")
    raise SystemExit(1)
print("All bundled files match.")
raise SystemExit(0)
