"""Hermetic ``GIT_*`` environment helpers for repository-creating tests.

A Git invocation inherits its environment from the test runner.  Variables
such as ``GIT_DIR``, ``GIT_WORK_TREE`` or ``GIT_INDEX_FILE`` take precedence
over ``git -C <dir>`` discovery, so a fixture that creates a temporary
repository can silently operate on the caller's real repository (branch,
index and configuration).  Every test helper that runs ``git`` against a
fixture must build the child environment through :func:`clean_git_env` or
:func:`git_env`, and tests that need a deliberate redirect pass that single
value through ``extra`` instead of inheriting the caller's environment.
"""

import os

#: Variables that redirect Git discovery or object/index access (FIX-695).
GIT_REDIRECT_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_PREFIX",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
)

GIT_VAR_PREFIX = "GIT_"


def clean_git_env(base=None, extra=None):
    """Return a copy of *base* (default ``os.environ``) without ``GIT_*`` keys.

    Removing every ``GIT_*`` variable covers the redirect variables listed in
    :data:`GIT_REDIRECT_VARS` as well as future Git environment switches.
    Variables that an intentional test scenario needs (for example a
    temporary ``GIT_INDEX_FILE`` or ``GIT_CONFIG_COUNT=0``) are supplied via
    *extra* and applied after the inherited values are removed.
    """
    source = os.environ if base is None else base
    env = {key: value for key, value in source.items()
           if not key.upper().startswith(GIT_VAR_PREFIX)}
    if extra:
        env.update(extra)
    return env


def git_env(extra=None):
    """Return a sanitized copy of the current process environment."""
    return clean_git_env(extra=extra)


def purge_inherited_git_env(environ=None):
    """Remove inherited ``GIT_*`` entries from a live environment mapping.

    Called once when this module is imported so child processes spawned by
    tests, hooks or the code under test cannot inherit a caller's repository
    redirection.  Tests that deliberately exercise a ``GIT_*`` scenario patch
    the variable explicitly after import.
    """
    target = os.environ if environ is None else environ
    removed = []
    for key in list(target):
        if key.upper().startswith(GIT_VAR_PREFIX):
            removed.append((key, target.pop(key)))
    return removed


# Test modules import this helper directly; sanitize the test process once so
# production code and hook subprocesses launched by tests are isolated too.
purge_inherited_git_env()
