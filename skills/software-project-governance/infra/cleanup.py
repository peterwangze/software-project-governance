#!/usr/bin/env python3
"""
Declarative cleanup script for software-project-governance plugin.

Computes REDUNDANT = ACTUAL - CANONICAL - EXCLUDE using manifest.json
as the single source of truth, then classifies and optionally removes
redundant files.

Usage:
    python cleanup.py --dry-run
    python cleanup.py --target /path/to/plugin/cache
    python cleanup.py --json --dry-run
    python cleanup.py --categories P0,P1
"""

import argparse
import fnmatch
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, NoReturn, Optional, Set


# ─── Error codes ──────────────────────────────────────────────
ERR_NOTHING_TO_CLEAN  = 1   # CLEANUP-ERR-002
ERR_MANIFEST_NOT_FOUND = 2  # CLEANUP-ERR-003
ERR_TARGET_NOT_FOUND   = 3  # CLEANUP-ERR-001
ERR_INVALID_CLEANUP_SCOPE = 4  # CLEANUP-ERR-004
# Same code value: a project directory is refused with the existing
# "invalid cleanup scope" exit code (FIX-585, CLEANUP-ERR-004).
ERR_PROJECT_DIRECTORY_REFUSED = 4  # CLEANUP-ERR-004


# ─── Constants ────────────────────────────────────────────────
_HARD_PROTECTED = {
    # Absolute protection: these paths are NEVER deleted, regardless of manifest.
    ".git", ".git/",
    ".governance", ".governance/",
}

# Directories that constitute the plugin installation boundary.
# scan_actual() only walks these subtrees — user project files outside
# these directories are never scanned and therefore never flagged as
# redundant (FIX-053).
#
# Keep in sync with manifest.json product.entries dir paths.
# Any new top-level dir added there MUST also be added here.
PLUGIN_SCOPE_DIRS = {
    "skills",
    "agents",
    "commands",
    "adapters",
    # FIX-310: the dsh delivery surface — the preset payload the host row
    # renders (`agent-presets/governance/`: composition template + preset.yml)
    # and the host row module itself (`lib/index.js`). Declared here so
    # cleanup.py can purge stale payload files after an upgrade, and so the
    # manifest cleanup_scope stays in sync (FIX-053 F-001).
    "agent-presets",
    "lib",
    ".claude-plugin",
    ".codex-plugin",
    ".zcode-plugin",
    ".agents",
}


# ─── Core functions ───────────────────────────────────────────

def manifest_cleanup_scope_dirs(manifest: dict) -> Set[str]:
    """Return cleanup scan roots declared by manifest.json.

    The manifest is the canonical product artifact source.  A missing
    cleanup_scope keeps backward compatibility by falling back to the historical
    constant, but new manifests should declare the scope explicitly.
    """
    configured = manifest.get("cleanup_scope", {}).get("directories", [])
    if not configured:
        return set(PLUGIN_SCOPE_DIRS)

    if not isinstance(configured, list):
        print(
            "[CLEANUP-ERR-004] cleanup_scope.directories must be a list.",
            file=sys.stderr,
        )
        sys.exit(ERR_INVALID_CLEANUP_SCOPE)

    normalized: Set[str] = set()
    invalid: List[str] = []
    for item in configured:
        raw = str(item)
        value = raw.strip().replace("\\", "/")
        parts = [part for part in value.split("/") if part]
        if (
            not value
            or value in {".", ".."}
            or Path(value).is_absolute()
            or value.startswith("/")
            or value.startswith("//")
            or any(part in {".", ".."} for part in parts)
            or value not in PLUGIN_SCOPE_DIRS
        ):
            invalid.append(raw)
            continue
        normalized.add(value)

    if invalid or not normalized:
        print(
            "[CLEANUP-ERR-004] Invalid cleanup_scope.directories: "
            f"{', '.join(invalid) if invalid else '<empty>'}. "
            f"Allowed values: {', '.join(sorted(PLUGIN_SCOPE_DIRS))}.",
            file=sys.stderr,
        )
        sys.exit(ERR_INVALID_CLEANUP_SCOPE)

    return normalized

