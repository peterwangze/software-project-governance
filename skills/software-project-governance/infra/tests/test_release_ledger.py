import ast
import hashlib
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


_HERE = Path(__file__).resolve().parent
INFRA = _HERE.parent
for _path in (str(_HERE), str(INFRA)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
from git_env import clean_git_env  # noqa: E402

from checks.commit import check_release_lineage
from release.context import RepositoryContext
from release.ledger import (
    default_decision_resolver, derive_effective_state, event_integrity,
    read_release_decision_projection, validate_release_ledger,
)
from release.projection import build_projection_plan, check_projections, write_projections
from release.schema_validation import validate_schema
from release.quality import probe_quality_tools
from test_projection_legacy_snapshots import isolated_projection_root


def git(root, *args):
    result = subprocess.run(
        ["git", *args], cwd=root, env=clean_git_env(),
        capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


def canonical_json_bytes(value):
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def write_manifest(path, payload):
    path.write_bytes(canonical_json_bytes(payload))


def independent_event_identities(events):
    rows = []
    for event in events:
        payload = {key: value for key, value in event.items() if key != "integrity"}
        digest = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        rows.append({"id": event["id"], "integrity": f"sha256:{digest}"})
    return rows


class TempRepoMixin:
    def init_repo(self, root):
        git(root, "init")
        git(root, "config", "user.email", "test@example.com")
        git(root, "config", "user.name", "Test")
        (root / "project").mkdir()
        (root / "project/CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
        (root / "docs").mkdir()
        (root / "docs/release.md").write_text("release\n", encoding="utf-8")
        (root / ".governance").mkdir()
        (root / ".governance/evidence-log.md").write_text("evidence\n", encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "base")
        return git(root, "rev-parse", "HEAD")

    def artifacts(self):
        return {
            "changelog": "project/CHANGELOG.md",
            "release_docs": ["docs/release.md"],
            "review_evidence": [".governance/evidence-log.md"],
        }


class ReleaseLedgerTests(unittest.TestCase, TempRepoMixin):
    def test_invalid_ledger_path_reports_the_filesystem_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            invalid = root / "bad\0directory"
            report = validate_release_ledger(RepositoryContext(root), invalid, version="0.66.0", verify_remote=False)
            self.assertIn(report.state, {"FAIL", "UNKNOWN"})
            self.assertTrue(report.issues)

    def test_manifest_facts_keep_the_git_path_of_an_in_repository_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "published.json"
            target.write_text("{}", encoding="utf-8")
            alias = root / "0.66.0.json"
            try:
                alias.symlink_to(target)
            except OSError as error:
                self.skipTest(f"symlink creation unavailable: {error}")
            result = validate_release_ledger(RepositoryContext(root), root, version="0.66.0", verify_remote=False)
            self.assertEqual(result.facts["manifests"][0]["path"], alias.name)

    def test_replacement_ledger_validator_keeps_the_public_callback_arguments(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from release.model import CheckResult
        from release_validation_cli import _render_ledger

        contexts = []

        def replacement(context, *, manifests_dir, version, remote, verify_remote):
            contexts.append((context.root, context.manifest_repository_root, manifests_dir, version, remote, verify_remote))
            return CheckResult("PASS")

        with redirect_stdout(StringIO()):
            _render_ledger(SimpleNamespace(version="0.66.0", no_remote=True),
                           host_project_root=Path("host"), plugin_root=lambda: Path("plugin"),
                           repository_context=RepositoryContext, validate_release_ledger=replacement)
        self.assertEqual(contexts, [(Path("host"), Path("plugin"), Path("plugin/skills/software-project-governance/core/releases"),
                                     "0.66.0", "origin", False)])

    def test_cli_returns_structured_results_for_unrelated_git_and_plain_hosts(self):
        from archive import _release_ledger_released_versions

        entry = INFRA / "verify_workflow.py"
        manifests_dir = INFRA.parent / "core/releases"
        released_versions = _release_ledger_released_versions()
        self.assertTrue(released_versions, "expected a published, non-withdrawn release in the bundled ledger")
        published_version = released_versions[-1]
        self.assertTrue((manifests_dir / f"{published_version}.json").is_file())
        missing_version = "99.99.99"
        self.assertFalse((manifests_dir / f"{missing_version}.json").exists())
        with tempfile.TemporaryDirectory() as tmp:
            for kind in ("git", "plain"):
                root = Path(tmp) / kind
                root.mkdir()
                if kind == "git":
                    self.init_repo(root)
                for version, expected, code in ((published_version, "BLOCKED", 3), (missing_version, "FAIL", 1)):
                    with self.subTest(host=kind, version=version):
                        run = subprocess.run(
                            [sys.executable, str(entry), "--project-root", str(root), "release-ledger",
                             "--version", version, "--no-remote"], cwd=root,
                            env=clean_git_env(), capture_output=True,
                        )
                        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
                        self.assertEqual(run.stderr, b"")
                        report = json.loads(run.stdout)
                        self.assertEqual(report["state"], expected)
                        self.assertFalse(report["pass"])
                        self.assertTrue(report["issues"])
                        self.assertEqual(Path(report["repository_root"]), root.resolve())
                        self.assertEqual(Path(report["manifests_dir"]), manifests_dir)

    def test_linked_worktree_uses_the_manifest_owners_history_for_a_custom_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, linked = Path(tmp) / "publisher", Path(tmp) / "linked"
            source.mkdir()
            self.init_repo(source)
            git(source, "worktree", "add", "--detach", str(linked))
            # Only the publishing branch contains the new manifest and its adding commit.
            releases = source / "custom-ledger"
            releases.mkdir()
            write_manifest(releases / "0.66.0.json", {
                "schema_version": 1, "version": "0.66.0", "lifecycle_state": "candidate",
                "provenance": "native", "artifacts": self.artifacts(),
                "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
                "effective_state": {"lifecycle_state": "candidate", "withdrawn": False, "amendments": []},
                "events": [],
            })
            git(source, "add", "custom-ledger")
            git(source, "commit", "-m", "candidate")
            for context in (RepositoryContext(source), RepositoryContext(linked),
                            RepositoryContext(linked, manifest_repository_root=source)):
                with self.subTest(root=context.root, manifest_owner=context.manifest_repository_root):
                    report = validate_release_ledger(context, releases, verify_remote=False)
                    self.assertEqual(report.state, "PASS", report.issues)
                    self.assertEqual(report.facts["manifests"][0]["candidate_commit"], git(source, "rev-parse", "HEAD"))
            equivalent = validate_release_ledger(RepositoryContext(linked), releases / ".." / releases.name,
                                                 version="0.66.0", verify_remote=False)
            self.assertEqual(equivalent.state, "PASS", equivalent.issues)
            self.assertEqual(equivalent.facts["manifests"][0]["path"], "custom-ledger/0.66.0.json")
            # Even a tracked vendored copy cannot borrow lineage from its consumer.
            vendor = source / "node_modules" / "plugin"
            packaged = vendor / "skills/software-project-governance/core/releases"
            packaged.mkdir(parents=True)
            (packaged / "0.66.0.json").write_bytes((releases / "0.66.0.json").read_bytes())
            git(source, "add", "node_modules")
            git(source, "commit", "-m", "vendor a release manifest")
            import_commit = git(source, "rev-parse", "HEAD")
            for context, directory in (
                (RepositoryContext(source, manifest_repository_root=vendor), packaged),
                (RepositoryContext(vendor, manifest_repository_root=vendor), packaged),
                (RepositoryContext(vendor), None),
                (RepositoryContext(vendor), packaged),
            ):
                with self.subTest(host=context.root, directory=directory, owner=context.manifest_repository_root):
                    vendored = validate_release_ledger(context, directory, version="0.66.0", verify_remote=False)
                    self.assertEqual(vendored.state, "BLOCKED", vendored.as_dict())
                    self.assertIn("not its own Git checkout", vendored.issues[0])
                    self.assertEqual(vendored.facts["manifests"], [])
                    self.assertNotIn(import_commit, json.dumps(vendored.as_dict()))
            # Explicit custom directories in nested independent repositories also retain their owner.
            separate = source / "other"
            separate.mkdir()
            self.init_repo(separate)
            (separate / "0.66.0.json").write_bytes((releases / "0.66.0.json").read_bytes())
            unrelated = validate_release_ledger(RepositoryContext(source), separate, verify_remote=False)
            self.assertEqual(unrelated.state, "BLOCKED", unrelated.as_dict())
            self.assertIn("different Git repositories", unrelated.issues[0])

    def test_installed_ledger_ownership_survives_equivalent_public_api_paths(self):
        layout = Path("skills/software-project-governance/core/releases")
        with tempfile.TemporaryDirectory() as tmp:
            consumer = Path(tmp).resolve()
            self.init_repo(consumer)
            package = consumer / "node_modules/vendor/package"
            manifests = package / layout
            manifests.mkdir(parents=True)
            entry = package / "skills/software-project-governance/infra/verify_workflow.py"
            entry.parent.mkdir()
            entry.write_text("# package entry\n", encoding="utf-8")
            for name in ("project/CHANGELOG.md", "docs/release.md", ".governance/evidence-log.md"):
                target = package / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((consumer / name).read_bytes())
            write_manifest(manifests / "0.66.0.json", {
                "schema_version": 1, "version": "0.66.0", "lifecycle_state": "candidate",
                "provenance": "native", "artifacts": self.artifacts(),
                "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
                "effective_state": {"lifecycle_state": "candidate", "withdrawn": False, "amendments": []},
                "events": [],
            })
            # A regular project directory can use the same suffix without installing the package.
            custom = consumer / "datasets" / layout
            custom.mkdir(parents=True)
            (custom / "0.66.0.json").write_bytes((manifests / "0.66.0.json").read_bytes())
            git(consumer, "add", "datasets")
            git(consumer, "commit", "-m", "record the project's own custom candidate")
            own_candidate = git(consumer, "rev-parse", "HEAD")
            git(consumer, "add", "node_modules")
            git(consumer, "commit", "-m", "import candidate into consumer")
            imported = git(consumer, "rev-parse", "HEAD")
            previous = Path.cwd()
            try:
                os.chdir(package)
                local = validate_release_ledger(RepositoryContext(consumer), custom, version="0.66.0", verify_remote=False)
                self.assertEqual(local.state, "PASS", local.as_dict())
                self.assertEqual(local.facts["manifests"][0]["candidate_commit"], own_candidate)
                wrong_owner = RepositoryContext(consumer, manifest_repository_root=consumer)
                rejected = validate_release_ledger(wrong_owner, layout, version="0.66.0", verify_remote=False)
                self.assertEqual(rejected.state, "BLOCKED", rejected.as_dict())
                self.assertEqual(rejected.facts["manifests"], [])
                for root in (package, Path("."), consumer, Path("../../..")):
                    for directory in (layout, manifests, manifests / "../releases", layout / "../releases"):
                        with self.subTest(root=root, directory=directory):
                            result = validate_release_ledger(RepositoryContext(root), directory,
                                                             version="0.66.0", verify_remote=False)
                            self.assertEqual(result.state, "BLOCKED", result.as_dict())
                            self.assertEqual(result.facts["manifests"], [])
                            self.assertNotIn(imported, json.dumps(result.as_dict()))
            finally:
                os.chdir(previous)

    def test_strict_canonical_manifest_bytes_fail_closed(self):
        from release.ledger import parse_canonical_manifest_bytes

        payload = {"schema_version": 1, "version": "0.66.1"}
        self.assertEqual(payload, parse_canonical_manifest_bytes(canonical_json_bytes(payload)))
        invalid = (
            (b'{"schema_version":1,"schema_version":1}\n', "DUPLICATE"),
            (b'{"measurement":NaN}\n', "TYPE_DRIFT"),
            (b'{ "schema_version":1 }\n', "CANONICAL_BYTES"),
            ('{"value":"e\u0301"}\n'.encode("utf-8"), "CANONICAL_BYTES"),
            (b'\xef\xbb\xbf{"schema_version":1}\n', "CANONICAL_BYTES"),
        )
        for raw, code in invalid:
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code):
                parse_canonical_manifest_bytes(raw)

    def test_public_ledger_decoder_limits_are_typed_without_partial_facts(self):
        cases = (
            (
                "oversized_integer",
                b'{"schema_version":' + b"9" * 5000 + b'}\n',
                "TYPE_DRIFT",
            ),
            (
                "decoder_recursion",
                (
                    "[" * 20000
                    + "0"
                    + "]" * 20000
                    + "\n"
                ).encode("utf-8"),
                "CANONICAL_BYTES",
            ),
        )
        for label, raw, code in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                releases = root / "releases"
                releases.mkdir()
                (releases / "0.66.1.json").write_bytes(raw)
                result = validate_release_ledger(
                    RepositoryContext(root),
                    manifests_dir=releases,
                    version="0.66.1",
                    verify_remote=False,
                )
                self.assertEqual("FAIL", result.state)
                self.assertTrue(any(code in issue for issue in result.issues), result.issues)
                manifest_result = result.facts["manifests"][0]
                self.assertEqual(
                    {"state", "pass", "issues", "path"},
                    set(manifest_result),
                )
                self.assertNotIn("event_identities", manifest_result)
                self.assertNotIn("effective_state", manifest_result)
                self.assertNotIn("withdrawn", manifest_result)

    def test_effective_state_uses_append_only_amendment_ids(self):
        manifest = {
            "lifecycle_state": "released",
            "events": [
                {
                    "id": "amend-integrity",
                    "type": "amendment",
                    "recorded_at": "2026-07-18T00:00:00Z",
                    "claims": {"corrects_event_id": "release"},
                },
                {
                    "id": "withdraw-untrusted",
                    "type": "withdrawal",
                    "recorded_at": "2026-07-18T00:00:01Z",
                    "claims": {"trust_status": "untrusted"},
                },
            ],
        }
        self.assertEqual(
            {
                "lifecycle_state": "released",
                "withdrawn": True,
                "amendments": ["amend-integrity"],
            },
            derive_effective_state(manifest),
        )

    def test_schema_requires_string_amendment_identities(self):
        schema = json.loads(
            (INFRA.parent / "core/release-ledger.schema.json").read_text(encoding="utf-8")
        )
        event = {
            "id": "amend-integrity",
            "type": "amendment",
            "recorded_at": "2026-07-18T00:00:00Z",
            "claims": {"corrects_event_id": "release"},
        }
        event["integrity"] = event_integrity(event)
        payload = {
            "schema_version": 1,
            "version": "0.66.1",
            "lifecycle_state": "candidate",
            "provenance": "native",
            "artifacts": {"changelog": "x", "release_docs": ["x"], "review_evidence": ["x"]},
            "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
            "events": [event],
            "effective_state": {
                "lifecycle_state": "candidate",
                "withdrawn": False,
                "amendments": ["amend-integrity"],
            },
        }
        self.assertEqual([], validate_schema(payload, schema))
        payload["effective_state"]["amendments"].append("amend-integrity")
        self.assertTrue(
            any("must be unique" in issue for issue in validate_schema(payload, schema))
        )

    def test_event_integrity_self_reference_is_explicitly_rejected(self):
        from release.ledger import _validate_events

        event = {
            "id": "release",
            "type": "candidate_to_released",
            "recorded_at": "2026-07-17T16:00:00Z",
            "claims": {"candidate_parent_commit": "a" * 40},
        }
        event["integrity"] = event_integrity(event)
        event["claims"]["integrity"] = event["integrity"]
        issues, _events = _validate_events([event])
        self.assertTrue(any("self-reference" in issue for issue in issues), issues)

    def test_duplicate_event_and_wrong_effective_state_fail_closed(self):
        from release.ledger import _validate_events

        event = {
            "id": "amend",
            "type": "amendment",
            "recorded_at": "2026-07-18T00:00:00Z",
            "claims": {"corrects_event_id": "release"},
        }
        event["integrity"] = event_integrity(event)
        issues, _events = _validate_events([event, event])
        self.assertTrue(any("duplicate event id" in issue for issue in issues), issues)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.init_repo(root)
            releases = root / "releases"
            releases.mkdir()
            payload = {
                "schema_version": 1,
                "version": "0.66.0",
                "lifecycle_state": "candidate",
                "provenance": "native",
                "artifacts": self.artifacts(),
                "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
                "events": [event],
                "effective_state": {
                    "lifecycle_state": "candidate",
                    "withdrawn": False,
                    "amendments": [],
                },
            }
            write_manifest(releases / "0.66.0.json", payload)
            git(root, "add", ".")
            git(root, "commit", "-m", "candidate")
            result = validate_release_ledger(
                RepositoryContext(root), manifests_dir=releases, verify_remote=False
            )
            self.assertEqual("FAIL", result.state)
            self.assertTrue(
                any("effective_state does not match" in issue for issue in result.issues),
                result.issues,
            )

    def test_product_0661_incident_is_canonical_append_only_withdrawn_untrusted(self):
        root = INFRA.parents[2]
        releases = INFRA.parent / "core/releases"
        path = releases / "0.66.1.json"
        raw = path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
        self.assertEqual(canonical_json_bytes(manifest), raw)
        self.assertEqual(
            [
                "release-0.66.1",
                "amend-0.66.1-integrity",
                "withdraw-0.66.1-untrusted",
            ],
            [event["id"] for event in manifest["events"]],
        )
        release_event = manifest["events"][0]
        self.assertEqual(
            {
                "candidate_parent_commit": "41340265252d0a878d9c22c21b2a29b37a344044",
                "integrity": "sha256:558b3804cc4e8c0014ffe1bf6589039e3d0c2385310e63383638a4bf21f255ba",
            },
            release_event["claims"],
        )
        self.assertNotEqual(release_event["claims"]["integrity"], release_event["integrity"])
        self.assertEqual(independent_event_identities(manifest["events"]), [
            {"id": event["id"], "integrity": event["integrity"]}
            for event in manifest["events"]
        ])
        self.assertEqual(
            {
                "lifecycle_state": "released",
                "withdrawn": True,
                "amendments": ["amend-0.66.1-integrity"],
            },
            manifest["effective_state"],
        )
        result = validate_release_ledger(
            RepositoryContext(root), manifests_dir=releases, version="0.66.1", verify_remote=False
        )
        # FIX-240: artifacts.review_evidence references .governance/evidence-log.md,
        # a machine-local gitignored host-governance source absent from fresh
        # checkouts; the existence-dependent PASS assertion applies only when the
        # evidence is available (initialized governance host).
        if (root / ".governance/evidence-log.md").exists():
            self.assertEqual("PASS", result.state, result.issues)
        facts = result.facts["manifests"][0]
        self.assertTrue(facts["withdrawn"])
        self.assertEqual("WITHDRAWN_UNTRUSTED", facts["trust_level"])
        self.assertFalse(facts["release_authorized"])
        # REL-063 (2026-07-25) released 0.66.2 as the compensation release. The
        # incident manifest remains canonical append-only; 0.66.2 is an independent
        # released manifest that never rewrote the 0.66.1 ledger.
        self.assertTrue((releases / "0.66.2.json").exists())
        released_0662 = json.loads((releases / "0.66.2.json").read_text(encoding="utf-8"))
        self.assertEqual("0.66.2", released_0662["version"])
        self.assertEqual("released", released_0662["effective_state"]["lifecycle_state"])
        self.assertFalse(released_0662["effective_state"]["withdrawn"])

    def test_production_path_ledger_extraction_matches_golden(self):
        from release.ledger import extract_native_event_identities

        manifest = json.loads(
            (INFRA.parent / "core/releases/0.66.1.json").read_text(encoding="utf-8")
        )
        production = extract_native_event_identities(manifest)
        golden = independent_event_identities(manifest["events"])
        self.assertEqual(golden, production)
        self.assertEqual(
            [
                "release-0.66.1",
                "amend-0.66.1-integrity",
                "withdraw-0.66.1-untrusted",
            ],
            [row["id"] for row in production],
        )
        drifted = json.loads(json.dumps(golden))
        drifted[-1]["integrity"] = "sha256:" + "0" * 64
        self.assertNotEqual(production, drifted)

    def test_runtime_schema_validation_fail_closed_matrix(self):
        schema=json.loads((INFRA.parent/"core/release-ledger.schema.json").read_text(encoding="utf-8"))
        base={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
              "artifacts":{"changelog":"x","release_docs":["x"],"review_evidence":["x"]},
              "trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},"events":[],
              "effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
        variants=[]
        item=dict(base); item.pop("version"); variants.append(item)
        item=json.loads(json.dumps(base)); item["extra"]=True; variants.append(item)
        item=json.loads(json.dumps(base)); item["version"]="not-semver"; variants.append(item)
        item=json.loads(json.dumps(base)); item["schema_version"]="1"; variants.append(item)
        item=json.loads(json.dumps(base)); item["trust"]={}; variants.append(item)
        # FIX-730: native manifests may declare a 40-hex candidate SHA directly;
        # the rejected shape is a truncated or non-hex reference.
        item=json.loads(json.dumps(base)); item["trust"]["candidate_commit"]="a"*39; variants.append(item)
        item=json.loads(json.dumps(base)); item["events"]=[{"id":"x","type":"amendment","recorded_at":"bad",
                                                           "claims":[],"integrity":"sha256:"+"0"*64}]; variants.append(item)
        for payload in variants:
            with self.subTest(payload=payload):
                self.assertTrue(validate_schema(payload,schema))

    def test_native_schema_accepts_direct_commit_sha_for_candidate_and_released(self):
        # FIX-730: DEC-673 conversion manifests write the frozen candidate SHA
        # directly; both lifecycle states already share the commitRef contract.
        schema=json.loads((INFRA.parent/"core/release-ledger.schema.json").read_text(encoding="utf-8"))
        candidate_sha="0255afddbd99dad29174970952662bf7eb33b44b"
        base={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
              "artifacts":{"changelog":"x","release_docs":["x"],"review_evidence":["x"]},
              "trust":{"candidate_commit":candidate_sha},"events":[],
              "effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
        for state in ("candidate","released"):
            for ref in (candidate_sha,{"derivation":"git_commit_adding_path"}):
                with self.subTest(state=state,ref=ref):
                    payload=json.loads(json.dumps(base))
                    payload["lifecycle_state"]=state
                    payload["effective_state"]["lifecycle_state"]=state
                    payload["trust"]["candidate_commit"]=ref
                    self.assertEqual([],validate_schema(payload,schema))

    def test_native_schema_rejects_invalid_candidate_commit_values(self):
        schema=json.loads((INFRA.parent/"core/release-ledger.schema.json").read_text(encoding="utf-8"))
        base={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
              "artifacts":{"changelog":"x","release_docs":["x"],"review_evidence":["x"]},
              "trust":{"candidate_commit":"a"*40},"events":[],
              "effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
        invalid=(
            ("short sha","a"*39),
            ("non-hex string","g"*40),
            ("uppercase hex","A"*40),
            ("padded commit"," "+"a"*40),
            ("unknown derivation",{"derivation":"git_commit_last"}),
            ("unknown object",{"commit":"a"*40}),
            ("derived object with extra key",{"derivation":"git_commit_adding_path","commit":"a"*40}),
            ("integer",123),
            ("null",None),
        )
        for label,ref in invalid:
            with self.subTest(label=label):
                payload=json.loads(json.dumps(base))
                payload["trust"]["candidate_commit"]=ref
                self.assertTrue(validate_schema(payload,schema))
        missing=json.loads(json.dumps(base))
        missing["trust"]={}
        self.assertTrue(validate_schema(missing,schema))
        # The historical_backfill branch is unchanged: a direct candidate SHA
        # cannot replace its required original/backfill provenance fields.
        historical=json.loads(json.dumps(base))
        historical["provenance"]="historical_backfill"
        historical["lifecycle_state"]="released"
        historical["effective_state"]["lifecycle_state"]="released"
        self.assertTrue(validate_schema(historical,schema))

    def test_rfc3339_rejects_date_only_naive_and_space_separated_values(self):
        schema=json.loads((INFRA.parent/"core/release-ledger.schema.json").read_text(encoding="utf-8"))
        for value in ("2026-07-11", "2026-07-11T12:00:00", "2026-07-11 12:00:00Z"):
            payload={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                     "artifacts":{"changelog":"x","release_docs":["x"],"review_evidence":["x"]},
                     "trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                     "events":[{"id":"x","type":"amendment","recorded_at":value,"claims":{},"integrity":"sha256:"+"0"*64}],
                     "effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
            with self.subTest(value=value):
                self.assertTrue(any("date-time" in issue for issue in validate_schema(payload,schema)))
    def test_historical_manifest_is_historical_only_and_git_derived(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            original = self.init_repo(root)
            releases = root / "skills/software-project-governance/core/releases"
            releases.mkdir(parents=True)
            payload = {
                "schema_version": 1,
                "version": "0.62.0",
                "lifecycle_state": "released",
                "provenance": "historical_backfill",
                "artifacts": self.artifacts(),
                "trust": {
                    "original_release_commit": original,
                    "backfill_commit": {"derivation": "git_commit_adding_path"},
                    "document_contemporaneity": "contemporaneous",
                    "tag_disposition": "missing_requires_decision",
                    "tag_decision": None,
                },
                "events": [],
                "effective_state": {"lifecycle_state": "released", "withdrawn": False, "amendments": []},
            }
            write_manifest(releases / "0.62.0.json", payload)
            git(root, "add", ".")
            git(root, "commit", "-m", "backfill")
            result = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(result.state, "PASS", result.issues)
            self.assertEqual(result.facts["manifests"][0]["trust_level"], "HISTORICAL_ONLY")
            git(root, "rm", "docs/release.md")
            git(root, "commit", "-m", "archive report")
            # Reusing the path after release cannot alter its original adding commit.
            (root / "docs").mkdir(exist_ok=True)
            (root / "docs/release.md").write_text("later report", encoding="utf-8")
            git(root, "add", "docs/release.md")
            git(root, "commit", "-m", "reuse the path for later work")
            archived = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(archived.state, "PASS", archived.issues)

    def test_historical_missing_tag_requires_disposition(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            original = self.init_repo(root)
            releases = root / "releases"
            releases.mkdir()
            payload = {
                "schema_version": 1, "version": "0.62.0", "lifecycle_state": "released",
                "provenance": "historical_backfill", "artifacts": self.artifacts(),
                "trust": {"original_release_commit": original, "backfill_commit": {"derivation": "git_commit_adding_path"},
                          "document_contemporaneity": "backfilled_after_release"},
                "events": [], "effective_state": {"lifecycle_state": "released", "withdrawn": False, "amendments": []},
            }
            write_manifest(releases / "0.62.0.json", payload)
            git(root, "add", "."); git(root, "commit", "-m", "backfill")
            result = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(result.state, "FAIL")
            self.assertTrue(any("tag_disposition" in issue for issue in result.issues))

    def test_historical_authorized_tag_requires_real_decision_mapping(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); original=self.init_repo(root); git(root,"tag","v0.62.0",original)
            releases=root/"releases"; releases.mkdir()
            payload={"schema_version":1,"version":"0.62.0","lifecycle_state":"released","provenance":"historical_backfill",
                     "artifacts":self.artifacts(),"trust":{"original_release_commit":original,
                     "backfill_commit":{"derivation":"git_commit_adding_path"},"document_contemporaneity":"contemporaneous",
                     "tag_disposition":"created_by_decision","tag_decision":"DEC-999"},"events":[],
                     "effective_state":{"lifecycle_state":"released","withdrawn":False,"amendments":[]}}
            write_manifest(releases / "0.62.0.json", payload)
            git(root,"add","."); git(root,"commit","-m","backfill")
            rejected=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,verify_remote=False)
            self.assertEqual(rejected.state,"FAIL")
            self.assertTrue(any("does not prove" in issue for issue in rejected.issues))
            payload["trust"]["tag_decision"]="DEC-123"
            write_manifest(releases / "0.62.0.json", payload)
            decision_log=root/".governance/decision-log.md"
            valid_record={"decision_id":"DEC-123","action":"approved","version":"0.62.0","commit":original,
                          "tag":"v0.62.0","status":"approved"}
            invalid_lines=[
                "HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(valid_record)+" trailing prose",
                "\n".join(["HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(valid_record)]*2),
                "HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps({**valid_record,"status":"rejected"}),
                "HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps({**valid_record,"extra":"unknown"}),
            ]
            for line in invalid_lines:
                decision_log.write_text(line+"\n",encoding="utf-8")
                negated=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,verify_remote=False)
                self.assertEqual(negated.state,"FAIL",line)
            decision_log.write_text(
                "HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(valid_record)+"\n",encoding="utf-8")
            accepted=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,verify_remote=False)
            self.assertEqual(accepted.state,"PASS",accepted.issues)

    def test_single_decision_authorizes_multiple_versions(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); original=self.init_repo(root)
            releases=root/"releases"; releases.mkdir()
            versions=["0.63.0","0.63.1","0.63.2","0.63.3","0.63.4","0.64.0","0.64.1","0.65.0"]
            records=[]
            for version in versions:
                git(root,"tag","v"+version,original)
                records.append({"decision_id":"DEC-136","action":"approved","version":version,
                                "commit":original,"tag":"v"+version,"status":"approved"})
                payload={"schema_version":1,"version":version,"lifecycle_state":"released",
                         "provenance":"historical_backfill","artifacts":self.artifacts(),
                         "trust":{"original_release_commit":original,
                                  "backfill_commit":{"derivation":"git_commit_adding_path"},
                                  "document_contemporaneity":"contemporaneous",
                                  "tag_disposition":"created_by_decision","tag_decision":"DEC-136"},
                         "events":[],
                         "effective_state":{"lifecycle_state":"released","withdrawn":False,"amendments":[]}}
                write_manifest(releases / (version+".json"), payload)
            git(root,"add","."); git(root,"commit","-m","backfill")
            decision_log=root/".governance/decision-log.md"
            decision_log.write_text(
                "\n".join("HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(record) for record in records)+"\n",
                encoding="utf-8")
            for version in versions:
                with self.subTest(version=version):
                    result=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,
                                                   version=version,verify_remote=False)
                    self.assertEqual(result.state,"PASS",result.issues)
            # A duplicate record for one version must not poison other versions.
            decision_log.write_text(
                "\n".join("HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(record) for record in records)
                +"\nHISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(records[0])+"\n",
                encoding="utf-8")
            duplicated=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,
                                               version="0.63.0",verify_remote=False)
            self.assertEqual(duplicated.state,"FAIL",duplicated.issues)
            unaffected=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,
                                               version="0.64.0",verify_remote=False)
            self.assertEqual(unaffected.state,"PASS",unaffected.issues)

    def test_duplicate_record_same_triple_still_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); original=self.init_repo(root)
            git(root,"tag","v0.63.0",original)
            releases=root/"releases"; releases.mkdir()
            payload={"schema_version":1,"version":"0.63.0","lifecycle_state":"released",
                     "provenance":"historical_backfill","artifacts":self.artifacts(),
                     "trust":{"original_release_commit":original,
                              "backfill_commit":{"derivation":"git_commit_adding_path"},
                              "document_contemporaneity":"contemporaneous",
                              "tag_disposition":"created_by_decision","tag_decision":"DEC-136"},
                     "events":[],
                     "effective_state":{"lifecycle_state":"released","withdrawn":False,"amendments":[]}}
            write_manifest(releases/"0.63.0.json", payload)
            git(root,"add","."); git(root,"commit","-m","backfill")
            record={"decision_id":"DEC-136","action":"approved","version":"0.63.0",
                    "commit":original,"tag":"v0.63.0","status":"approved"}
            decision_log=root/".governance/decision-log.md"
            decision_log.write_text(
                "\n".join(["HISTORICAL_TAG_AUTHORIZATION_JSON: "+json.dumps(record)]*2)+"\n",
                encoding="utf-8")
            result=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,
                                           version="0.63.0",verify_remote=False)
            self.assertEqual(result.state,"FAIL")
            self.assertTrue(any("does not prove" in issue for issue in result.issues))

    def test_missing_requires_decision_rejects_non_null_decision(self):
        schema=json.loads((INFRA.parent/"core/release-ledger.schema.json").read_text(encoding="utf-8"))
        payload={"schema_version":1,"version":"0.62.0","lifecycle_state":"released","provenance":"historical_backfill",
                 "artifacts":{"changelog":"x","release_docs":["x"],"review_evidence":["x"]},
                 "trust":{"original_release_commit":"a"*40,"backfill_commit":"b"*40,
                          "document_contemporaneity":"contemporaneous","tag_disposition":"missing_requires_decision",
                          "tag_decision":"DEC-999"},"events":[],
                 "effective_state":{"lifecycle_state":"released","withdrawn":False,"amendments":[]}}
        self.assertTrue(validate_schema(payload,schema))

    def test_native_candidate_and_unique_release_transition_with_bare_origin(self):
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            root = parent / "work"; root.mkdir()
            bare = parent / "origin.git"
            git(parent, "init", "--bare", str(bare))
            self.init_repo(root)
            git(root, "remote", "add", "origin", str(bare))
            releases = root / "skills/software-project-governance/core/releases"
            releases.mkdir(parents=True)
            manifest = releases / "0.66.0.json"
            candidate = {
                "schema_version": 1, "version": "0.66.0", "lifecycle_state": "candidate", "provenance": "native",
                "artifacts": self.artifacts(), "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
                "events": [], "effective_state": {"lifecycle_state": "candidate", "withdrawn": False, "amendments": []},
            }
            candidate["artifacts"]["release_docs"] = ["./docs/release.md"]
            write_manifest(manifest, candidate)
            git(root, "add", "."); git(root, "commit", "-m", "candidate")
            candidate_commit = git(root, "rev-parse", "HEAD")
            candidate_result = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(candidate_result.state, "PASS", candidate_result.issues)

            event = {"id": "release-0.66.0", "type": "candidate_to_released", "recorded_at": "2026-07-11T12:00:00Z",
                     "claims": {"candidate_parent": candidate_commit}}
            event["integrity"] = event_integrity(event)
            candidate["lifecycle_state"] = "released"
            candidate["events"] = [event]
            candidate["effective_state"]["lifecycle_state"] = "released"
            write_manifest(manifest, candidate)
            git(root, "add", "."); git(root, "commit", "-m", "release")
            release_commit = git(root, "rev-parse", "HEAD")
            git(root, "tag", "-a", "v0.66.0", "-m", "release")
            git(root, "push", "origin", "HEAD:refs/heads/main", "refs/tags/v0.66.0")
            released = validate_release_ledger(RepositoryContext(root), manifests_dir=releases)
            self.assertEqual(released.state, "PASS", released.issues)
            self.assertEqual(released.facts["manifests"][0]["release_commit"], release_commit)

            git(root, "rm", "docs/release.md")
            git(root, "commit", "-m", "archive completed release")
            archived = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(archived.state, "PASS", archived.issues)
            # A later worktree file cannot supply a document missing from the release.
            (root / "docs").mkdir(exist_ok=True)
            (root / "docs/later.md").write_text("later", encoding="utf-8")
            candidate["artifacts"]["release_docs"] = ["docs/later.md"]
            write_manifest(manifest, candidate)
            invalid = validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(invalid.state, "FAIL", invalid.issues)
            self.assertIn(f"release document missing at {release_commit}: docs/later.md", " ".join(invalid.issues))

    def test_release_transition_accepts_direct_candidate_commit_ref(self):
        # FIX-730: the conversion commit writes the frozen candidate SHA into
        # trust.candidate_commit instead of deriving it from the adding commit.
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.init_repo(root)
            releases=root/"releases"; releases.mkdir()
            manifest=releases/"0.66.0.json"
            candidate={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                       "artifacts":self.artifacts(),"trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                       "events":[],"effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
            write_manifest(manifest,candidate)
            git(root,"add","."); git(root,"commit","-m","candidate")
            candidate_commit=git(root,"rev-parse","HEAD")
            candidate_result=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,
                                                     verify_remote=False)
            self.assertEqual(candidate_result.state,"PASS",candidate_result.issues)

            event={"id":"release-0.66.0","type":"candidate_to_released",
                   "recorded_at":"2026-07-11T12:00:00Z","claims":{"candidate_parent":candidate_commit}}
            event["integrity"]=event_integrity(event)
            released=json.loads(json.dumps(candidate))
            released["lifecycle_state"]="released"
            released["events"]=[event]
            released["effective_state"]["lifecycle_state"]="released"
            released["trust"]["candidate_commit"]=candidate_commit
            write_manifest(manifest,released)
            git(root,"add","."); git(root,"commit","-m","release")
            release_commit=git(root,"rev-parse","HEAD")
            result=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,verify_remote=False)
            self.assertEqual(result.state,"PASS",result.issues)
            facts=result.facts["manifests"][0]
            self.assertEqual(facts["candidate_commit"],candidate_commit)
            self.assertEqual(facts["release_commit"],release_commit)

    def test_release_transition_rejects_mismatched_direct_candidate_commit_ref(self):
        for scenario in ("wrong_declared_commit","intermediate_parent"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as td:
                root=Path(td); base_commit=self.init_repo(root)
                releases=root/"releases"; releases.mkdir()
                manifest=releases/"0.66.0.json"
                candidate={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                           "artifacts":self.artifacts(),"trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                           "events":[],"effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
                write_manifest(manifest,candidate)
                git(root,"add","."); git(root,"commit","-m","candidate")
                candidate_commit=git(root,"rev-parse","HEAD")
                event={"id":"release-0.66.0","type":"candidate_to_released",
                       "recorded_at":"2026-07-11T12:00:00Z","claims":{"candidate_parent":candidate_commit}}
                event["integrity"]=event_integrity(event)
                released=json.loads(json.dumps(candidate))
                released["lifecycle_state"]="released"
                released["events"]=[event]
                released["effective_state"]["lifecycle_state"]="released"
                released["trust"]["candidate_commit"]=(
                    base_commit if scenario=="wrong_declared_commit" else candidate_commit)
                if scenario=="intermediate_parent":
                    (root/"intermediate").write_text("x",encoding="utf-8")
                    git(root,"add","."); git(root,"commit","-m","intermediate")
                write_manifest(manifest,released)
                git(root,"add","."); git(root,"commit","-m","release")
                result=validate_release_ledger(RepositoryContext(root),manifests_dir=releases,verify_remote=False)
                self.assertEqual(result.state,"FAIL",result.as_dict())
                self.assertIn("release transition parent must equal the committed candidate commit",
                              " ".join(result.issues))

    def test_invalid_artifact_paths_fail_before_git_or_filesystem_lookup(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            releases = root / "releases"
            releases.mkdir()
            for state in ("candidate", "released"):
                for key, path in (("release_docs", "docs/bad\x00.md"),
                                  ("review_evidence", "../outside.md"),
                                  ("changelog", "C:/outside.md")):
                    with self.subTest(state=state, key=key):
                        artifacts = self.artifacts()
                        artifacts[key] = path if key == "changelog" else [path]
                        write_manifest(releases / "0.66.0.json", {
                            "schema_version": 1, "version": "0.66.0", "lifecycle_state": state,
                            "provenance": "native", "artifacts": artifacts, "events": [],
                            "trust": {"candidate_commit": {"derivation": "git_commit_adding_path"}},
                            "effective_state": {"lifecycle_state": state, "withdrawn": False, "amendments": []},
                        })
                        result = validate_release_ledger(RepositoryContext(root), manifests_dir=releases,
                                                         verify_remote=False)
                        self.assertEqual(result.state, "FAIL")
                        self.assertIn(f"artifacts.{key} requires a valid repository-relative path",
                                      " ".join(result.issues))

    def test_release_transition_rejects_non_candidate_parent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); self.init_repo(root)
            releases = root / "releases"; releases.mkdir()
            manifest = releases / "0.66.0.json"
            candidate = {"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                         "artifacts":self.artifacts(),"trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                         "events":[],"effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
            write_manifest(manifest, candidate)
            git(root,"add","."); git(root,"commit","-m","candidate")
            (root / "intermediate").write_text("x", encoding="utf-8")
            git(root,"add","."); git(root,"commit","-m","intermediate")
            event={"id":"r","type":"candidate_to_released","recorded_at":"2026-07-11T12:00:00Z","claims":{}}
            event["integrity"]=event_integrity(event)
            candidate["lifecycle_state"]="released"; candidate["events"]=[event]; candidate["effective_state"]["lifecycle_state"]="released"
            write_manifest(manifest, candidate)
            git(root,"add","."); git(root,"commit","-m","release")
            result=validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(result.state,"FAIL")
            self.assertTrue(any("parent" in issue for issue in result.issues))

    def test_event_integrity_and_order_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.init_repo(root); releases=root/"releases"; releases.mkdir()
            events=[]
            for event_id in ("b", "a"):
                event={"id":event_id,"type":"amendment","recorded_at":"2026-07-11T12:00:00Z","claims":{"id":event_id}}
                event["integrity"]=event_integrity(event); events.append(event)
            payload={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                     "artifacts":self.artifacts(),"trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                     "events":events,"effective_state":{"lifecycle_state":"candidate","withdrawn":False,
                                                        "amendments":["b","a"]}}
            write_manifest(releases / "0.66.0.json", payload)
            git(root,"add","."); git(root,"commit","-m","candidate")
            result=validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(result.state,"FAIL")
            self.assertTrue(any("stable" in issue for issue in result.issues))
            payload["events"][0]["claims"]={"tampered":True}
            write_manifest(releases / "0.66.0.json", payload)
            result=validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertTrue(any("integrity hash mismatch" in issue for issue in result.issues))

    def test_shallow_missing_candidate_history_is_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            parent=Path(td); source=parent/"source"; source.mkdir(); self.init_repo(source)
            releases=source/"releases"; releases.mkdir()
            manifest=releases/"0.66.0.json"
            candidate={"schema_version":1,"version":"0.66.0","lifecycle_state":"candidate","provenance":"native",
                       "artifacts":self.artifacts(),"trust":{"candidate_commit":{"derivation":"git_commit_adding_path"}},
                       "events":[],"effective_state":{"lifecycle_state":"candidate","withdrawn":False,"amendments":[]}}
            write_manifest(manifest, candidate)
            git(source,"add","."); git(source,"commit","-m","candidate"); candidate_commit=git(source,"rev-parse","HEAD")
            event={"id":"r","type":"candidate_to_released","recorded_at":"2026-07-11T12:00:00Z","claims":{}}
            event["integrity"]=event_integrity(event)
            candidate["lifecycle_state"]="released"; candidate["events"]=[event]; candidate["effective_state"]["lifecycle_state"]="released"
            write_manifest(manifest, candidate)
            git(source,"add","."); git(source,"commit","-m","release")
            shallow=parent/"shallow"
            git(parent,"clone","--depth","1",source.as_uri(),str(shallow))
            result=validate_release_ledger(RepositoryContext(shallow), manifests_dir=shallow/"releases", verify_remote=False)
            self.assertEqual(result.state,"UNKNOWN",result.issues)

    def test_unknown_schema_major_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.init_repo(root); releases=root/"releases"; releases.mkdir()
            (releases/"0.66.0.json").write_text(json.dumps({"schema_version":2,"version":"0.66.0"}),encoding="utf-8")
            result=validate_release_ledger(RepositoryContext(root), manifests_dir=releases, verify_remote=False)
            self.assertEqual(result.state,"BLOCKED")

    def test_legacy_lineage_candidate_compatibility(self):
        result = check_release_lineage("0.65.3", mode="candidate")
        self.assertTrue(result["pass"])
        self.assertEqual(result["state"], "PASS")

    def test_remote_identity_is_blocked_without_echoing_secret(self):
        result = check_release_lineage("0.65.3", mode="released", release_commit="HEAD", remote="https://u:p@example/x")
        self.assertEqual(result["state"], "BLOCKED")
        self.assertNotIn("u:p", json.dumps(result))


class ProjectionTests(unittest.TestCase):
    def fixture(self, root):
        (root / "skills/software-project-governance").mkdir(parents=True)
        (root / "skills/software-project-governance/core").mkdir()
        (root / "skills/software-project-governance/SKILL.md").write_text("---\nversion: 1.2.3\n---\nbody\n", encoding="utf-8")
        (root / "target.json").write_text('{"version":"0.0.0"}\n', encoding="utf-8")
        (root / "target.txt").write_text("version=0.0.0\n", encoding="utf-8")
        (root / "source.bin").write_bytes(b"source\n")
        (root / "target.bin").write_bytes(b"old\n")
        (root / "inventory.py").write_text(
            "REQUIRED_SNIPPETS = {'x': ['required-marker']}\nPROJECTION_SYNC_PATTERNS = ('mirror-pattern',)\n",
            encoding="utf-8")
        contract={"projection_ids":["json","text","zcode-plugin"],
                  "projection_kinds":["byte_copy","structured_json","transformed_text"],
                  "validation_inventories":[
                      {"id":"required-snippets","source":"inventory.py","symbol":"REQUIRED_SNIPPETS",
                       "value_type":"dict","min_entries":1,"required_members":["required-marker"]},
                      {"id":"fixture-mirror-patterns","source":"inventory.py","symbol":"PROJECTION_SYNC_PATTERNS",
                       "value_type":"sequence","min_entries":1,"member_match":"exact",
                       "required_members":["mirror-pattern"]}]}
        (root/"skills/software-project-governance/core/manifest.json").write_text(
            json.dumps({"release_projection_contract":contract}),encoding="utf-8")
        config = {"schema_version":1,"authority":{"kind":"skill_frontmatter_version","path":"skills/software-project-governance/SKILL.md"},
                  "validation_inventories":[{"id":"required-snippets","source":"inventory.py","symbol":"REQUIRED_SNIPPETS"},
                                            {"id":"fixture-mirror-patterns","source":"inventory.py","symbol":"PROJECTION_SYNC_PATTERNS"}],
                  "projections":[
                      {"id":"json","kind":"structured_json","target":"target.json","pointer":"/version"},
                      {"id":"text","kind":"transformed_text","target":"target.txt","pattern":"version=[0-9.]+","replacement":"version={version}","count":1},
                      {"id":"zcode-plugin","kind":"byte_copy","source":"source.bin","target":"target.bin"}]}
        (root / "config.json").write_text(json.dumps(config), encoding="utf-8")

    def test_check_then_write_is_deterministic(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            self.assertEqual(check_projections(root, root/"config.json").state,"FAIL")
            result=write_projections(root, root/"config.json")
            self.assertEqual(result.state,"PASS",result.issues)
            self.assertEqual(check_projections(root, root/"config.json").state,"PASS")
            self.assertEqual(write_projections(root, root/"config.json").facts["written"],0)

    def test_crlf_semantic_match_is_noop_without_journal_or_mtime_change(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            first=write_projections(root,root/"config.json")
            self.assertEqual(first.state,"PASS",first.issues)
            for relative in ("target.json","target.txt"):
                path=root/relative
                path.write_bytes(path.read_bytes().replace(b"\n",b"\r\n"))
            before={relative:((root/relative).read_bytes(),(root/relative).stat().st_mtime_ns)
                    for relative in ("target.json","target.txt","target.bin")}
            self.assertEqual(check_projections(root,root/"config.json").state,"PASS")
            result=write_projections(root,root/"config.json")
            self.assertEqual(result.state,"PASS",result.issues)
            self.assertEqual(result.facts["written"],0)
            after={relative:((root/relative).read_bytes(),(root/relative).stat().st_mtime_ns)
                   for relative in before}
            self.assertEqual(after,before)
            self.assertEqual(list(root.glob("spg-projection-*")),[])

    def test_byte_copy_crlf_difference_requires_exact_rewrite(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            self.assertEqual(write_projections(root,root/"config.json").state,"PASS")
            (root/"source.bin").write_bytes(b"source\n")
            (root/"target.bin").write_bytes(b"source\r\n")

            checked=check_projections(root,root/"config.json")
            self.assertEqual(checked.state,"FAIL")
            self.assertEqual(checked.issues,["projection drift: target.bin"])

            written=write_projections(root,root/"config.json")
            self.assertEqual(written.state,"PASS",written.issues)
            self.assertEqual(written.facts["written"],1)
            self.assertEqual((root/"target.bin").read_bytes(),b"source\n")

    def test_real_projection_plan_check_then_write_is_raw_noop(self):
        # Exercise the real registry on disposable, explicitly synthetic mirrors.
        # Never write/recover the developer's ignored e2e installation.
        fixture=isolated_projection_root(INFRA.parents[2])
        root=fixture.__enter__()
        self.addCleanup(fixture.__exit__,None,None,None)
        version,plan=build_projection_plan(root)
        snapshots={write.relative_path:((root/write.relative_path).read_bytes(),
                                        (root/write.relative_path).stat().st_mtime_ns)
                   for write in plan}
        try:
            self.assertEqual(check_projections(root).state,"PASS")
            result=write_projections(root)
            self.assertEqual(result.state,"PASS",result.issues)
            self.assertEqual(result.facts["written"],0)
            observed={relative:((root/relative).read_bytes(),(root/relative).stat().st_mtime_ns)
                      for relative in snapshots}
            self.assertEqual(observed,snapshots)
        finally:
            for relative,(content,mtime_ns) in snapshots.items():
                path=root/relative
                if path.read_bytes()!=content:
                    path.write_bytes(content)
                os.utime(path,ns=(path.stat().st_atime_ns,mtime_ns))

    def test_write_rolls_back_every_target_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            before={p.name:p.read_bytes() for p in (root/"target.json",root/"target.txt",root/"target.bin")}
            calls={"count":0,"failed":False}
            def flaky(source,target):
                calls["count"]+=1
                if calls["count"]==2 and not calls["failed"]:
                    calls["failed"]=True
                    raise OSError("boom")
                os.replace(source,target)
            result=write_projections(root,root/"config.json",replace=flaky)
            self.assertEqual(result.state,"FAIL",result.issues)
            after={p.name:p.read_bytes() for p in (root/"target.json",root/"target.txt",root/"target.bin")}
            self.assertEqual(after,before)

    def test_incomplete_rollback_preserves_executable_recovery_materials(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            calls={"count":0}
            def broken(source,target):
                calls["count"]+=1
                if calls["count"] >= 2:
                    raise OSError("apply and rollback failure")
                os.replace(source,target)
            result=write_projections(root,root/"config.json",replace=broken)
            self.assertEqual(result.state,"BLOCKED",result.issues)
            journal_dir=Path(result.facts["rollback_journal"])
            self.assertTrue((journal_dir/"journal.json").is_file())
            journal=json.loads((journal_dir/"journal.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(journal["entries"]),3)
            for index, entry in enumerate(journal["entries"]):
                self.assertTrue((journal_dir/entry["backup"]).is_file())
                self.assertTrue((journal_dir/f"{index}.staged").is_file())

    def test_path_traversal_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            config=json.loads((root/"config.json").read_text())
            config["projections"][0]["target"]="../outside.json"
            (root/"config.json").write_text(json.dumps(config),encoding="utf-8")
            self.assertEqual(check_projections(root,root/"config.json").state,"BLOCKED")


    def test_conflicting_target_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            config=json.loads((root/"config.json").read_text())
            config["projections"].append(dict(config["projections"][0]))
            (root/"config.json").write_text(json.dumps(config),encoding="utf-8")
            self.assertEqual(check_projections(root,root/"config.json").state,"BLOCKED")

    def test_missing_required_projection_id_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            config=json.loads((root/"config.json").read_text())
            config["projections"]=[item for item in config["projections"] if item["id"] != "zcode-plugin"]
            (root/"config.json").write_text(json.dumps(config),encoding="utf-8")
            result=check_projections(root,root/"config.json")
            self.assertEqual(result.state,"BLOCKED")
            self.assertTrue(any("projection ID contract mismatch" in issue for issue in result.issues))

    def test_empty_or_missing_inventory_content_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            (root/"inventory.py").write_text(
                "REQUIRED_SNIPPETS = {}\nPROJECTION_SYNC_PATTERNS = ()\n",encoding="utf-8")
            result=check_projections(root,root/"config.json")
            self.assertEqual(result.state,"BLOCKED")
            self.assertTrue(any("requires at least" in issue for issue in result.issues))

    def test_bad_pointer_regex_count_and_type_are_blocked_without_traceback(self):
        mutations = [
            lambda c: c["projections"][0].update(pointer="/missing"),
            lambda c: c["projections"][1].update(pattern="["),
            lambda c: c["projections"][1].update(count="bad"),
            lambda c: c["projections"][0].update(pointer=42),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as td:
                root=Path(td); self.fixture(root)
                config=json.loads((root/"config.json").read_text()); mutate(config)
                (root/"config.json").write_text(json.dumps(config),encoding="utf-8")
                result=check_projections(root,root/"config.json")
                self.assertEqual(result.state,"BLOCKED",result.issues)

    def test_symlink_target_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            target=root/"target.json"
            original_is_symlink=Path.is_symlink

            def injected_is_symlink(path):
                if path == target:
                    return True
                return original_is_symlink(path)

            with mock.patch.object(Path,"is_symlink",autospec=True,side_effect=injected_is_symlink):
                self.assertEqual(check_projections(root,root/"config.json").state,"BLOCKED")

    def test_symlink_parent_fact_blocks_build_check_and_write_portably(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); self.fixture(root)
            nested=root/"nested"; nested.mkdir()
            (nested/"target.json").write_text('{"version":"0.0.0"}\n',encoding="utf-8")
            config=json.loads((root/"config.json").read_text(encoding="utf-8"))
            config["projections"][0]["target"]="nested/target.json"
            (root/"config.json").write_text(json.dumps(config),encoding="utf-8")
            original_is_symlink=Path.is_symlink

            def injected_is_symlink(path):
                if path == nested:
                    return True
                return original_is_symlink(path)

            with mock.patch.object(Path,"is_symlink",autospec=True,side_effect=injected_is_symlink):
                with self.assertRaisesRegex(ValueError,"traverses symlink"):
                    build_projection_plan(root,root/"config.json")
                self.assertEqual(check_projections(root,root/"config.json").state,"BLOCKED")
                self.assertEqual(write_projections(root,root/"config.json").state,"BLOCKED")


class ReleaseModuleBoundaryTests(unittest.TestCase):
    def test_release_modules_do_not_import_or_reexport_verify_workflow(self):
        paths=sorted((INFRA/"release").glob("*.py"))+[
            INFRA/"checks/commit.py",
            INFRA/"checks/version.py",
            INFRA/"checks/projection.py",
        ]
        violations=[]
        for path in paths:
            tree=ast.parse(path.read_text(encoding="utf-8"),filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node,ast.Import):
                    for alias in node.names:
                        if alias.name=="verify_workflow" or alias.name.endswith(".verify_workflow"):
                            violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
                        if alias.asname=="verify_workflow":
                            violations.append(f"{path.name}:{node.lineno}: re-export alias {alias.asname}")
                elif isinstance(node,ast.ImportFrom):
                    module=node.module or ""
                    if module=="verify_workflow" or module.endswith(".verify_workflow"):
                        violations.append(f"{path.name}:{node.lineno}: from {module} import")
                    for alias in node.names:
                        if alias.name=="verify_workflow" or alias.asname=="verify_workflow":
                            violations.append(
                                f"{path.name}:{node.lineno}: re-export alias {alias.asname or alias.name}"
                            )
        self.assertEqual(violations,[])


class ReleaseDecisionProjectionTests(unittest.TestCase):
    def setUp(self):
        import decision_repository as repository

        workdir = tempfile.TemporaryDirectory()
        self.addCleanup(workdir.cleanup)
        self.root = Path(workdir.name)
        self.gov = self.root / ".governance"
        self.gov.mkdir()
        self.repository = repository
        self.md = self.gov / repository.MD_FILE_NAME
        self.store = self.gov / repository.JSON_STORE_FILE
        self.resolve = default_decision_resolver(RepositoryContext(self.root))
        self.commit = "a" * 40
        self.authorization = {
            "decision_id": "DEC-123", "action": "approved", "version": "0.80.0",
            "commit": self.commit, "tag": "v0.80.0", "status": "approved",
        }
        self.line = "HISTORICAL_TAG_AUTHORIZATION_JSON: " + json.dumps(self.authorization) + "\n"
        self.md.write_text("# Decisions\n", encoding="utf-8")

    def _activate(self, *, authorized=False):
        repository = self.repository
        if authorized:
            self.md.write_text(self.line, encoding="utf-8")
        store = repository.build_store_from_document(
            repository.classify_md_document(self.md.read_text(encoding="utf-8")),
        )
        repository.write_authority_transition(
            self.gov, from_state=repository.STATE_MD_ACTIVE,
            to_state=repository.STATE_CUTOVER_FROZEN, expected_epoch=0,
        )
        self.store.write_text(json.dumps(store), encoding="utf-8")
        repository.write_authority_transition(
            self.gov, from_state=repository.STATE_CUTOVER_FROZEN,
            to_state=repository.STATE_JSON_ACTIVE, expected_epoch=1,
        )
        repository.project_store_to_markdown(self.gov, reason="release test fixture")

    def _authorized(self):
        return self.resolve("DEC-123", "0.80.0", self.commit)

    def test_markdown_authority_accepts_existing_cold_mapping(self):
        self._cold_authorization()
        self.assertTrue(self._authorized())
        self.md.write_text(self.line, encoding="utf-8")
        self.assertFalse(self._authorized())  # hot/cold collision remains ambiguous

    def _cold_authorization(self):
        archive = self.gov / "archive/decisions"
        archive.mkdir(parents=True)
        cold = archive / "earlier.md"
        cold.write_text(self.line, encoding="utf-8")
        return cold

    def _rewrite_projection(self, text):
        self.md.write_text(text, encoding="utf-8")
        store = self.repository.build_store_from_document(
            self.repository.classify_md_document(text))
        self.store.write_text(json.dumps(store), encoding="utf-8")
        self.repository.project_store_to_markdown(
            self.gov, reason="duplicate identity fixture")
        # Review R18 N-3: the negative resolver assertions below must be
        # self-proving — pin that the rewritten projection itself verifies as
        # fresh, so they cannot pass merely because the projection is broken.
        projection, _markdown = read_release_decision_projection(self.gov)
        self.assertEqual("fresh", projection["status"], projection)

    def test_resolver_rejects_a_contradictory_duplicate_identity(self):
        # G-12 (addendum supplement 9): identity = decision id + version +
        # commit; one approving row plus a contradictory row under the same
        # identity must refuse (DEC-639/DEC-640/P11).  Counting only the
        # approving rows would let it through.
        self._activate(authorized=True)
        self.assertTrue(self._authorized())
        twin = {**self.authorization, "action": "rejected"}
        twin_line = "HISTORICAL_TAG_AUTHORIZATION_JSON: " + json.dumps(twin)
        self._rewrite_projection(self.line + twin_line + "\n")
        self.assertFalse(self._authorized())

    def test_resolver_rejects_two_identical_rows_under_one_identity(self):
        # G-12: the identity row count must be exactly one — two identical
        # approving rows are ambiguous as well.  (The hot/cold collision in
        # test_markdown_authority_accepts_existing_cold_mapping pins the same
        # count under Markdown authority.)
        self._activate(authorized=True)
        self._rewrite_projection(self.line + self.line)
        self.assertFalse(self._authorized())

    def test_resolver_rejects_authority_epoch_change_during_cold_read(self):
        cold = self._cold_authorization()
        original = Path.read_text

        def freeze_after_cold_read(path, *args, **kwargs):
            text = original(path, *args, **kwargs)
            if path == cold:
                self.repository.write_authority_transition(
                    self.gov, from_state=self.repository.STATE_MD_ACTIVE,
                    to_state=self.repository.STATE_CUTOVER_FROZEN, expected_epoch=0,
                )
            return text

        self.assertTrue(self._authorized())
        with mock.patch.object(Path, "read_text", freeze_after_cold_read):
            self.assertFalse(self._authorized())

    def test_resolver_rejects_json_store_commit_during_cold_read(self):
        from governance_store import decision_append

        self._activate()
        cold = self._cold_authorization()
        original = Path.read_text
        appended = False

        def append_after_cold_read(path, *args, **kwargs):
            nonlocal appended
            text = original(path, *args, **kwargs)
            if path == cold and not appended:
                appended = True
                result = decision_append(
                    decider="fixture", content="concurrent decision", basis="fixture",
                    governance_dir=self.gov, repo_root=self.root, date="2026-12-04",
                )
                self.assertEqual(result["code"], "ok", result)
            return text

        self.assertTrue(self._authorized())
        with mock.patch.object(Path, "read_text", append_after_cold_read):
            self.assertFalse(self._authorized())
        self.assertTrue(self._authorized())

    def test_json_authority_rejects_stale_projection_and_accepts_fresh_mapping(self):
        self._activate()
        self.assertFalse(self._authorized())
        self.md.write_text(self.line, encoding="utf-8")
        self.assertFalse(self._authorized())
        self.repository.project_store_to_markdown(self.gov, reason="repair fixture")
        self.assertFalse(self._authorized())

    def test_json_authority_rejects_missing_and_corrupt_projection_and_checkpoint(self):
        self._activate(authorized=True)
        self.assertTrue(self._authorized())
        checkpoint = self.repository.migration_root(self.gov) / self.repository.PROJECTION_CHECKPOINT_FILE
        for path in (self.md, checkpoint, self.store):
            original = path.read_bytes()
            for changed in (None, b"\xff"):
                with self.subTest(path=path.name, changed=changed):
                    if changed is None:
                        path.unlink()
                    else:
                        path.write_bytes(changed)
                    self.assertFalse(self._authorized())
                    path.write_bytes(original)
            self.assertTrue(self._authorized())

    def test_missing_authority_never_uses_projection_with_store_or_checkpoint_evidence(self):
        from release.ledger import read_release_decision_projection

        self._activate(authorized=True)
        self.assertTrue(self._authorized())
        (self.gov / self.repository.AUTHORITY_STATE_FILE).unlink()
        checkpoint = self.repository.migration_root(self.gov) / self.repository.PROJECTION_CHECKPOINT_FILE
        stored_checkpoint = checkpoint.read_bytes()

        for evidence in (self.store, checkpoint):
            with self.subTest(evidence=evidence.name):
                if evidence == self.store:
                    checkpoint.unlink()
                else:
                    self.store.unlink()
                    checkpoint.write_bytes(stored_checkpoint)
                report, view = read_release_decision_projection(self.gov, include_markdown=True)
                self.assertFalse(report["pass"])
                self.assertIsNone(view)
                self.assertIn(evidence.name, report["issues"][0])
                self.assertFalse(self._authorized())

    def test_standalone_decision_writer_returns_structured_authority_refusal(self):
        self._activate()
        (self.gov / self.repository.AUTHORITY_STATE_FILE).unlink()
        source = self.md.read_bytes(), self.store.read_bytes()
        completed = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", str(INFRA / "governance_store.py"),
             "--project-root", str(self.root), "decision-append", "--decider", "fixture",
             "--content", "does not belong in the projection", "--basis", "fixture",
             "--date", "2026-12-04"],
            capture_output=True, encoding="utf-8", timeout=25,
        )
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["error"])
        self.assertEqual(payload["code"], "manual_intervention")
        self.assertIn("cannot safely default to Markdown authority", payload["detail"])
        self.assertEqual((self.md.read_bytes(), self.store.read_bytes()), source)

    def test_explicit_markdown_rollback_accepts_existing_legacy_mapping(self):
        self._activate(authorized=True)
        self.repository.write_authority_transition(
            self.gov, from_state=self.repository.STATE_JSON_ACTIVE,
            to_state=self.repository.STATE_ROLLBACK_FROZEN, expected_epoch=2,
        )
        self.repository.write_authority_transition(
            self.gov, from_state=self.repository.STATE_ROLLBACK_FROZEN,
            to_state=self.repository.STATE_MD_ACTIVE, expected_epoch=3,
        )
        self.assertTrue(self.store.is_file())
        self.assertTrue(self._authorized())

    def test_dangling_store_or_unverifiable_artifact_refuses_initial_markdown(self):
        self.md.write_text(self.line, encoding="utf-8")
        original = Path.lstat

        def denied(path, *args, **kwargs):
            if path == self.store:
                raise PermissionError("fixture state directory cannot be inspected")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", denied):
            self.assertFalse(self._authorized())
        try:
            self.store.symlink_to(self.gov / "missing-store")
        except OSError as exc:
            self.skipTest(f"cannot create symlink on this host: {exc}")
        self.assertFalse(self._authorized())

    def test_release_resolver_rejects_transition_window(self):
        self.md.write_text(self.line, encoding="utf-8")
        self.assertTrue(self._authorized())
        self.repository.write_authority_transition(
            self.gov, from_state=self.repository.STATE_MD_ACTIVE,
            to_state=self.repository.STATE_CUTOVER_FROZEN, expected_epoch=0,
        )
        self.assertFalse(self._authorized())
        self.repository.write_authority_transition(
            self.gov, from_state=self.repository.STATE_CUTOVER_FROZEN,
            to_state=self.repository.STATE_JSON_ACTIVE, expected_epoch=1,
        )
        self.repository.write_authority_transition(
            self.gov, from_state=self.repository.STATE_JSON_ACTIVE,
            to_state=self.repository.STATE_ROLLBACK_FROZEN, expected_epoch=2,
        )
        self.assertFalse(self._authorized())

    def test_verified_projection_is_not_replaced_between_validation_and_consumption(self):
        self._activate()
        original = self.repository.load_json_store

        def replace_projection(path, *, expected_digest):
            result = original(path, expected_digest=expected_digest)
            self.md.write_text(self.line, encoding="utf-8")
            return result

        with mock.patch.object(self.repository, "load_json_store", side_effect=replace_projection):
            self.assertFalse(self._authorized())

    def test_store_digest_binds_the_bytes_used_by_the_codec(self):
        self._activate(authorized=True)
        original = self.repository.load_json_store

        def replace_store(path, *, expected_digest):
            data = path.read_bytes()
            path.write_bytes(data + b"\n")
            return original(path, expected_digest=expected_digest)

        with mock.patch.object(self.repository, "load_json_store", side_effect=replace_store):
            self.assertFalse(self._authorized())

    def test_public_release_gate_fences_all_checks_and_preserves_initial_failure(self):
        import shutil
        import textwrap

        self._activate(authorized=True)
        (self.gov / "plan-tracker.md").write_text("# Tracker\n", encoding="utf-8")
        script = textwrap.dedent("""
            from pathlib import Path
            import sys
            from unittest.mock import patch

            sys.path.insert(0, sys.argv[1])
            root, scenario = Path(sys.argv[2]), sys.argv[3]
            govern = root / ".governance"
            import decision_repository as repository
            import loop_workflow
            import release_readiness
            import verify_workflow

            md = govern / repository.MD_FILE_NAME
            if scenario == "repair":
                md.write_text("# Stale Markdown\\n", encoding="utf-8")
            if scenario == "authority_lost":
                (govern / repository.AUTHORITY_STATE_FILE).unlink()

            original = release_readiness.changelog
            def late_change(*args, **kwargs):
                result = original(*args, **kwargs)
                if scenario == "freeze":
                    repository.write_authority_transition(
                        govern, from_state=repository.STATE_JSON_ACTIVE,
                        to_state=repository.STATE_ROLLBACK_FROZEN, expected_epoch=2,
                    )
                elif scenario == "drift":
                    md.write_text("# Drifted Markdown\\n", encoding="utf-8")
                elif scenario in ("checkpoint", "repair"):
                    repository.project_store_to_markdown(govern, reason="late fixture write")
                return result

            with patch.object(loop_workflow, "release_issues", return_value=[]), \\
                 patch.object(release_readiness, "changelog", side_effect=late_change):
                sys.exit(verify_workflow.main([
                    "--project-root", str(root), "check-release", "--skip-execution-gates", "--json",
                ]) or 0)
        """)
        # FIX-709 (design 6.1 / 9.1 rewrite 3; DEC-639, DEC-640): the
        # whole-ledger decision projection is C-class — every status is
        # disclosed in details/report_only and none moves the exit code.  A
        # run without --version has no "this release" decision row to judge,
        # so only the status is asserted here.
        cases = {
            "unchanged": "fresh",
            "freeze": "frozen",
            "drift": "stale",
            "checkpoint": "changed",
            "repair": "stale",
            "authority_lost": "corrupt",
        }
        for scenario, status in cases.items():
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                shutil.copytree(self.gov, Path(directory) / ".governance")
                completed = subprocess.run(
                    [sys.executable, "-I", "-X", "utf8", "-c", script,
                     str(INFRA), directory, scenario],
                    capture_output=True, encoding="utf-8", timeout=45,
                )
                payload = json.loads(completed.stdout)
                self.assertEqual(completed.returncode, 0, payload)
                self.assertTrue(payload["pass"], payload)
                projection = payload["details"]["decision_projection"]
                self.assertEqual(projection["status"], status)
                if status != "fresh":
                    # Report-only: the issue is disclosed in the new
                    # report_only list, never merged into issues (the exit
                    # code and ``pass`` above prove the verdict ignores it).
                    self.assertTrue(
                        any(issue.startswith("decision projection: ")
                            for issue in payload["report_only"]), payload)
                    self.assertFalse(
                        any(issue.startswith("decision projection: ")
                            for issue in payload["issues"]), payload)
                if scenario == "checkpoint":
                    self.assertEqual(projection["initial"]["md_digest"], projection["recheck"]["md_digest"])
                    self.assertNotEqual(
                        projection["initial"]["checkpoint_digest"], projection["recheck"]["checkpoint_digest"],
                    )
                if scenario == "repair":
                    self.assertFalse(projection["initial"]["pass"])
                    self.assertTrue(projection["recheck"]["pass"])

    def test_public_release_gate_keeps_the_whole_ledger_projection_report_only(self):
        import textwrap

        self._activate(authorized=True)
        (self.gov / "plan-tracker.md").write_text("# Tracker\n", encoding="utf-8")
        script = textwrap.dedent("""
            from pathlib import Path
            import sys
            from unittest.mock import patch

            sys.path.insert(0, sys.argv[1])
            root, mode = Path(sys.argv[2]), sys.argv[3]
            import decision_repository as repository
            import loop_workflow
            import verify_workflow

            if mode == "stale":
                (root / ".governance" / repository.MD_FILE_NAME).write_text(
                    "# Stale projection\\n", encoding="utf-8")
            with patch.object(loop_workflow, "release_issues", return_value=[]):
                sys.exit(verify_workflow.main([
                    "--project-root", str(root), "check-release",
                    "--skip-execution-gates", "--json",
                ]) or 0)
        """)

        def check_release(mode):
            result = subprocess.run(
                [sys.executable, "-I", "-X", "utf8", "-c", script,
                 str(INFRA), str(self.root), mode],
                capture_output=True, encoding="utf-8", timeout=45,
            )
            return result, json.loads(result.stdout)

        _, fresh = check_release("fresh")
        self.assertEqual(fresh["details"]["decision_projection"]["status"], "fresh")
        result, stale = check_release("stale")
        # FIX-709 (design 6.1 / 9.1 rewrite 4; DEC-639, DEC-640): a stale
        # whole-ledger projection is report-only (exit 0).  Only the release
        # decision row for THIS version can FAIL, and this run carries no
        # --version, so the row check is not applicable (asserted below).
        self.assertEqual(result.returncode, 0, stale)
        self.assertTrue(stale["pass"], stale)
        self.assertEqual(stale["details"]["decision_projection"]["status"], "stale")
        self.assertTrue(any(issue.startswith("decision projection: ")
                            for issue in stale["report_only"]))
        self.assertFalse(any(issue.startswith("decision projection: ")
                             for issue in stale["issues"]))
        row = stale["details"]["decision_projection"]["release_decision_row"]
        self.assertEqual(row["status"], "not_applicable")
        self.assertEqual(row["issues"], [])


class QualityProbeTests(unittest.TestCase):
    def test_uninstalled_tools_are_structured_not_run(self):
        result=probe_quality_tools(which=lambda _name: None)
        self.assertEqual(result["state"],"NOT_RUN")
        self.assertEqual(result["tools"]["ruff"]["state"],"NOT_RUN")
        self.assertFalse(result["runtime_dependency"])

    def test_installed_tool_failure_is_not_pass(self):
        completed=subprocess.CompletedProcess(["tool","--version"],1,"","bad")
        result=probe_quality_tools(which=lambda name:name,runner=lambda *a,**k:completed)
        self.assertEqual(result["state"],"FAIL")
        self.assertTrue(all(item["state"]=="FAIL" for item in result["tools"].values()))


if __name__ == "__main__":
    unittest.main()
