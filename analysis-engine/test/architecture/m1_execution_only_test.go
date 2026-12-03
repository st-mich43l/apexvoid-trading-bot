// Package architecture holds the repository-structure tests of the analysis engine.
package architecture

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"sort"
	"strings"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
)

// Owner rule (23 Nov 2026): every strategy finds its setup on M5, M15 and H1; M1 is EXECUTION ONLY. It may time a fill after a setup is published, it never finds or
// confirms one. This test holds the rule for every strategy.
//
// There is no exception left (Impulse Pullback, the last one, moved to M5 in v6, S6). The only file of a strategy package that may name market.M1 is an execution*.go file;
// Impulse Pullback's is the config-gated v5 rollback (evaluation_timeframe: M1), off by default.

const configRoot = "../../../config/apexvoid.yml"

func TestNoStrategyRequiresM1(t *testing.T) {
	doc, err := config.ResolveDocument(configRoot)
	if err != nil {
		t.Fatal(err)
	}
	settings, err := engine.LoadSettings(doc, market.M5, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := engine.ApplyInstrument(&settings, doc, "XAU"); err != nil {
		t.Fatal(err)
	}
	factories := engine.StrategyFactories()
	ids := make([]string, 0, len(factories))
	for id := range factories {
		ids = append(ids, string(id))
	}
	sort.Strings(ids)
	byID := map[string]strategy.Config{}
	for _, cfg := range settings.Strategies {
		byID[string(cfg.ID)] = cfg
	}
	for _, id := range ids {
		cfg, ok := byID[id]
		if !ok {
			t.Fatalf("strategy %q has a factory but no configuration", id)
		}
		cfg.Enabled = true
		instance, err := factories[strategy.StrategyID(id)](cfg)
		if err != nil {
			t.Fatalf("%s: %v", id, err)
		}
		for _, tf := range instance.RequiredTimeframes() {
			if tf == market.M1 {
				t.Errorf("%s RequiredTimeframes contains M1: M1 is execution only (owner rule 23 Nov 2026)", id)
			}
		}
	}
}

func TestNoStrategyPackageReadsM1OutsideExecutionFiles(t *testing.T) {
	root := "../../internal/strategy"
	fset := token.NewFileSet()
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return err
		}
		if strings.HasPrefix(filepath.Base(path), "execution") {
			return nil // the one place M1 may appear: timing a fill after publication
		}
		file, err := parser.ParseFile(fset, path, nil, 0)
		if err != nil {
			return err
		}
		ast.Inspect(file, func(n ast.Node) bool {
			sel, ok := n.(*ast.SelectorExpr)
			if !ok || sel.Sel.Name != "M1" {
				return true
			}
			if pkg, ok := sel.X.(*ast.Ident); ok && pkg.Name == "market" {
				rel, _ := filepath.Rel(root, filepath.Dir(path))
				t.Errorf("%s reads market.M1 outside an execution*.go file (M1 is execution only): %s", rel, fset.Position(sel.Pos()))
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}
