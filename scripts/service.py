"""Entry point for the bundled, isolated Python helper."""

import asyncio
import sys

from doppio.__main__ import main

if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
