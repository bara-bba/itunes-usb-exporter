"""Double-click to open the exporter on this PC (see server/pc.py)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'server'))
import pc  # noqa: E402

pc.main()
