"""Launch the TXT Alignment Corrector.

    python main.py              -> desktop GUI
    python main.py correct ...  -> command line (see `python main.py -h`)
"""
import sys

from txtalign.cli import main

if __name__ == "__main__":
    sys.exit(main())
