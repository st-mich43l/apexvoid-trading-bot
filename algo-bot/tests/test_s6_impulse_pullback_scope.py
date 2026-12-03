"""S6: Impulse Pullback v6 is observed on closed M5 bars; the Algo Bot's scope accepts M5 (and still M1 for the v5 rollback), and nothing else.

Run from ``algo-bot``:  ``python -m unittest tests.test_s6_impulse_pullback_scope``  (stdlib only; needs the app's runtime dependencies).
``V6`` is the real replayed XAU ``impulse_pullback`` v6 opportunity of 2 Dec 2026 17:20 UTC (analysis-engine replay of production bars, BUY confirmed by an M5 candle).
"""
from __future__ import annotations

import json
import os
import unittest

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.analysis_client.models import parse_analysis_event  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402

V6 = r'''{"event_id":"replay-opp_b054a055e5d4a304ec45dce72242e905b026d47be423388769a5145cb40ca55a","event_type":"analysis.opportunity.v1","event_version":1,"occurred_at":1796232000,"produced_at":1796232000,"producer":"apexvoid-analysis-engine","correlation_id":"replay-opp_b054a055e5d4a304ec45dce72242e905b026d47be423388769a5145cb40ca55a","config_version":3,"config_fingerprint":"c8d9e8b61a2822c90fa8f3f1bab451c52db79def3aea6d7a0ede1504a7732b99","payload":{"id":"opp_b054a055e5d4a304ec45dce72242e905b026d47be423388769a5145cb40ca55a","strategy":"impulse_pullback","symbol":"XAU","timeframe":"M5","direction":"BUY","entry":{"low":3639.8,"high":3641.44},"invalidation":{"price":3637.53,"label":"impulse_reference_lost"},"targets":[{"price":{"price":3649.25,"label":"scalp_corridor"}}],"evidence":[{"code":"m5_qualified_impulse"},{"code":"m5_bounded_pullback"},{"code":"m5_continuation_trigger"}],"quality":{"overall":0.6895343009486489,"components":{"body_dominance":0.4552063789868754,"corridor_room_pips":98.55145714285709,"corridor_room_r":2.522906538455791,"entry_chase_atr":0.3340784149574408,"entry_favourable_depth_atr":0,"impulse_displacement_atr":4.682293846797586,"pullback_body_ratio":0.7117465224111315,"quality_model_version":3,"reference_touches":3,"scalp_reward_risk":2,"score_body_dominance":0.25867729831145897,"score_entry_location":0.9327372680340473,"score_impulse_strength":1,"score_pullback_quality":0.1843379701184914,"score_reference_quality":1,"score_room":0.7614532692278955}},"algorithm_version":{"structure":"v2","liquidity":"v1"},"formed_at":1796232000,"created_at":1796232000,"expires_at":1796232900,"technical_context":{"atr":3.413571428571426,"reference_price":3642.58,"reference_time":1796232000,"bias":{"direction":"SELL","layer":"intermediate"},"higher_timeframes":[{"timeframe":"H1","direction":"SELL","layer":"micro","reference_time":1796227200},{"timeframe":"M15","direction":"BUY","layer":"intermediate","reference_time":1796230800}],"candle_evidence":{"version":2,"direction":"BUY","rejection":{"score":0.5203394625177238,"patterns":["wick_rejection"],"wick_fraction":0.4356435643564936,"body_fraction":0.49009900990088645,"close_location":0.92574257425738,"sweep":false,"reclaim":true,"reclaim_depth_atr":0.814396317221102},"displacement":{"score":0.3929568615994997,"patterns":["strong_close","body_close","strong_reclaim"],"body_atr":0.29001883239165,"range_atr":0.59175559740531,"body_dominance":0.49009900990088645,"close_location":0.92574257425738,"reclaim":true,"reclaim_depth_atr":0.814396317221102,"engulfing":false},"indecision":{"doji":false,"spinning_top":false,"inside_bar":true,"body_fraction":0.49009900990088645,"compression_score":0.6301527516216813},"base_score":0.44390990196678937,"synergy_bonus":0.08,"final_score":0.5239099019667893,"primary_pattern":"strong_reclaim","all_patterns":["wick_rejection","strong_close","body_close","strong_reclaim"]},"mad":{"version":3,"phase":"unclear","confidence":0,"affinity":0,"direction":"BUY","reclaim":false,"range_quality_atr":14.24607658505968,"break_distance_atr":6.79054195438372,"displacement_atr":1.0223896212597479,"acceptance_closes":108,"reason_code":"mad_evidence_stale","timeframe":"M5","active":false,"observed_at":1796232000,"range":{"id":"asia:1796162400","kind":"asia","timeframe":"M5","high":3619.4,"low":3570.77,"formed_from":1796162400,"sealed_at":1796198400,"bar_count":108,"expected_bars":120},"sequence":{"id":"asia:1796162400:expansion:BUY:1796199900","status":"stale","stages":["range","expansion"],"direction":"BUY","expansion_direction":"BUY","expansion_basis":"break_accepted","expansion_started_at":1796199900,"expansion_confirmed_at":1796200200,"expansion_strength":0.9,"note":"sweep_accepted_beyond_level"},"relation":"irrelevant","relation_reasons":["continuation_only_strategy"]},"confluence":{"version":"v1","selected_stars":1,"v1_stars":1,"v2_stars":1,"v2_raw":6.5,"raw_factor_score":6.5,"zone_quality_score":0,"mad_bonus":0,"factors":{"htf_aligned":true,"touches":0,"wick_rejection":false,"displacement_grade":false,"session_context":false,"structural_agreement":false,"fib_touch":true,"choch":false},"fib_level":{"ratio":0.786,"price":3640.85142,"kind":"retracement","distance_atr":0.06779409918395055}}},"stop_envelope":{"floor_pips":30,"cap_pips":40,"desired_minimum_pips":40,"source":"scalp_stop_envelope"}}}'''


def event_with(timeframe: str):
  raw = json.loads(V6)
  raw["payload"]["timeframe"] = timeframe
  return parse_analysis_event("analysis.opportunity.v1", json.dumps(raw))


def match_with(timeframe: str):
  event = event_with(timeframe)
  return go.build_strategy_match(event, profile=go.REVIEWED_SCOPES["impulse_pullback"], now=event.payload.created_at + 30)


class ImpulsePullbackScopeTests(unittest.TestCase):
  def test_the_m5_observed_v6_opportunity_is_accepted(self):
    match = match_with("M5")
    self.assertEqual(match.direction.upper(), "BUY")

  def test_m1_is_still_accepted_for_the_v5_rollback(self):
    self.assertEqual(match_with("M1").direction.upper(), "BUY")

  def test_a_frame_the_strategy_never_reports_is_refused(self):
    for timeframe in ("M15", "H1"):
      with self.assertRaises(go.AdapterRejection) as raised:
        match_with(timeframe)
      self.assertEqual(raised.exception.code, "confirmation_timeframe_unreviewed", timeframe)

  def test_the_scope_names_both_frames_and_both_evidence_families(self):
    profile = go.REVIEWED_SCOPES["impulse_pullback"]
    self.assertEqual(profile.allowed_timeframes, frozenset({"M1", "M5"}))
    for prefix in ("m5_bounded_pullback", "m5_continuation_trigger", "m1_bounded_pullback", "m1_continuation_trigger", "m5_qualified_impulse"):
      self.assertIn(prefix, profile.evidence_prefixes)


if __name__ == "__main__":
  unittest.main()
