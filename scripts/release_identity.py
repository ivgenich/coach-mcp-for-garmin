"""The release identity rule, for the scripts in this folder: every email on a release commit and tag is a GitHub
noreply address and every date is in UTC (+0000). scripts/ci-checks.py (identity) and scripts/release-check.py
(R6) both read it from here, so the two cannot drift apart. Standard library only.
"""

from __future__ import annotations

NOREPLY = "@users.noreply.github.com"
UTC_OFFSET = "+0000"


def is_noreply(email: str) -> bool:
    """True when EMAIL (bare or in <...>, as git's %(taggeremail) gives it) is a GitHub noreply address."""
    return email.strip().strip("<>").lower().endswith(NOREPLY)


def is_utc(offset: str) -> bool:
    """True when OFFSET (git's --date=format:%z) is +0000."""
    return offset.strip() == UTC_OFFSET
