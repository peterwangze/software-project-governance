"""The loop modules stay standalone in isolated Python.

FIX-690 K3 (redo-k2.r5 §4/§5.2) deletes ``loop_engine.escalation_payload`` and
the ``GateOutcome.escalation_payload`` field together with the fuse question
sheet. The former first test asserted the F-02 sheet content, its refs and the
``question-batch new`` round trip; that behavior no longer exists, so it is
removed under DEC-592(1), DEC-638, DEC-640 and project principle P11 (an
existing test that encodes a removed behavior is adjusted, with its basis, in
the same change). The standalone-import guard stays: it protects an unrelated
property that is still load-bearing.
"""

import subprocess
import sys
import unittest
from pathlib import Path

INFRA = Path(__file__).resolve().parents[1]
if str(INFRA) not in sys.path:
    sys.path.insert(0, str(INFRA))


class LoopModulesStandaloneTests(unittest.TestCase):
    def test_loop_modules_are_standalone_in_isolated_python(self):
        for module in ("loop_engine", "loop_gate_processor"):
            with self.subTest(module=module):
                program = f"import sys; sys.path.insert(0, '.'); import {module}; print('verify_workflow' in sys.modules)"
                result = subprocess.run([sys.executable, "-I", "-B", "-c", program],
                                        cwd=INFRA, capture_output=True, check=True)
                self.assertEqual(result.stdout.strip(), b"False")
