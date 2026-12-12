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
    assert "python -m pip install uv==0.13.13" in frozen_job
