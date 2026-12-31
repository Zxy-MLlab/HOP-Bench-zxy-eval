#!/usr/bin/env python3
"""Install the read-only `hop-harness` container launcher kit across all 147 non-M01 tasks."""

from __future__ import annotations

import shutil
from pathlib import Path

KIT = Path("audit_tools/harness_kit/launcher")
ROOT = Path("repo-dataset/harbor_tasks")

DOCKERFILE_BLOCK = """
# HOP-Bench isolated 4-Harness launcher (read-only configs & binaries)
COPY harness_config/ /opt/harness_config/
COPY launcher/ /opt/hop-harness/
RUN install -d -m 0755 /run/hop-gates \\
    && chmod 0755 /opt/harness_config /opt/hop-harness /opt/hop-harness/launch.py \\
    && chmod 0644 /opt/harness_config/* /opt/hop-harness/standalone.py /opt/hop-harness/terminal.py /opt/hop-harness/*.hop.md \\
    && ln -sf /opt/hop-harness/launch.py /usr/local/bin/hop-harness \\
    && hop-harness --check >/dev/null
"""


def patch_dockerfile(df_path: Path, already_has_launcher: bool) -> bool:
    txt = df_path.read_text(encoding="utf-8")
    if "/usr/local/bin/hop-harness" in txt:
        return False
    if already_has_launcher and "/usr/local/bin/desk-harness" in txt:
        # Already has desk-harness; just symlink hop-harness -> desk-harness!
        txt = txt.replace(
            "ln -s /opt/desk-harness/launch.py /usr/local/bin/desk-harness",
            "ln -sf /opt/desk-harness/launch.py /usr/local/bin/desk-harness && ln -sf /opt/desk-harness/launch.py /usr/local/bin/hop-harness",
        )
        df_path.write_text(txt, encoding="utf-8")
        return True

    lines = txt.splitlines(keepends=True)
    # Insert right before ENTRYPOINT or CMD (or at end if neither)
    ins_idx = len(lines)
    for i, ln in enumerate(lines):
        stripped = ln.strip()
        if stripped.startswith(("ENTRYPOINT ", "ENTRYPOINT[", "CMD ", "CMD[")):
            ins_idx = i
            break
    # Avoid duplicate COPY harness_config/ /opt/harness_config/ if already present
    block = DOCKERFILE_BLOCK
    if "COPY harness_config/ /opt/harness_config" in txt:
        block = block.replace("COPY harness_config/ /opt/harness_config/\n", "")
    new_txt = "".join(lines[:ins_idx]) + block + "\n" + "".join(lines[ins_idx:])
    df_path.write_text(new_txt, encoding="utf-8")
    return True


def main() -> None:
    tasks = sorted(p for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("m01-"))
    copied, patched = 0, 0
    for t in tasks:
        env_dir = t / "environment"
        launcher_dir = env_dir / "launcher"
        had_launcher = launcher_dir.is_dir()
        if not had_launcher:
            shutil.copytree(KIT, launcher_dir)
            copied += 1
        if patch_dockerfile(env_dir / "Dockerfile", had_launcher):
            patched += 1
    print(f"Processed {len(tasks)} non-M01 tasks: copied launcher to {copied}, patched Dockerfile on {patched}")


if __name__ == "__main__":
    main()
