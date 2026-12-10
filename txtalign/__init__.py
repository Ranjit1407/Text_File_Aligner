"""txtalign - detect and correct misaligned text in .txt files."""
from .engine import AlignmentEngine, CorrectionResult, correct_lines, correct_text
from .io_utils import TextDocument, read_text_file, write_text_file
from .profile import AlignmentProfile, learn_profile
from .validator import validate

__version__ = "1.0.0"

__all__ = [
    "AlignmentEngine",
    "AlignmentProfile",
    "CorrectionResult",
    "TextDocument",
    "correct_lines",
    "correct_text",
    "learn_profile",
    "read_text_file",
    "validate",
    "write_text_file",
]
