"""PR-Q2b: the shipped XAU configuration refuses SL60 case a (``execution.entry_risk.case_a: refuse``). A test module whose subject is something else (sizing, targets, the ladder,
the freshness window ...) builds its XAU plans from the same fixtures, several of which are case a; it calls ``install()`` from ``setUpModule`` so those plans are traded as
before. The refusal itself is tested in ``tests.test_q2b_case_a``.

PR-SL60b: the same shim also lifts the case-b limits of the shipped pack (``case_b_max_shift_pips``, ``max_entry_distance_atr``, ``forming_card_max_distance_atr``): those fixtures put
the ladder far from the quote on purpose. The limits are tested in ``tests.test_sl60b_case_b_limits``."""
from __future__ import annotations

import dataclasses
import unittest
from unittest import mock

from app.autotrade import risk_capped_entry as rc


def install() -> None:
  parse = rc.parse_entry_risk
  patch = mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(
    parse(section), case_a="trade", case_b_max_shift_pips=None, max_entry_distance_atr=None, forming_card_max_distance_atr=None,
  ))
  patch.start()
  unittest.addModuleCleanup(patch.stop)


def lift_case_b_limits() -> None:
  """PR-SL60b: only the case-b limits are lifted (``case_a`` stays as the pack ships it), for a module that tests the case-a refusal on the shipped pack but builds case-b plans far from its quote."""
  parse = rc.parse_entry_risk
  patch = mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(
    parse(section), case_b_max_shift_pips=None, max_entry_distance_atr=None, forming_card_max_distance_atr=None,
  ))
  patch.start()
  unittest.addModuleCleanup(patch.stop)
