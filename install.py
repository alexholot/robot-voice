"""Set up a compatible virtual environment for Robot Voice on Windows."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
SUPPORTED_VERSIONS = {(3, 11), (3, 12), (3, 13)}
PROBE = (
    "import platform, sys; "
    "print(f'{sys.version_info[0]}.{sys.version_info[1]}|{sys.version_info[2]}|"
    "{platform.architecture()[0]}|{platform.machine()}|{sys.executable}')"
)
REQUIRED_IMPORTS = (
    "numpy", "sounddevice", "soundfile", "requests", "gtts",
    "speech_recognition", "vosk", "piper_tts", "onnxruntime", "onnx_asr",
    "faster_whisper", "av",
)
EXIT_NO_PYTHON = 42


class InstallError(Exception):
    pass


def probe(command: list[str]) -> dict | None:
    try:
        result = subprocess.run(
            [*command, "-c", PROBE],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = result.stdout.strip().splitlines()
    if result.returncode != 0 or not lines or lines[-1].count("|") != 4:
        return None
    version, micro, bits, machine, executable = lines[-1].split("|", 4)
    try:
        major, minor = (int(part) for part in version.split("."))
        micro = int(micro)
    except ValueError:
        return None
    return {
        "version": (major, minor, micro),
        "bits": bits,
        "machine": machine,
        "executable": executable,
        "command": command,
    }


def is_supported(info: dict | None) -> bool:
    return bool(
        info
        and info["version"][:2] in SUPPORTED_VERSIONS
        and info["bits"] == "64bit"
        and info["machine"].lower() in ("amd64", "x86_64")
    )


def describe(info: dict) -> str:
    major, minor, micro = info["version"]
    return f"Python {major}.{minor}.{micro} ({info['bits']}, {info['machine']})"


def candidate_commands() -> list[list[str]]:
    candidates: list[list[str]] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append([str(Path(local) / "Programs" / "RobotVoice" / "Python312" / "python.exe")])
    py_launcher = shutil.which("py")
    if py_launcher:
        candidates.extend([
            [py_launcher, "-3.12-64"],
            [py_launcher, "-3.11-64"],
            [py_launcher, "-3.13-64"],
            [py_launcher, "-3-64"],
        ])
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for version in ("312", "311", "313"):
            candidates.append([str(Path(local) / "Programs" / "Python" / f"Python{version}" / "python.exe")])
    for version in ("312", "311", "313"):
        candidates.append([f"C:\\Python{version}\\python.exe"])
    for name in ("python", "python3"):
        path = shutil.which(name)
        if path:
            candidates.append([path])
    candidates.append([sys.executable])
    return candidates


def find_python() -> tuple[dict | None, list[dict]]:
    seen: set[str] = set()
    rejected: list[dict] = []
    for command in candidate_commands():
        if command[0].endswith("python.exe") and not Path(command[0]).exists():
            continue
        info = probe(command)
        if info is None:
            continue
        key = info["executable"].lower()
        if key in seen:
            continue
        seen.add(key)
        if is_supported(info):
            return info, rejected
        rejected.append(info)
    return None, rejected


def run(command: list[str], label: str, *, check: bool = True) -> int:
    print(f"> {label}", flush=True)
    try:
        result = subprocess.run(command, cwd=ROOT)
    except OSError as exc:
        raise InstallError(f"Could not run {label}: {exc}") from exc
    if check and result.returncode != 0:
        raise InstallError(f"Command failed ({result.returncode}): {label}")
    return result.returncode


def remove_venv() -> None:
    if not VENV.exists():
        return
    print("Removing incompatible or incomplete .venv...", flush=True)
    try:
        shutil.rmtree(VENV)
    except OSError as exc:
        raise InstallError(
            "Could not remove the old .venv folder. Close Robot Voice, delete "
            f"the folder '{VENV}', and run install.bat again. ({exc})"
        ) from exc


def main() -> int:
    print("Robot Voice dependency installer")
    print("Looking for 64-bit Python 3.11, 3.12 or 3.13...")
    selected, rejected = find_python()
    for info in rejected:
        print(f"  Skipped: {describe(info)} - not supported by the Windows packages")
    if selected is None:
        print()
        print("No compatible Python found.")
        print("Robot Voice needs 64-bit Python 3.12 (recommended), 3.11 or 3.13.")
        print("32-bit Python and native ARM64 Python cannot install Piper TTS and onnxruntime.")
        print("install.bat will download and install the official 64-bit Python 3.12 automatically.")
        return EXIT_NO_PYTHON
    print(f"Using {describe(selected)}: {selected['executable']}", flush=True)

    venv_python = VENV / "Scripts" / "python.exe"
    existing = probe([str(venv_python)]) if venv_python.exists() else None
    if VENV.exists() and not is_supported(existing):
        if existing:
            print(f"Old environment: {describe(existing)}", flush=True)
        remove_venv()
        existing = None
    if existing is None:
        run([*selected["command"], "-m", "venv", str(VENV)], "Creating .venv")
    if not venv_python.exists():
        raise InstallError("The .venv folder was created, but python.exe is missing.")

    # A newer pip is useful, but an already working pip can still install the requirements.
    run([str(venv_python), "-m", "pip", "install", "--upgrade", "pip"],
        "Updating pip (optional)", check=False)
    run([str(venv_python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
        "Installing dependencies from requirements.txt")

    print("> Checking imports", flush=True)
    check_code = (
        "import importlib.util, sys; "
        f"missing=[name for name in {REQUIRED_IMPORTS!r} if importlib.util.find_spec(name) is None]; "
        "print('Missing packages: ' + ', '.join(missing)) if missing else None; "
        "sys.exit(1 if missing else 0)"
    )
    run([str(venv_python), "-c", check_code], "Checking installed packages")
    run([str(venv_python), "-c", "import numpy, sounddevice, soundfile, piper_tts"],
        "Checking core audio modules")
    print()
    print("Done! Dependencies are installed. Now run run.bat.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except InstallError as exc:
        print()
        print(f"ERROR: {exc}")
        print("Check your internet connection and run install.bat again.")
        print("If pip mentions 'No matching distribution' for onnxruntime or piper-tts,")
        print("make sure you use 64-bit Python 3.12, 3.11 or 3.13, then delete .venv and retry.")
        print("If the problem persists, run install.bat again; it can install Python automatically.")
        raise SystemExit(1)
    except KeyboardInterrupt:
        print("\nInstallation cancelled.")
        raise SystemExit(130)
