"""Gate M0/M2 hygiene checks: no drive letters, no ROS 2 in core/GR/TX, no serial anywhere."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from rm27_sdr.paths import repo_root

DRIVE_LETTER_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
ROS_IMPORTS = frozenset({"rclpy", "rclcpp", "ros2"})
SERIAL_IMPORTS = frozenset({"serial", "pyserial"})
ROS_TEXT_TOKENS = ("rclpy", "rclcpp")
SERIAL_TEXT_TOKENS = ("pyserial", "/dev/ttyUSB", "/dev/ttyACM")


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
        root / "gnuradio",
        root / "tx_nanosdr",
        root / "ros2_bridge",
        root / "configs",
        root / "tests",
        root / "docker",
        root / "rf_sim",
        root / "docs",
        root / ".env.example",
    ]
    files = _iter_files(
        scan_targets,
        (".py", ".yaml", ".yml", ".md", ".json", ".xml", ".cfg", ".example", ".toml", ".txt", ""),
    )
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


def _scan_python_tree(
    dirs: list[Path],
    forbidden_imports: frozenset[str],
    forbidden_tokens: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    root = repo_root()
    import_violations: list[str] = []
    token_violations: list[str] = []
    for base in dirs:
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top in forbidden_imports:
                            import_violations.append(
                                f"{path.relative_to(root)}:{node.lineno}: import {alias.name}"
                            )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    if top in forbidden_imports:
                        import_violations.append(
                            f"{path.relative_to(root)}:{node.lineno}: from {node.module}"
                        )
            for lineno, line in enumerate(text.splitlines(), start=1):
                for tok in forbidden_tokens:
                    if tok in line:
                        token_violations.append(f"{path.relative_to(root)}:{lineno}: {tok}")
    return import_violations, token_violations


def test_no_ros2_or_serial_in_core_library() -> None:
    root = repo_root()
    non_ros_dirs = [root / "src" / "rm27_sdr", root / "gnuradio", root / "tx_nanosdr"]
    ros_imp, ros_tok = _scan_python_tree(non_ros_dirs, ROS_IMPORTS, ROS_TEXT_TOKENS)
    assert not ros_imp, "Forbidden ROS 2 imports outside ros2_bridge:\n" + "\n".join(ros_imp)
    assert not ros_tok, "Forbidden ROS 2 tokens outside ros2_bridge:\n" + "\n".join(ros_tok)

    all_dirs = [*non_ros_dirs, root / "ros2_bridge"]
    ser_imp, ser_tok = _scan_python_tree(all_dirs, SERIAL_IMPORTS, SERIAL_TEXT_TOKENS)
    assert not ser_imp, "Forbidden serial imports (referee UART owned by main radar):\n" + "\n".join(ser_imp)
    assert not ser_tok, "Forbidden serial tokens (referee UART owned by main radar):\n" + "\n".join(ser_tok)
