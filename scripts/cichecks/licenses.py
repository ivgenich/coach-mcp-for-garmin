"""licenses: the reviewed licence of every pinned package, checked against the installed metadata."""

from __future__ import annotations

import re

from cichecks.common import (
    finish,
    say,
)


# Licence families allowed for the feature packages (SPDX ids, compared case-insensitively).
ALLOWED_LICENSES = {
    "mit",
    "bsd-2-clause",
    "bsd-3-clause",
    "0bsd",
    "apache-2.0",
    "psf-2.0",
    "isc",
    "mpl-2.0",
    "zlib",
    "cc0-1.0",
}
# Other licences, each reviewed: (SPDX id, reason).
LICENSE_EXCEPTIONS = {
    "lgpl-3.0-only": "psycopg is used unmodified as a separate, dynamically imported library; LGPL-3.0 then "
    "puts no terms on this repo's own code",
}
# The reviewed licence of every package in FEATURE_REQUIREMENTS (SPDX expression, from the wheel's metadata
# when it has one; checked against the installed metadata by `licenses`). A new pin needs a row here.
LICENSES = {
    # telemetry (config/requirements-telemetry.txt)
    "googleapis-common-protos": "Apache-2.0",
    "opentelemetry-exporter-http-transport": "Apache-2.0",
    "opentelemetry-exporter-otlp-common": "Apache-2.0",
    "opentelemetry-exporter-otlp-proto-common": "Apache-2.0",
    "opentelemetry-exporter-otlp-proto-http": "Apache-2.0",
    "opentelemetry-proto": "Apache-2.0",
    "opentelemetry-sdk": "Apache-2.0",
    "opentelemetry-semantic-conventions": "Apache-2.0",
    "protobuf": "BSD-3-Clause",
    # history search (config/requirements-history.txt)
    "asyncpg": "Apache-2.0",
    "distro": "Apache-2.0",
    "flatbuffers": "Apache-2.0",
    "greenlet": "MIT AND PSF-2.0",
    "httpcore": "BSD-3-Clause",
    "httpx": "BSD-3-Clause",
    "jsonpatch": "BSD-3-Clause",
    "jsonpointer": "BSD-3-Clause",
    "langchain-classic": "MIT",
    "langchain-core": "MIT",
    "langchain-postgres": "MIT",
    "langchain-protocol": "MIT",
    "langchain-text-splitters": "MIT",
    "langsmith": "MIT",
    "numpy": "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
    "onnxruntime": "MIT",
    "packaging": "Apache-2.0 OR BSD-2-Clause",
    "pgvector": "MIT",
    "psycopg": "LGPL-3.0-only",
    "psycopg-binary": "LGPL-3.0-only",
    "psycopg-pool": "LGPL-3.0-only",
    "pyyaml": "MIT",
    "requests-toolbelt": "Apache-2.0",
    "sniffio": "MIT OR Apache-2.0",
    "sqlalchemy": "MIT",
    "tenacity": "Apache-2.0",
    "tokenizers": "Apache-2.0",
    "uuid-utils": "BSD-3-Clause",
    "websockets": "BSD-3-Clause",
    "xxhash": "BSD-2-Clause",
    "zstandard": "BSD-3-Clause",
}
# The reviewed licence of every package in TEST_REQUIREMENTS (same rules as LICENSES; never shipped).
TEST_LICENSES = {
    "coverage": "Apache-2.0",
    "hypothesis": "MPL-2.0",
    "sortedcontainers": "Apache-2.0",
}


def license_ids(expression: str) -> set[str]:
    """The SPDX ids of an expression ("MPL-2.0 AND (Apache-2.0 OR MIT)"), lowercased."""
    return {
        w.lower()
        for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]*", expression)
        if w.upper() not in ("AND", "OR", "WITH")
    }


# Families read from free-text metadata (License: and classifiers) when there is no License-Expression.
_FAMILY_WORDS = (
    ("lgpl", "lgpl"),
    ("lesser general public", "lgpl"),
    ("agpl", "agpl"),
    ("affero", "agpl"),
    ("gpl", "gpl"),
    ("general public license", "gpl"),
    ("apache", "apache"),
    ("bsd", "bsd"),
    ("mit", "mit"),
    ("mozilla", "mpl"),
    ("mpl", "mpl"),
    ("python software", "psf"),
    ("psf", "psf"),
    ("isc", "isc"),
    ("zlib", "zlib"),
    ("cc0", "cc0"),
    ("public domain", "cc0"),
)


def license_family(spdx_id: str) -> str:
    low = spdx_id.lower()
    for word, family in _FAMILY_WORDS:
        if word in low:
            return family
    return low


def metadata_families(meta) -> set[str]:
    """Licence families an installed distribution's metadata declares (empty when it declares none)."""
    expression = meta.get("License-Expression")
    if expression:
        return {license_family(i) for i in license_ids(expression)}
    texts = [(meta.get("License") or "").split("\n", 1)[0][:200]]
    texts += [c.split("::")[-1] for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    families = set()
    for text in texts:
        low = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
        for word, family in _FAMILY_WORDS:
            if re.search(rf"\b{word}\b", low):
                families.add(family)
                break
    families.discard("")
    return families


def cmd_licenses(args) -> int:
    import importlib.metadata as md

    problems, checked = [], 0
    for name, expression in sorted({**LICENSES, **TEST_LICENSES}.items()):
        for spdx in sorted(license_ids(expression)):
            if spdx not in ALLOWED_LICENSES and spdx not in LICENSE_EXCEPTIONS:
                problems.append(f"{name}: licence {spdx} is neither allowed nor a reviewed exception")
        try:
            meta = md.distribution(name).metadata
        except md.PackageNotFoundError:
            continue
        checked += 1
        declared = metadata_families(meta)
        reviewed = {license_family(i) for i in license_ids(expression)}
        if declared - reviewed:
            problems.append(
                f"{name}: the installed metadata declares {', '.join(sorted(declared - reviewed))}, "
                f"not in the reviewed {expression!r}; review it and update LICENSES"
            )
    for spdx, reason in sorted(LICENSE_EXCEPTIONS.items()):
        say(f"licenses: reviewed exception {spdx}: {reason}")
    say(
        f"licenses: {len(LICENSES) + len(TEST_LICENSES)} reviewed packages, {checked} installed here and checked against their metadata"
    )
    return finish("licenses", problems)
