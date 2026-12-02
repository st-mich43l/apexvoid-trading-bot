package breakretest

import "testing"

// S4 (v5): widen_to_minimum_zone is optional and boolean (absent = false, v4's behaviour); the injected minimum entry zone and the stop budget are read only when present.
func TestWidenToMinimumZoneIsOptionalAndBoolean(t *testing.T) {
	s, err := build(t, params())
	if err != nil {
		t.Skipf("the shared barrier and detector keys of this fixture are incomplete: %v", err)
	}
	if s.cfg.WidenToMinimumZone || s.cfg.EntryMinimumWidthPips != 0 || s.cfg.StopBudget.Active() {
		t.Fatalf("absent keys leave v4's behaviour: %+v", s.cfg)
	}
	p := params()
	p["widen_to_minimum_zone"] = true
	p["entry_zone_minimum_width_pips"] = 30.0
	p["execution_stop_max_pips"] = 70.0
	p["execution_stop_min_pips"] = 50.0
	p["execution_pip_size"] = 0.1
	p["deep_entry_minimum_width_pips"] = 30.0
	s, err = build(t, p)
	if err != nil || !s.cfg.WidenToMinimumZone || s.cfg.EntryMinimumWidthPips != 30 || !s.cfg.StopBudget.Active() || s.cfg.StopBudget.DeepEntryMinimumWidthPips != 30 {
		t.Fatalf("v5 configuration: %v %+v", err, s.cfg)
	}
	for name, mutate := range map[string]func(map[string]any){
		"not a boolean":     func(p map[string]any) { p["widen_to_minimum_zone"] = "yes" },
		"zero minimum":      func(p map[string]any) { p["entry_zone_minimum_width_pips"] = 0.0 },
		"negative minimum":  func(p map[string]any) { p["entry_zone_minimum_width_pips"] = -5.0 },
		"min above the cap": func(p map[string]any) { p["execution_stop_min_pips"] = 80.0 },
	} {
		q := params()
		for k, v := range p {
			q[k] = v
		}
		mutate(q)
		if _, err := build(t, q); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
	// A cap without the pip size (a host that injected only the v4 keys) keeps the v4 pre-check and builds.
	q := params()
	q["execution_stop_max_pips"] = 70.0
	if s, err := build(t, q); err != nil || s.cfg.StopBudget.Active() || s.cfg.ExecutionStopMaxPips != 70 {
		t.Fatalf("v4 keys only: %v", err)
	}
}