def load_manifest(path: Path) -> dict:
    """Load and parse manifest.json.

    Args:
        path: Path to manifest.json.

    Returns:
        Parsed manifest as dict.

    Raises:
        SystemExit(ERR_MANIFEST_NOT_FOUND) if file missing or unparseable.
    """
    if not path.exists():
        print(
            f"[CLEANUP-ERR-003] Manifest not found: {path}\n"
            f"Hint: ensure skills/software-project-governance/core/manifest.json exists.",
            file=sys.stderr,
        )
        sys.exit(ERR_MANIFEST_NOT_FOUND)
    try:
        with open(path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(
            f"[CLEANUP-ERR-003] Failed to parse manifest {path}: {e}",
            file=sys.stderr,
        )
        sys.exit(ERR_MANIFEST_NOT_FOUND)
    return manifest


def _resolve_path(rel: str) -> str:
    """Normalize a relative path to use forward slashes."""
    return rel.replace("\\", "/")


def _is_evidence_artifact_path(rel_path: str) -> bool:
    """D11a (FEAT-148) hard exclusion: ``materials/<task>/artifacts/...``.

    External evidence bodies are the highest retention class (never auto-
    cleaned, never deleted by this tool).  The predicate matches the
    artifacts subtree both relative to a governance root and inside any
    scanned plugin tree, and is consulted independently of manifest
    exclude entries so a manifest edit cannot silently drop the protection.
    """
    normalized = _resolve_path(str(rel_path or ""))
    parts = [part for part in normalized.split("/") if part]
    for index, part in enumerate(parts):
        if part != "materials":
            continue
        if (index + 3 < len(parts)
                and parts[index + 2] == "artifacts"
                and parts[index + 3]):
            return True
    return False


def _is_path_excluded(rel_path: str, excludes: Set[str]) -> bool:
    """Check whether *rel_path* matches any exclude pattern.

    Semantics:
      - Entries ending with ``/`` match **any** occurrence of that directory
        in the path (root-prefix OR nested as a path component).
        E.g. ``.git/`` matches both ``.git/config`` and
        ``e2e-test-project/.git/HEAD``.
      - Entries without ``/`` match the *filename* component only.
        E.g. ``*.pyc`` matches ``foo.pyc`` and ``a/b/c/foo.pyc``.
      - Entries containing ``/`` (but not ending with ``/``) match
        the full relative path via fnmatch.
    """
    p = Path(rel_path)
    segments = rel_path.split("/")
    for exc in excludes:
        exc_clean = exc.rstrip("/").replace("\\", "/")

        # Directory-prefix match: root-prefix OR nested as a path component
        if exc.endswith("/"):
            exc_name = exc_clean.rstrip("/")
            if rel_path == exc_name or rel_path.startswith(exc_name + "/"):
                return True
            # Also match if the directory appears nested anywhere (e.g.
            # "project/e2e-test-project/.git/HEAD" matches ".git/")
            if exc_name in segments:
                return True
            continue

        # Name-only pattern: match against the final component
        if "/" not in exc_clean:
            if fnmatch.fnmatch(p.name, exc_clean):
                return True
            continue

        # Full-path pattern
        if fnmatch.fnmatch(rel_path, exc_clean):
            return True

    return False


def _expand_section(manifest: dict, section_key: str, root: Path) -> Set[str]:
    """Expand one manifest section (product / repo_only / root_entries)
    into a set of relative file paths."""
    result: Set[str] = set()

    section = manifest.get(section_key, {})
    if not section:
        return result

    # ── Explicit entries ──
    for entry in section.get("entries", []):
        path_str = entry["path"]
        if entry["type"] == "file":
            result.add(_resolve_path(path_str))
        elif entry["type"] == "dir":
            result.add(_resolve_path(path_str).rstrip("/") + "/")
            p = root / path_str
            if p.exists() and p.is_dir():
                for f in p.rglob("*"):
                    if f.is_file():
                        result.add(_resolve_path(str(f.relative_to(root))))

    # ── Glob patterns ──
    for pattern in section.get("glob_patterns", []):
        pattern_normalized = pattern.replace("\\", "/")
        for match in root.glob(pattern_normalized):
            rel = _resolve_path(str(match.relative_to(root)))
            if match.is_file():
                result.add(rel)
            elif match.is_dir():
                result.add(rel.rstrip("/") + "/")
                for f in match.rglob("*"):
                    if f.is_file():
                        result.add(_resolve_path(str(f.relative_to(root))))

    return result


def expand_canonical(manifest: dict, root: Path) -> Set[str]:
    """Expand all manifest sections into a set of relative file paths.

    Sections expanded: root_entries, product, repo_only.
    When running in a plugin cache (product-only), repo_only globs
    are harmless no-ops because the directories don't exist.

    All paths use Unix-style ``/`` separators.
    """
    canonical: Set[str] = set()

    # Expand root-level file entries (README.md, CLAUDE.md, etc.)
    for file_entry in manifest.get("root_entries", {}).get("files", []):
        canonical.add(_resolve_path(file_entry))

    for dir_entry in manifest.get("root_entries", {}).get("directories", []):
        canonical.add(_resolve_path(dir_entry).rstrip("/") + "/")
        p = root / dir_entry
        if p.exists() and p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    canonical.add(_resolve_path(str(f.relative_to(root))))

    # Expand product and repo_only sections
    canonical |= _expand_section(manifest, "product", root)
    canonical |= _expand_section(manifest, "repo_only", root)

    return canonical


def scan_actual(root: Path, excludes: Set[str], scope_dirs: Optional[Set[str]] = None) -> Set[str]:
    """Scan only plugin-scope directories under *root* and return the set
    of relative file paths.

    Only PLUGIN_SCOPE_DIRS subtrees are traversed (FIX-053).  User project
    files outside these directories are never touched — they never appear in
    the actual set and therefore never become "redundant".

    Directories are NOT included -- only regular files.  Paths matching
    *excludes* are silently dropped.
    """
    if not root.exists():
        print(
            f"[CLEANUP-ERR-001] Target directory not found: {root}",
            file=sys.stderr,
        )
        sys.exit(ERR_TARGET_NOT_FOUND)

    actual: Set[str] = set()
    for scope_dir in sorted(scope_dirs or PLUGIN_SCOPE_DIRS):
        scope_path = root / scope_dir
        if not scope_path.exists() or not scope_path.is_dir():
            continue
        for f in scope_path.rglob("*"):
            if not f.is_file():
                continue
            rel = _resolve_path(str(f.relative_to(root)))
            if _is_path_excluded(rel, excludes):
                continue
            if _is_evidence_artifact_path(rel):
                continue
            actual.add(rel)
    return actual


def compute_redundant(manifest_path: Path, target_root: Path) -> dict:
    """Compute **REDUNDANT = ACTUAL - CANONICAL - EXCLUDE**.

    Returns a dict with keys:
        manifest_version, total_actual, total_canonical,
        canonical (expanded set, including "dir/" strings),
        redundant_count, redundant_files (sorted list).
    """
    # Check target existence FIRST (before manifest) so the right error
    # code (ERR-001 vs ERR-003) is produced for explicit --target.
    if not target_root.exists():
        print(
            f"[CLEANUP-ERR-001] Target directory not found: {target_root}",
            file=sys.stderr,
        )
        sys.exit(ERR_TARGET_NOT_FOUND)

    manifest = load_manifest(manifest_path)

    # Build exclude set from manifest + hard protections
    exc_entries = set(
        manifest.get("exclude_from_cleanup", {}).get("entries", [])
    )
    exc_user = set(
        manifest.get("exclude_from_cleanup", {}).get("user_data_dirs", [])
    )
    excludes = exc_entries | exc_user

    canonical = expand_canonical(manifest, target_root)
    scope_dirs = manifest_cleanup_scope_dirs(manifest)
    actual = scan_actual(target_root, excludes, scope_dirs)

    # Remove directory entries from canonical for diff purposes
    # (actual only contains files, so dirs in canonical would never match)
    canonical_files = {p for p in canonical if not p.endswith("/")}

    redundant = sorted(actual - canonical_files)

    return {
        "manifest_version": manifest.get("version", "unknown"),
        "total_actual": len(actual),
        "total_canonical": len(canonical_files),
        "canonical": canonical,
        "cleanup_scope_dirs": sorted(scope_dirs),
        "redundant_count": len(redundant),
        "redundant_files": redundant,
    }


def classify_redundant(
    redundant_files: List[str], manifest: dict, target_root: Path
) -> Dict[str, List[str]]:
    """Classify each redundant file into P0 / P1 / P2.

    P0 — Must remove:
        * File content contains ``plugin 发现 stub`` (old stub residue).
        * File lives in a directory NOT declared as a ``dir`` entry in
          ``manifest.product.entries`` (structural orphan).

    P1 — Suggest remove:
        * File not in canonical set but its *parent directory IS* declared
          in the manifest (extra file inside a known directory).

    P2 — Caution:
        * Unable to determine source (fallback -- should normally be empty).
    """
    p0: List[str] = []
    p1: List[str] = []
    p2: List[str] = []

    # Collect declared directory paths from manifest
    declared_dirs: Set[str] = set()
    for entry in manifest.get("product", {}).get("entries", []):
        if entry["type"] == "dir":
            declared_dirs.add(entry["path"].rstrip("/").rstrip("\\"))

    for file_path in redundant_files:
        full_path = target_root / file_path

        # ── P0 marker: stub content ──
        is_stub = False
        try:
            if full_path.exists() and full_path.is_file():
                with open(full_path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read(4096)
                    if "plugin 发现 stub" in content:
                        is_stub = True
        except (OSError, UnicodeDecodeError):
            pass

        # ── Check parent directory declaration ──
        parent = _resolve_path(str(Path(file_path).parent)).rstrip("/")

        in_declared_dir = any(
            parent == d or parent.startswith(d + "/") for d in declared_dirs
        )

        if is_stub or not in_declared_dir:
            p0.append(file_path)
        elif in_declared_dir:
            p1.append(file_path)
        else:
            p2.append(file_path)

    return {"P0": p0, "P1": p1, "P2": p2}


def compute_dirs_to_delete(
    target_root: Path,
    files_to_delete: List[str],
    scope_dirs: List[str],
) -> List[str]:
    """Return the directories that will be empty once *files_to_delete* is gone.

    Only the manifest-declared cleanup scope is traversed (FIX-577).  A
    directory qualifies when every entry is either a file scheduled for
    deletion or a qualifying subdirectory.  Any other entry -- another
    file, a link, a non-qualifying subdirectory -- keeps the directory.

    A link is not a directory: the entry rule above (a link keeps its
    directory and is not descended) also applies to a boundary directory
    itself.  A symlinked boundary dir is skipped -- never walked, never
    listed; its target lives outside the target root.

    The result is ordered children-first (reverse lexicographic), so
    removing them in order works bottom-up.  An empty deletion list yields
    an empty list (the caller's gate).
    """
    if not files_to_delete:
        return []

    scheduled = {_resolve_path(path).rstrip("/") for path in files_to_delete}
    removable: Set[str] = set()

    for scope_dir in sorted(scope_dirs):
        scope_path = target_root / scope_dir
        if scope_path.is_symlink() or not scope_path.is_dir():
            continue
        for dirpath_str, _dirnames, _filenames in os.walk(
            str(scope_path), topdown=False
        ):
            dirpath = Path(dirpath_str)
            try:
                entries = list(dirpath.iterdir())
            except OSError:
                continue
            keep = False
            for entry in entries:
                entry_rel = _resolve_path(str(entry.relative_to(target_root)))
                if entry.is_symlink():
                    keep = True
                    break
                if entry.is_dir():
                    if entry_rel not in removable:
                        keep = True
                        break
                elif entry_rel not in scheduled:
                    keep = True
                    break
            if not keep:
                removable.add(
                    _resolve_path(str(dirpath.relative_to(target_root)))
                )

    return sorted(removable, reverse=True)


def _cleanup_empty_dirs(root: Path, directories: List[str]) -> int:
    """Remove the directories listed by :func:`compute_dirs_to_delete`.

    Only directories inside the manifest cleanup scope are ever passed in
    (FIX-577), children first.  ``rmdir`` failures -- e.g. a directory that
    a failed file deletion left non-empty -- are not errors and are not
    counted.

    Returns the number of directories removed.
    """
    removed = 0
    for rel_dir in directories:
        try:
            (root / rel_dir).rmdir()
            removed += 1
        except OSError:
            pass
    return removed


def _strip_protected(files: List[str]) -> List[str]:
    """Remove any hard-protected paths from the list."""
    result: List[str] = []
    for f in files:
        f_clean = f.rstrip("/")
        if f_clean in _HARD_PROTECTED or any(
            f_clean.startswith(p.rstrip("/") + "/") for p in _HARD_PROTECTED
        ):
            continue
        if _is_evidence_artifact_path(f_clean):
            continue
        result.append(f)
    return result


def project_directory_evidence(
    target_root: Path,
    canonical: Set[str],
    owned_dirs: Set[str],
    scope_dirs: List[str],
) -> List[str]:
    """Return evidence that *target_root* is a project directory (FIX-585).

    Rules (design addendum 4.1):
      M1 -- a top-level ``.git`` (directory or file).
      M2 -- a top-level ``.governance`` (directory or file).
      F1 -- a top-level directory that is not declared.
      F2 -- a boundary directory that is not itself declared as a whole
            (today only ``skills``) has a first-level entry that is not
            declared; files, directories and empty directories all count.

    Top-level files are never evidence.  An entry name counts as declared
    when the name itself, ``name/`` or some ``name/...`` path is in
    *canonical*; ``owned_dirs`` are the manifest's directory entries.

    Evidence strings are ``"<rule> <relative posix path>"``; a listing
    failure is recorded as ``"X <path>"`` (``"X ."`` for the root).  Order:
    X (sorted), M1, M2, F1 (sorted), F2 (sorted).
    """
    failures: List[str] = []
    m1: List[str] = []
    m2: List[str] = []
    f1: List[str] = []
    f2: List[str] = []

    def is_declared(rel_path: str) -> bool:
        rel = _resolve_path(rel_path).rstrip("/")
        return (
            rel in canonical
            or (rel + "/") in canonical
            or any(path.startswith(rel + "/") for path in canonical)
        )

    try:
        top_entries = sorted(target_root.iterdir(), key=lambda p: p.name)
    except OSError:
        failures.append("X .")
        top_entries = []

    for entry in top_entries:
        if entry.name == ".git":
            m1.append("M1 .git")
        elif entry.name == ".governance":
            m2.append("M2 .governance")
        elif entry.is_dir() and not is_declared(entry.name):
            f1.append(f"F1 {entry.name}")

    for scope_dir in sorted(scope_dirs):
        rel_scope = _resolve_path(scope_dir).rstrip("/")
        if rel_scope in owned_dirs:
            continue
        scope_path = target_root / rel_scope
        if not scope_path.is_dir():
            continue
        try:
            children = sorted(scope_path.iterdir(), key=lambda p: p.name)
        except OSError:
            failures.append(f"X {rel_scope}")
            continue
        for child in children:
            if not is_declared(f"{rel_scope}/{child.name}"):
                f2.append(f"F2 {rel_scope}/{child.name}")

    return sorted(failures) + m1 + m2 + f1 + f2


def _project_evidence_if_deleting(
    manifest: dict,
    result: dict,
    target_root: Path,
    files_to_delete: List[str],
) -> List[str]:
    """Return project-directory evidence only when files are to be deleted."""
    if not files_to_delete:
        return []
    owned_dirs: Set[str] = {
        _resolve_path(entry["path"]).rstrip("/")
        for section_key in ("product", "repo_only")
        for entry in manifest.get(section_key, {}).get("entries", [])
        if entry.get("type") == "dir"
    }
    owned_dirs |= {
        _resolve_path(dir_entry).rstrip("/")
        for dir_entry in manifest.get("root_entries", {}).get(
            "directories", []
        )
    }
    return project_directory_evidence(
        target_root,
        result["canonical"],
        owned_dirs,
        result["cleanup_scope_dirs"],
    )


def _refuse_project_directory(evidence: List[str]) -> NoReturn:
    """Print the refusal envelope to stderr and exit (FIX-585)."""
    sys.stdout.flush()
    print(
        "[CLEANUP-ERR-004] Real cleanup refused: the target root is a "
        "project directory, not an exclusive plugin install root.\n"
        f"  Evidence: {'; '.join(evidence)}\n"
        "  Nothing was deleted. The list printed on stdout is not a "
        "deletion list for this directory: it mixes this plugin's\n"
        "  leftovers with files that are not this plugin's. To clean for "
        "real, run this tool on the plugin's own install root (a "
        "directory that contains only this plugin).",
        file=sys.stderr,
    )
    sys.exit(ERR_PROJECT_DIRECTORY_REFUSED)


# ─── Main entry ───────────────────────────────────────────────

def run_cleanup(
    manifest_path: Path,
    target_root: Path,
    dry_run: bool = False,
    categories: Optional[List[str]] = None,
    json_output: bool = False,
) -> dict:
    """Main cleanup routine.

    1. Compute redundant files (ACTUAL - CANONICAL - EXCLUDE).
    2. Classify into P0 / P1 / P2.
    3. Print (or JSON-emit) the report.
    4. If not dry-run, delete files in the requested categories.

    For a nonempty deletion list in a project directory, a real text run prints
    the refusal envelope and exits 4, and JSON mode only adds project_evidence to the report.

    Returns the report dict.
    """
    if categories is None:
        categories = ["P0", "P1", "P2"]

    # ── 1. Compute ──
    result = compute_redundant(manifest_path, target_root)
    redundant_files = result["redundant_files"]

    if not redundant_files:
        if json_output:
            print(
                json.dumps(
                    {
                        "status": "clean",
                        "message": "No redundant files found. Plugin installation is clean.",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                "[CLEANUP-ERR-002] No redundant files found. "
                "Plugin installation is clean."
            )
        sys.exit(ERR_NOTHING_TO_CLEAN)

    # ── 2. Classify ──
    manifest = load_manifest(manifest_path)
    classified = classify_redundant(redundant_files, manifest, target_root)

    # ── 3. Filter by requested categories ──
    files_to_delete: List[str] = []
    for cat in categories:
        files_to_delete.extend(classified.get(cat, []))
    files_to_delete = sorted(set(files_to_delete))

    # ── 4. Hard safety strip ──
    files_to_delete = _strip_protected(files_to_delete)

    # ── 4b. Project-directory evidence (read-only) ──
    project_evidence = _project_evidence_if_deleting(manifest, result, target_root, files_to_delete)

    # ── 5. Build report ──
    directories_to_delete = compute_dirs_to_delete(
        target_root, files_to_delete, result["cleanup_scope_dirs"]
    )
    report = {
        "manifest_version": result["manifest_version"],
        "dry_run": dry_run,
        "total_actual_files": result["total_actual"],
        "total_canonical_files": result["total_canonical"],
        "cleanup_scope_dirs": result["cleanup_scope_dirs"],
        "total_redundant": result["redundant_count"],
        "classification": {
            "P0_must_remove": len(classified.get("P0", [])),
            "P1_suggest_remove": len(classified.get("P1", [])),
            "P2_caution": len(classified.get("P2", [])),
        },
        "files_to_delete": files_to_delete,
        "directories_to_delete": directories_to_delete,
        "details": classified,
    }
    if project_evidence:
        report["project_evidence"] = project_evidence

    if json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    # ── 6a. Human-readable output ──
    print(f"Manifest version : {report['manifest_version']}")
    print(f"Canonical files  : {report['total_canonical_files']}")
    print(f"Actual files     : {report['total_actual_files']}")
    print(f"Redundant files  : {report['total_redundant']}")
    print()

    if not files_to_delete:
        print("No files to delete in selected categories.")
        return report

    # P0
    if "P0" in categories and classified.get("P0"):
        print(f"━━━ P0 — Must remove ({len(classified['P0'])} file(s))")
        print("    (stub residue / undeclared directory)")
        for f in classified["P0"]:
            print(f"  - {f}")
        print()

    # P1
    if "P1" in categories and classified.get("P1"):
        print(
            f"━━━ P1 — Suggest remove ({len(classified['P1'])} file(s))"
        )
        print("    (extra files in declared directories)")
        for f in classified["P1"]:
            print(f"  - {f}")
        print()

    # P2
    if "P2" in categories and classified.get("P2"):
        print(f"━━━ P2 — Caution ({len(classified['P2'])} file(s))")
        print("    (undetermined source)")
        for f in classified["P2"]:
            print(f"  - {f}")
        print()

    # ── 6b. Execute ──
    if dry_run:
        print(
            f"[DRY-RUN] Would delete {len(files_to_delete)} file(s). "
            f"No changes made."
        )
        if directories_to_delete:
            print(
                f"[DRY-RUN] Would remove {len(directories_to_delete)} "
                f"empty director(y/ies):"
            )
            for rel_dir in directories_to_delete:
                print(f"  - {rel_dir}")
        if project_evidence:
            print(
                "[NOTE] Target root looks like a project directory "
                f"({'; '.join(project_evidence)}). A real run would be "
                "refused here. The list above is not a deletion list for "
                "this directory."
            )
        return report

    if project_evidence:
        _refuse_project_directory(project_evidence)

    deleted = 0
    errors = 0
    for rel_path in files_to_delete:
        full_path = target_root / rel_path
        try:
            if full_path.exists():
                full_path.unlink()
                deleted += 1
        except OSError as e:
            print(f"  ERROR deleting {rel_path}: {e}", file=sys.stderr)
            errors += 1

    # Remove empty directories left behind (cleanup scope only)
    empty_dirs_removed = _cleanup_empty_dirs(target_root, directories_to_delete)

    print("Cleanup complete:")
    print(f"  Deleted {deleted} file(s)")
    if errors:
        print(f"  {errors} error(s) encountered")
    if empty_dirs_removed:
        print(f"  Removed {empty_dirs_removed} empty director(y/ies)")
    print("  Plugin installation is now clean.")

    return report


# ─── CLI entry point ──────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Declarative cleanup — removes files not declared in "
            "canonical manifest (manifest.json)."
        ),
    )
    parser.add_argument(
        "--target",
        type=str,
        default=None,
        help=(
            "Target root directory to scan. "
            "Default: current working directory."
        ),
    )
    parser.add_argument(
        "--manifest",
        type=str,
        default=None,
        help=(
            "Path to manifest.json. "
            "Default: <target>/skills/software-project-governance/core/manifest.json"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without actually deleting.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON (machine-readable).",
    )
    parser.add_argument(
        "--categories",
        type=str,
        default="P0,P1,P2",
        help=(
            "Comma-separated list of categories to clean. "
            "Default: P0,P1,P2"
        ),
    )

    args = parser.parse_args()

    # Determine target root
    target_root = Path(args.target) if args.target else Path.cwd()
    target_root = target_root.resolve()

    # Determine manifest path
    if args.manifest:
        manifest_path = Path(args.manifest).resolve()
    else:
        manifest_path = (
            target_root
            / "skills"
            / "software-project-governance"
            / "core"
            / "manifest.json"
        )

    categories = [c.strip() for c in args.categories.split(",") if c.strip()]

    run_cleanup(
        manifest_path=manifest_path,
        target_root=target_root,
        dry_run=args.dry_run,
        categories=categories,
        json_output=args.json,
    )


if __name__ == "__main__":
    main()
