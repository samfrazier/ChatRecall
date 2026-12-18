# SPDX-License-Identifier: AGPL-3.0-only
"""Allow `python -m chatrecall`."""

import sys

from chatrecall.cli import main

sys.exit(main())
