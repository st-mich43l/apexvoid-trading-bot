using Xunit;

namespace ApexVoid.CTraderFeed.Tests;

// PR-SL60: every XAU standard leg is cancelled at entry.expires_at (the algo bot sets min(plan expiry, confirmation-bar close + 60 min)), whatever the plan's own expiry says.
// Real TradePlanRuntime with an in-memory store, a recording broker and a clock the test moves. The plan expires in 2033; only the ENTRY window ends here.
public class EntryExpiryRuntimeTests
{
  private const string PlanId = "v8:zl1-ladder";           // LadderRuntimeTests.LadderPlan's id
  private const long PublishedAt = 1_720_000_000;
  private const long EntryExpiresAt = 1_720_003_600;       // publication + 60 minutes
  private static readonly SymbolInfo Xau = new("XAU", "XAUUSD", 1, 2, 1, 100, 100, 100000, 10000);
  private static readonly decimal[] Buy = [4303.00m, 4301.50m, 4300.00m];
  private static readonly decimal[] Ratios = [0.6m, 0.2m, 0.2m];

  private sealed class Clock
  {
    public long Now = PublishedAt;
  }

  private static string ExpiringPlan() =>
    LadderRuntimeTests.LadderPlan("BUY", Buy, Ratios, 1.0m)
      .Replace("\"expires_at\":2000000000,\"legs\"", $"\"expires_at\":{EntryExpiresAt},\"legs\"");

  private static TradePlanRuntime NewRuntime(LadderRuntimeTests.FakeStore store, Clock clock) =>
    new(
      new AutoTradeOptions(true, false, "test", 1000, "events", "zl1", Symbols: ["XAU"]),
      store,
      () => DateTimeOffset.FromUnixTimeSeconds(clock.Now),
      _ => { },
      resolveBoundSymbol: _ => Xau,
      resolveUnits: _ => (0.1m, 10m)
    );

  private static SpotPrice Quote(decimal bid, decimal ask, long at) => new("XAU", bid, ask, at);

  private static async Task Poll(TradePlanRuntime runtime, LadderRuntimeTests.FakeBroker broker, SpotPrice quote) =>
    await runtime.PollAsync(broker, Xau, quote, CancellationToken.None);

  private static LadderRuntimeTests.FakeStore StoreWith(string payload)
  {
    var store = new LadderRuntimeTests.FakeStore();
    store.Stream.Add(new TradeStreamEntry("1-0", payload));
    return store;
  }

