using System.Text.Json;
using Xunit;
using FakeBroker = ApexVoid.CTraderFeed.Tests.LadderRuntimeTests.FakeBroker;
using FakeStore = ApexVoid.CTraderFeed.Tests.LadderRuntimeTests.FakeStore;

namespace ApexVoid.CTraderFeed.Tests;

// PR-SW1: the HTF swing plan end to end, on the plans the Python planner really builds. 2% of equity at a 250 and 400 pip stop on the technical SL, floored, never the
// equity table; and the swing book stays outside the intraday exposure rules both ways.
public class SwingLaneTests
{
  private static readonly SymbolInfo Xau = new("XAU", "XAUUSD", 1, 2, 1, 100, 100, 100000, 10000);
  private const decimal PipSize = 0.1m;
  private const decimal PipValuePerLot = 10m;
  private const long Now = 1_790_000_000;

  private static readonly JsonElement Fixture = JsonDocument.Parse(
    File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "htf-swing-plan.json"))
  ).RootElement;

  public static IEnumerable<object[]> Cases() => Fixture.EnumerateObject().Select(item => new object[] { item.Name });

  private static string PlanJson(string name) => Fixture.GetProperty(name).GetProperty("plan").GetRawText();

  private static TradingAccountSnapshot Account(decimal equity) => new(1, false, "trade", "full", "demo", "test", equity, equity, 0, "test");

  [Theory]
  [MemberData(nameof(Cases))]
  public void ThePythonSwingPlanParsesValidatesAndSizesTwoPercentAtItsTechnicalStop(string name)
  {
    var item = Fixture.GetProperty(name);
    var plan = TradePlanJson.DeserializePlan(PlanJson(name));
    TradePlanValidator.Validate(plan);
    Assert.Equal("swing", plan.ExposureLane);
    Assert.Equal("risk", plan.Sizing!.Mode);
    Assert.Equal(2.0m, plan.Risk.RiskPercent);
    Assert.Null(plan.Entry.RiskLeg);
    Assert.Null(plan.Entry.MinLegSpacing); // no re-anchoring and no ladder guard exemption: the legs rest at the technical prices

    var equity = item.GetProperty("equity").GetDecimal();
    var volume = TradePlanExecutionEngine.CalculateVolume(plan, Account(equity), PipSize, PipValuePerLot, Xau);
    var lots = (decimal)volume.TotalVolume / Xau.LotSize;
    Assert.Equal(decimal.Parse(item.GetProperty("python_lots").GetString()!, System.Globalization.CultureInfo.InvariantCulture), lots);

    var legPrices = plan.Entry.EntryPrices();
    var legVolumes = volume.Slices.Count > 0 ? volume.Slices.Select(s => s.Volume).ToArray() : [volume.TotalVolume];
    Assert.Equal(legPrices.Count, legVolumes.Length);
    Assert.Equal(volume.TotalVolume, legVolumes.Sum());
    var loss = legPrices.Zip(legVolumes, (price, legVolume) => Math.Abs(price - plan.Stop.Price) / PipSize * PipValuePerLot * legVolume / Xau.LotSize).Sum();
    Assert.InRange(loss, 0.01m, equity * 0.02m);

    // One lot step more would risk more than 2% at the worst fill: floored, not rounded.
    var buy = plan.Analysis.Direction == "BUY";
    var worst = buy ? legPrices.Max() : legPrices.Min();
    Assert.True((lots + 0.01m) * Math.Abs(worst - plan.Stop.Price) / PipSize * PipValuePerLot > equity * 0.02m);

    // The execution ceiling admits the planned fill and refuses one more than the tolerance past it.
    Assert.False(TradePlanExecutionEngine.ExceedsRiskCeiling(plan, buy, worst));
    Assert.True(TradePlanExecutionEngine.ExceedsRiskCeiling(plan, buy, buy ? worst + 1.01m : worst - 1.01m));
  }

  [Fact]
  public void AnAccountTooSmallForTwoPercentIsRefusedNotRoundedUp()
  {
    var plan = TradePlanJson.DeserializePlan(PlanJson("buy_400_ladder"));
    // $1,000: 2% = $20 buys 0.005 lot at a 400 pip stop.
    var error = Assert.Throws<TradePlanContractException>(() => TradePlanExecutionEngine.CalculateVolume(plan, Account(1_000m), PipSize, PipValuePerLot, Xau));
    Assert.Contains("non-tradeable", error.Message);
  }

  private static TradePlanRuntime Runtime(FakeStore store) =>
    new(
      new AutoTradeOptions(true, false, "test", 1000, "events", "sw1", Symbols: ["XAU"]),
      store,
      () => DateTimeOffset.FromUnixTimeSeconds(Now),
      _ => { },
      resolveBoundSymbol: _ => Xau,
      resolveUnits: _ => (PipSize, PipValuePerLot),
      resolveOppositePolicy: _ => new OppositePositionPolicy(true, 150m, PipSize, 80m)
    );

  private static async Task<(FakeStore Store, FakeBroker Broker)> Run(SpotPrice quote, params string[] payloads)
  {
    var store = new FakeStore();
    for (var index = 0; index < payloads.Length; index++)
    {
      store.Stream.Add(new TradeStreamEntry($"{index + 1}-0", payloads[index]));
    }
    var broker = new FakeBroker { MarketFillPrice = quote.Ask };
    var runtime = Runtime(store);
    for (var poll = 0; poll < payloads.Length + 1; poll++)
    {
      await runtime.PollAsync(broker, Xau, quote, CancellationToken.None);
    }
    return (store, broker);
  }

  private static SpotPrice Quote(decimal bid, decimal ask) => new("XAU", bid, ask, Now);

  private static string Intraday(string planId, string strategy, string direction, decimal price, string? lane)
  {
    var buy = direction == "BUY";
    var stop = buy ? price - 6m : price + 6m;
    var target = buy ? price + 6m : price - 6m;
    var laneField = lane is null ? "" : $",\"exposure_lane\":\"{lane}\"";
    var json = """
    {"version":8,"plan_id":"@PLAN","thesis_id":"t-@PLAN","setup_id":"@PLAN","symbol":"XAU","created_at":1789999000,"expires_at":2000000000,
     "analysis":{"strategy":"@STRATEGY","strategy_family":"zone","direction":"@DIR","context_timeframes":["M15"],"formation_timeframe":"M5","confirmation_timeframe":"M5",
       "formation_bar_ts":1789998700,"confirmation_bar_ts":1789999000,"score":3.0,"confluence":3,"bias":"up","regime":"trend","reasons":[],"tags":[]},
     "source_structure":{"structure_id":"z","kind":"demand","timeframe":"M15","low":"@PRICE","high":"@PRICE","invalidation_price":"@STOP"},
     "entry":{"type":"single_limit","expires_at":2000000000,"order_price":"@PRICE","legs":[]},
     "stop":{"type":"absolute","price":"@STOP","source":"structure","structure_id":"z","reason":"sw1"},
     "targets":[{"target_id":"TP1","type":"absolute","price":"@TARGET","close_ratio":"1.0"}],
     "risk":{"risk_percent":"1.0","risk_multiplier":"1.0","max_volume":100000,"max_group_risk_percent":"2.0"},
     "sizing":{"mode":"equity_table","table_version":"owner_equity_v1","entry_distribution":"single","leg_ratios":[]},
     "management":{"be_after_target_id":null,"be_buffer_ticks":6,"never_worsen_stop":true},
     "execution_policy":{"allow_market":false,"allow_limit":true,"allow_partial_fill":true,"cancel_on_expiry":true},
     "provenance":{"analysis_engine_version":"sw1","market_map_id":"","config_fingerprint":""}@LANE}
    """;
    return json.Replace("@PLAN", planId).Replace("@STRATEGY", strategy).Replace("@DIR", direction).Replace("@PRICE", price.ToString())
      .Replace("@STOP", stop.ToString()).Replace("@TARGET", target.ToString()).Replace("@LANE", laneField);
  }

  private static string[] IntradayOrders(FakeBroker broker, string planId) =>
    broker.Limits.Where(order => order.ClientOrderId == TradePlanOwnership.FormatClientOrderId(planId, "L1"))
      .Select(order => $"{order.Direction} {order.Volume} @ {order.LimitPrice} sl={order.RelativeStopLoss}")
      .ToArray();

  // standard and scalp, same direction (a pending swing would refuse a second standard plan) and opposite inside 150 and 80 pips.
  public static IEnumerable<object[]> IntradayAgainstASwing()
  {
    yield return ["Demand", "BUY", 4001.0, null!];
    yield return ["Supply", "SELL", 4010.0, null!];
    yield return ["Range Scalp", "BUY", 4001.0, "scalp"];
    yield return ["Range Scalp", "SELL", 4009.0, "scalp"];
  }

  [Theory]
  [MemberData(nameof(IntradayAgainstASwing))]
  public async Task AnIntradayPlanIsIdenticalWithOrWithoutALiveSwing(string strategy, string direction, double price, string? lane)
  {
    var quote = Quote(4007.8m, 4008.0m);
    var entry = direction == "BUY" ? (decimal)price : Math.Max((decimal)price, 4008.5m);
    var intraday = Intraday("v8:ltf", strategy, direction, entry, lane);
    var alone = await Run(quote, intraday);
    var withSwing = await Run(quote, PlanJson("buy_250_ladder"), intraday);
    Assert.Equal(2, withSwing.Broker.Limits.Count - alone.Broker.Limits.Count); // the swing's two legs rest
    Assert.NotEmpty(IntradayOrders(alone.Broker, "v8:ltf"));
    Assert.Equal(IntradayOrders(alone.Broker, "v8:ltf"), IntradayOrders(withSwing.Broker, "v8:ltf"));
  }

  [Theory]
  [InlineData("buy_250_ladder", "SELL", 4010.0)]
  [InlineData("sell_250_ladder", "BUY", 3999.0)]
  [InlineData("buy_400_ladder", "BUY", 4001.0)]
  public async Task ALiveIntradayPlanNeverBlocksTheSwing(string swing, string direction, double price)
  {
    var buy = swing.StartsWith("buy", StringComparison.Ordinal);
    var quote = buy ? Quote(4007.8m, 4008.0m) : Quote(3998.0m, 3998.2m);
    var intraday = Intraday("v8:ltf", direction == "BUY" ? "Demand" : "Supply", direction, (decimal)price, null);
    var alone = await Run(quote, PlanJson(swing));
    var both = await Run(quote, intraday, PlanJson(swing));
    Assert.Equal(2, alone.Broker.Limits.Count);
    Assert.NotEmpty(IntradayOrders(both.Broker, "v8:ltf"));
    Assert.Equal(alone.Broker.Limits.Count + 1, both.Broker.Limits.Count);
  }

  [Fact]
  public async Task WithoutTheLaneTheSameBookWouldHaveBeenRefused()
  {
    // The control: a standard plan (not a swing) blocks a second standard same-direction plan, so the identical results above come from the lane.
    var quote = Quote(4007.8m, 4008.0m);
    var run = await Run(quote, Intraday("v8:first", "Demand", "BUY", 4002m, null), Intraday("v8:ltf", "Demand", "BUY", 4001m, null));
    Assert.Empty(IntradayOrders(run.Broker, "v8:ltf"));
  }

  [Theory]
  [InlineData("M30", 1800)]
  [InlineData("H4", 14400)]
  [InlineData("D1", 86400)]
  public void TheFeedSpeaksTheSwingTimeframes(string code, int seconds)
  {
    Assert.Equal(seconds, TimeframeCodec.ToSeconds(code));
    Assert.Equal(code, TimeframeCodec.FromProto(TimeframeCodec.ToProto(code)));
  }

  [Fact]
  public void SwingBrokerExposureIsNeitherAGroupNorReadAsBrokerOnly()
  {
    var plan = TradePlanJson.DeserializePlan(PlanJson("buy_250_ladder"));
    var state = new TradePlanRuntimeState(plan.PlanId, plan.ThesisId, plan.SetupId, "XAU", "BUY", "limit_ladder", TradePlanRuntimeStage.FullyOpen, PositionId: 7, IntendedEntryPrice: 4006m);
    var positions = new[] { new TradingPosition(7, 1, TradeDirection.Buy, 800, 4006m, 3981m, "", "", "") };
    var counted = OppositeExposureFence.CollectOppositeGroups("SELL", "XAU", 1, [state], positions, []);
    var excluded = OppositeExposureFence.CollectOppositeGroups("SELL", "XAU", 1, [state], positions, [], _ => true);
    Assert.Single(counted);
    Assert.Empty(excluded);
  }
}
