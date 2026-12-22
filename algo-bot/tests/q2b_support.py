"""PR-Q2b: the shipped XAU configuration refuses SL60 case a (``execution.entry_risk.case_a: refuse``). A test module whose subject is something else (sizing, targets, the ladder,
the freshness window ...) builds its XAU plans from the same fixtures, several of which are case a; it calls ``install()`` from ``setUpModule`` so those plans are traded as
before. The refusal itself is tested in ``tests.test_q2b_case_a``."""
from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from app.autotrade import risk_capped_entry as rc


def install() -> None:
  parse = rc.parse_entry_risk
  patch = mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(parse(section), case_a="trade"))
  patch.start()
  unittest.addModuleCleanup(patch.stop)
