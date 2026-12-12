"""Guard the current declared Python policy without inspecting a live environment."""
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_default_python_and_frozen_lock_match_declared_support():
    target = (ROOT / ".python-version").read_text().strip()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    assert target == "3.15.3"
    assert project["project"]["requires-python"] == lock["requires-python"] == ">=3.11"


def test_ci_covers_declared_python_support_and_frozen_default():
    target = (ROOT / ".python-version").read_text().strip()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    matrix = re.search(r'^\s+python-version: \[(.+)\]$', ci, re.MULTILINE)
    assert matrix is not None
    versions = re.findall(r'"(3\.\d+)"', matrix.group(1))
    assert versions == ["3.11", "3.12", "3.13", "3.14", "3.15"]
    assert ".".join(target.split(".")[:2]) in versions
    frozen_job = ci.split("  locked-reproducibility:\n", 1)[1]
    assert f'python-version: "{target}"' in frozen_job
    assert f"uv sync --python {target} --frozen --extra dev" in frozen_job
    assert _has_exact_uv_install(frozen_job)

def _has_exact_uv_install(frozen_job: str) -> bool:
    """Require the operative single-line run step, not a substring or comment."""
    steps = re.split(r"(?m)^      - ", frozen_job)
    install_steps = [
        step for step in steps
        if step.splitlines() and step.splitlines()[0] == "name: Install pinned uv"
    ]
    return (
        len(install_steps) == 1
        and install_steps[0].splitlines() == [
            "name: Install pinned uv",
            "        run: python -m pip install uv==0.13.13",
        ]
    )


def test_uv_install_guard_rejects_wrong_pin_and_comment():
    step = (
        "      - name: Install pinned uv\n"
        "        run: python -m pip install uv==0.13.13\n"
    )
    assert _has_exact_uv_install(step)
    for wrong in (
        step.replace("0.13.13", "0.13.130"),
        step.replace("0.13.13", "0.13.14"),
        step.replace("0.13.13", "0.13.14 # python -m pip install uv==0.13.13"),
        step.replace("run:", "# run:"),
        step.replace("run:", "run: echo"),
        step + step,
        step.replace("Install pinned uv", "Other step"),
    ):
        assert not _has_exact_uv_install(wrong)
