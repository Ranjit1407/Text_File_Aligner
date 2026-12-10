from pathlib import Path

import pytest

from txtalign.service import load_reference

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
MISALIGNED = SAMPLES / "misaligned_input.txt"
ALIGNED = SAMPLES / "aligned_reference.txt"


@pytest.fixture(scope="session")
def reference():
    return load_reference(ALIGNED)


@pytest.fixture(scope="session")
def profile(reference):
    return reference.profile
