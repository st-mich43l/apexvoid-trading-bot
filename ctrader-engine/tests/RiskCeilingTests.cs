using Xunit;

namespace ApexVoid.CTraderFeed.Tests;

// RC-1: the executor's share of the execution risk ceiling. A plan that declares entry.max_stop_distance guarantees every price it can fill at is within that distance of
// its stop; the executor refuses a plan that breaks it on receipt, and compares the LIVE executable price with it just before any order that fills at the market.
// It never moves the stop and never accepts a worse price. Real TradePlanRuntime, in-memory store, recording broker (the ZL-1 harness).
public class RiskCeilingTests
{
  private const string PlanId = "v8:rc1-ceiling";
  private static readonly SymbolInfo Xau = new("XAU", "XAUUSD", 1, 2, 1, 100, 100, 100000, 10000);

  // BUY: stop 4295.00, ceiling 5.00 (50 pips) -> L1 at most 4300.00. SELL: stop 4308.00 -> L1 at least 4303.00.
  private static string Plan(string direction, decimal[] prices, string? ceiling = "5.0", string type = "market_with_limit_scale", string? firstLegOrderType = "market")
  {
    var buy = direction == "BUY";
    var legs = string.Join(",", prices.Select((p, i) =>
      $"{{\"leg_id\":\"L{i + 1}\",\"price\":\"{p}\",\"volume_ratio\":\"{(i == 0 ? "0.6" : "0.2")}\"" +
      (i == 0 && firstLegOrderType is not null ? $",\"order_type\":\"{firstLegOrderType}\"" : "") + "}"));
    var stop = buy ? 4295.00m : 4308.00m;
    var target = buy ? 4340.00m : 4260.00m;
    var ceilingJson = ceiling is null ? "" : $",\"max_stop_distance\":\"{ceiling}\"";
    var json = """
    {"version":8,"plan_id":"@PLAN","thesis_id":"t","setup_id":"s","symbol":"XAU","created_at":1719999600,"expires_at":2000000000,
     "analysis":{"strategy":"Demand","strategy_family":"zone","direction":"@DIR","context_timeframes":["M15"],"formation_timeframe":"M5","confirmation_timeframe":"M5",
       "formation_bar_ts":1719999300,"confirmation_bar_ts":1719999600,"score":3.0,"confluence":3,"bias":"up","regime":"trend","reasons":[],"tags":[]},
     "source_structure":{"structure_id":"z","kind":"demand","timeframe":"M15","low":"@LOW","high":"@HIGH","invalidation_price":"@STOP"},
     "entry":{"type":"@TYPE","zone_low":"@LOW","zone_high":"@HIGH","expires_at":2000000000,"max_slippage_ticks":0,"legs":[@LEGS],"min_leg_spacing":"1.0"@CEILING},
     "stop":{"type":"absolute","price":"@STOP","source":"structure","structure_id":"z","reason":"rc1"},
     "targets":[{"target_id":"TP1","type":"absolute","price":"@TARGET","close_ratio":"1.0"}],
     "risk":{"risk_percent":"1.0","risk_multiplier":"1.0","max_volume":100000,"max_group_risk_percent":"2.0"},
     "sizing":{"mode":"equity_table","table_version":"owner_equity_v1","entry_distribution":"zone_scale","leg_ratios":["0.6","0.2","0.2"]},
     "management":{"be_after_target_id":null,"be_buffer_ticks":6,"never_worsen_stop":true},
     "execution_policy":{"allow_market":true,"allow_limit":true,"allow_partial_fill":true,"cancel_on_expiry":true},
     "provenance":{"analysis_engine_version":"rc1","market_map_id":"","config_fingerprint":""}}
    """;
    return json
      .Replace("@PLAN", PlanId).Replace("@DIR", direction).Replace("@TYPE", type)
      .Replace("@LOW", prices.Min().ToString()).Replace("@HIGH", prices.Max().ToString())
      .Replace("@STOP", stop.ToString()).Replace("@TARGET", target.ToString())
      .Replace("@LEGS", legs).Replace("@CEILING", ceilingJson);
  }

  private static readonly decimal[] BuyLadder = [4300.00m, 4299.00m, 4298.00m];
  private static readonly decimal[] SellLadder = [4303.00m, 4304.00m, 4305.00m];

  private static TradePlanRuntime NewRuntime(LadderRuntimeTests.FakeStore store) =>
    new(
      new AutoTradeOptions(true, false, "test", 1000, "events", "rc1", Symbols: ["XAU"]),
      store,
      () => DateTimeOffset.FromUnixTimeSeconds(1_720_000_000),
      _ => { },
      resolveBoundSymbol: _ => Xau,
      resolveUnits: _ => (0.1m, 10m)
    );

  private static SpotPrice Quote(decimal bid, decimal ask) => new("XAU", bid, ask, 1_720_000_000);

