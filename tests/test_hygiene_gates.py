"""Gate M0 hygiene checks: no hardcoded drive letters, no ROS 2/serial in core."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from rm27_sdr.paths import repo_root

DRIVE_LETTER_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
FORBIDDEN_IMPORTS = frozenset({"rclpy", "rclcpp", "ros2", "serial", "pyserial"})
FORBIDDEN_TEXT_TOKENS = (
    "rclpy",
    "rclcpp",
    "pyserial",
    "/dev/ttyUSB",
    "/dev/ttyACM",
)


def _iter_files(roots: list[Path], suffixes: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for root in roots:
        if root.is_file():
            found.append(root)
        elif root.is_dir():
            for p in root.rglob("*"):
                if p.is_file() and p.suffix in suffixes and "__pycache__" not in p.parts:
                    found.append(p)
    return sorted(set(found))


def test_no_hardcoded_windows_drive_letters() -> None:
    root = repo_root()
    scan_targets = [
        root / "src" / "rm27_sdr",
        root / "configs",
        root / "tests",
        root / "docker",
        root / "rf_sim",
        root / "docs",
        root / ".env.example",
    ]
    files = _iter_files(
        scan_targets,
        (".py", ".yaml", ".yml", ".md", ".json", ".example", ".toml", ".txt", ""),
    )
    # Exclude docker files only if they have no suffix — handle Dockerfile.* explicitly
    for extra in (root / "docker").glob("Dockerfile*"):
        if extra.is_file() and extra not in files:
            files.append(extra)

    violations: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if DRIVE_LETTER_RE.search(line):
                violations.append(f"{path.relative_to(root)}:{lineno}: {line.strip()}")

    assert not violations, "Hardcoded Windows drive-letter paths found:\n" + "\n".join(violations)


def test_no_ros2_or_serial_in_core_library() -> None:
    root = repo_root()
    core_dir = root / "src" / "rm27_sdr"
    py_files = sorted(core_dir.rglob("*.py"))
    assert py_files, "Expected Python modules under src/rm27_sdr/"

    import_violations: list[str] = []
    token_violations: list[str] = []

    for path in py_files:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN_IMPORTS:
                        import_violations.append(f"{path.relative_to(root)}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    top = node.module.split(".")[0]
                    if top in FORBIDDEN_IMPORTS:
                        import_violations.append(f"{path.relative_to(root)}:{node.lineno}: from {node.module}")

        for lineno, line in enumerate(text.splitlines(), start=1):
            for tok in FORBIDDEN_TEXT_TOKENS:
                if tok in line:
                    token_violations.append(f"{path.relative_to(root)}:{lineno}: {tok}")

    assert not import_violations, "Forbidden imports in src/rm27_sdr/:\n" + "\n".join(import_violations)
    assert not token_violations, "Forbidden ROS2/serial tokens in src/rm27_sdr/:\n" + "\n".join(token_violations)