  [Fact]
  public async Task EveryUnfilledLegIsCancelledAtEntryExpiryAndNothingIsPlacedAfterIt()
  {
    var clock = new Clock();
    var store = StoreWith(ExpiringPlan());
    var broker = new LadderRuntimeTests.FakeBroker();
    var runtime = NewRuntime(store, clock);
    await Poll(runtime, broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Equal(3, broker.Pending.Count);

    clock.Now = EntryExpiresAt - 1;
    await Poll(runtime, broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Equal(3, broker.Pending.Count);         // one second before the window closes every leg still rests
    Assert.Empty(broker.Cancelled);

    clock.Now = EntryExpiresAt;
    await Poll(runtime, broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Empty(broker.Pending);                  // at expiry every unfilled leg is withdrawn
    Assert.Equal(3, broker.Cancelled.Count);
    Assert.Empty(broker.Closed);
    Assert.Empty(broker.Market);
    Assert.Contains(store.Events, e => e.Type == "plan_expired");

    // The quote comes back into the zone later: the plan is over, nothing is placed again.
    clock.Now = EntryExpiresAt + 600;
    await Poll(runtime, broker, Quote(4302.00m, 4302.20m, clock.Now));
    Assert.Equal(3, broker.Limits.Count);
    Assert.Empty(broker.Market);
  }

  [Fact]
  public async Task APartlyFilledLadderCancelsOnlyItsUnfilledLegsAndKeepsManagingTheFilledOne()
  {
    var clock = new Clock();
    var store = StoreWith(ExpiringPlan());
    var broker = new LadderRuntimeTests.FakeBroker { MarketFillPrice = 4303.00m };
    var runtime = NewRuntime(store, clock);
    await Poll(runtime, broker, Quote(4302.80m, 4303.00m, clock.Now));   // L1 fills at market, L2 and L3 rest
    Assert.Single(broker.Market);
    Assert.Equal(2, broker.Pending.Count);

    clock.Now = EntryExpiresAt;
    await Poll(runtime, broker, Quote(4302.00m, 4302.20m, clock.Now));
    Assert.Empty(broker.Pending);                  // the two unfilled legs are withdrawn
    Assert.Equal(2, broker.Cancelled.Count);
    Assert.Empty(broker.Closed);                   // the filled position is not closed by the expiry
    Assert.Single(broker.Positions);
    Assert.DoesNotContain(store.Events, e => e.Type == "plan_expired");  // a plan with a position is not an expired plan

    // Still managed afterwards, and no leg is ever placed again.
    clock.Now = EntryExpiresAt + 300;
    await Poll(runtime, broker, Quote(4302.00m, 4302.20m, clock.Now));
    Assert.Single(broker.Market);
    Assert.Equal(2, broker.Limits.Count);
    Assert.Empty(broker.Pending);
    Assert.Single(broker.Positions);
  }

  [Fact]
  public async Task ARestartAfterTheEntryWindowStillWithdrawsTheRestingLegs()
  {
    var clock = new Clock();
    var store = StoreWith(ExpiringPlan());
    var broker = new LadderRuntimeTests.FakeBroker();
    await Poll(NewRuntime(store, clock), broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Equal(3, broker.Pending.Count);

    // The executor is down while the window closes; a fresh process starts afterwards.
    clock.Now = EntryExpiresAt + 900;
    await Poll(NewRuntime(store, clock), broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Empty(broker.Pending);
    Assert.Equal(3, broker.Cancelled.Count);
    Assert.Empty(broker.Market);
    Assert.Equal(3, broker.Limits.Count);

    // And a second restart does not resurrect anything.
    await Poll(NewRuntime(store, clock), broker, Quote(4302.00m, 4302.20m, clock.Now));
    Assert.Empty(broker.Pending);
    Assert.Equal(3, broker.Limits.Count);
    Assert.Empty(broker.Market);
  }

  [Fact]
  public async Task APlanWhoseEntryWindowAlreadyEndedBeforeItWasSeenPlacesNothing()
  {
    var clock = new Clock { Now = EntryExpiresAt + 5 };
    var store = StoreWith(ExpiringPlan());
    var broker = new LadderRuntimeTests.FakeBroker { MarketFillPrice = 4303.00m };
    await Poll(NewRuntime(store, clock), broker, Quote(4302.80m, 4303.00m, clock.Now));   // inside the zone: it would fill at market if the window were open
    Assert.Empty(broker.Market);
    Assert.Empty(broker.Limits);
    Assert.Empty(broker.Pending);
  }

  [Fact]
  public async Task AnInvalidationFromTheAnalysisEngineCancelsEveryUnfilledLegAtOnceBeforeTheWindowEnds()
  {
    var clock = new Clock();
    var store = StoreWith(ExpiringPlan());
    var broker = new LadderRuntimeTests.FakeBroker();
    var runtime = NewRuntime(store, clock);
    await Poll(runtime, broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Equal(3, broker.Pending.Count);

    clock.Now = PublishedAt + 120;                 // far inside the window
    store.Values[$"execution:plan_cancel:{PlanId}"] =
      "{\"plan_id\":\"" + PlanId + "\",\"reason\":\"opportunity_invalidated\",\"source\":\"opportunity_invalidated\",\"requested_at\":" + clock.Now + "}";
    await Poll(runtime, broker, Quote(4309.80m, 4310.00m, clock.Now));
    Assert.Empty(broker.Pending);
    Assert.Equal(3, broker.Cancelled.Count);
    Assert.Empty(broker.Market);
  }
}