  private static async Task<(LadderRuntimeTests.FakeStore Store, LadderRuntimeTests.FakeBroker Broker)> Run(string payload, SpotPrice quote, decimal fill = 0m)
  {
    var store = new LadderRuntimeTests.FakeStore();
    store.Stream.Add(new TradeStreamEntry("1-0", payload));
    var broker = new LadderRuntimeTests.FakeBroker { MarketFillPrice = fill };
    await NewRuntime(store).PollAsync(broker, Xau, quote, CancellationToken.None);
    return (store, broker);
  }

  [Fact]
  public async Task AMarketLegAtTheCeilingIsSubmittedAndOneTickBeyondItWaits()
  {
    var (_, atCeiling) = await Run(Plan("BUY", BuyLadder), Quote(4299.80m, 4300.00m), 4300.00m);
    Assert.Single(atCeiling.Market);
    var (_, oneTick) = await Run(Plan("BUY", BuyLadder), Quote(4299.81m, 4300.01m), 4300.01m);
    Assert.Empty(oneTick.Market);
    Assert.Empty(oneTick.Limits);
  }

  [Fact]
  public async Task ASellMirrorsTheCeilingOnTheBid()
  {
    var (_, atCeiling) = await Run(Plan("SELL", SellLadder), Quote(4303.00m, 4303.20m), 4303.00m);
    Assert.Single(atCeiling.Market);
    var (_, oneTick) = await Run(Plan("SELL", SellLadder), Quote(4302.99m, 4303.19m), 4302.99m);
    Assert.Empty(oneTick.Market);
    Assert.Empty(oneTick.Limits);
  }

  [Fact]
  public async Task ARestingLadderIsNotJudgedOnTheLiveQuote()
  {
    // Price far above the zone: every leg rests as a limit at its declared price (<= the ceiling), the quote is not an order price.
    var (_, broker) = await Run(Plan("BUY", BuyLadder, firstLegOrderType: null, type: "limit_ladder"), Quote(4309.80m, 4310.00m));
    Assert.Empty(broker.Market);
    Assert.Equal(new[] { 4300.00m, 4299.00m, 4298.00m }, broker.Limits.Select(o => o.LimitPrice).ToArray());
  }

  [Fact]
  public async Task APlanWhosePricesBreakItsOwnDeclaredCeilingIsRefusedOnReceipt()
  {
    var (store, broker) = await Run(Plan("BUY", [4300.01m, 4299.00m, 4298.00m]), Quote(4299.80m, 4300.00m), 4300.00m);
    Assert.Empty(broker.Market);
    Assert.Empty(broker.Limits);
    Assert.DoesNotContain(store.Events, e => e.Type == "leg_skipped");
  }

  [Fact]
  public async Task ANonPositiveCeilingIsRefusedOnReceipt()
  {
    var (_, broker) = await Run(Plan("BUY", BuyLadder, ceiling: "0"), Quote(4299.80m, 4300.00m), 4300.00m);
    Assert.Empty(broker.Market);
    Assert.Empty(broker.Limits);
  }

  [Fact]
  public async Task APlanWithoutADeclaredCeilingBehavesAsBefore()
  {
    // An older plan, FX, a scalp: nothing is judged. L1 at 4300.00 against the stop 4295.00 with the quote 4301.50 (marketable) still fires as before.
    var plan = Plan("BUY", BuyLadder, ceiling: null).Replace("\"max_slippage_ticks\":0", "\"max_slippage_ticks\":500");
    var (_, broker) = await Run(plan, Quote(4301.30m, 4301.50m), 4301.50m);
    Assert.Single(broker.Market);
  }

  [Fact]
  public async Task AnL1FilledPastTheCeilingByTheBrokerLeavesTheDeeperLegsAtTheirDeclaredPrices()
  {
    // L1 is planned 4300.00 (at the ceiling) and the quote is 4300.00, but the broker fills 4301.20: past the ceiling. The later legs are not carried up with it.
    var (_, broker) = await Run(Plan("BUY", BuyLadder), Quote(4299.80m, 4300.00m), 4301.20m);
    Assert.Single(broker.Market);
    Assert.Equal(new[] { 4299.00m, 4298.00m }, broker.Limits.Select(o => o.LimitPrice).ToArray());
  }

  [Fact]
  public async Task AFillWithinTheCeilingKeepsTheDeeperLegsAtTheirDistanceFromTheRealFill()
  {
    var plan = Plan("BUY", [4299.00m, 4298.00m, 4297.00m]);
    var (_, broker) = await Run(plan, Quote(4298.80m, 4299.00m), 4299.40m);
    Assert.Single(broker.Market);
    // L1 planned 4299.00 filled 4299.40 (0.40 worse): L2 4298.40, L3 4297.40 - both closer to the stop than L1, inside the ceiling.
    Assert.Equal(new[] { 4298.40m, 4297.40m }, broker.Limits.Select(o => o.LimitPrice).ToArray());
  }
}
