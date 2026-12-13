"""`python -m coach_garmin`, or this file run as a script (the .mcpb manifest's entry_point): coach-garmin."""

import os
import sys

if not __package__:
    # Run as a file: coach_garmin is this file's folder, so its parent goes on sys.path.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from coach_garmin import main

main()
