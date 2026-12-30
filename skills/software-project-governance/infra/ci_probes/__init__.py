# -*- coding: utf-8 -*-
"""CI capability probes (D12): pinned environment probes and SQLite self-build helpers.

The Ubuntu self-built SQLite probe job builds both variants from the same
pinned SQLite amalgamation, 3.51.3 (the WAL-reset corruption fix line; see
docs/architecture/governance-records-evolution-design.md §4.4, §9.1, §10.1 D12):

  * nofts5/libsqlite3.so -- compiled without SQLITE_ENABLE_FTS5 (FTS5 disabled)
  * fts5/libsqlite3.so   -- compiled with -DSQLITE_ENABLE_FTS5 (FTS5 enabled)

The SHA-256 below belongs to sqlite-amalgamation-3510300.zip downloaded from
the pinned URL; build_sqlite.sh verifies it before compiling.
"""

PINNED_SQLITE_VERSION = "3.51.3"
MIN_SQLITE_VERSION = "3.51.3"
PINNED_SQLITE_AMALGAMATION_ID = "3510300"
PINNED_SQLITE_AMALGAMATION_URL = "https://www.sqlite.org/2026/sqlite-amalgamation-3510300.zip"
PINNED_SQLITE_AMALGAMATION_SHA256 = "acb1e6f5d832484bf6d32b681e858c38add8b2acdfd42ac5df24b8afb46552b4"
