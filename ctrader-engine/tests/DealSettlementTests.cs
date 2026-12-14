using System.Text.Json;
using Google.Protobuf;
using Xunit;

namespace ApexVoid.CTraderFeed.Tests;

// ACC1: every closed position is booked from the broker's deal, never from the planned stop; what cannot be booked yet is queued and settled.
public class DealSettlementTests
{
  private static readonly SymbolInfo Xau = new("XAU", "XAUUSD", 1, 2, 1, 100, 100, 100000, 10000);
  private static readonly decimal[] Buy = [4303.00m, 4301.50m, 4300.00m];
  private static readonly decimal[] Ratios = [0.6m, 0.2m, 0.2m];
  private const decimal Stop = 4295.00m; // the BUY ladder plan's stop

  private sealed class Broker : ICTraderTradeClient
  {
    private long _next = 100;
    public readonly List<TradingPosition> Positions = new();
    public readonly List<TradingPendingOrder> Pending = new();
    public readonly Dictionary<long, List<ClosingDeal>> Deals = new();
    public readonly List<long> Lookups = new();
    public PositionCloseLookup Lookup = new(PositionCloseReason.Unknown);
    public Exception? AmendFailure;
    public long? AmendFailureFor;
    public readonly List<long> Amended = new();
    public bool Busy;
    bool ICTraderTradeClient.HasQueuedRequests => Busy;

    public Task<TradingAccountSnapshot> GetTradingAccountAsync(CancellationToken ct) =>
      Task.FromResult(new TradingAccountSnapshot(1, false, "trade", "full", "demo", "test", 10000m, 10000m, 0, "test"));
    public Task<IReadOnlyList<TradingPosition>> ReconcilePositionsAsync(CancellationToken ct) =>
      Task.FromResult<IReadOnlyList<TradingPosition>>(Positions.ToArray());
    public Task<IReadOnlyList<TradingPendingOrder>> ReconcilePendingOrdersAsync(CancellationToken ct) =>
      Task.FromResult<IReadOnlyList<TradingPendingOrder>>(Pending.ToArray());
    public Task<TradeExecution> PlaceMarketOrderAsync(MarketOrderRequest order, CancellationToken ct) => throw new InvalidOperationException("limits only");
    public Task<long> PlaceLimitOrderAsync(LimitOrderRequest order, CancellationToken ct)
    {
      var id = ++_next;
      // cTrader reserves the position id when the order is created.
      Pending.Add(new TradingPendingOrder(id, order.SymbolId, order.Direction, order.Volume, order.LimitPrice, order.Label, order.Comment, order.ClientOrderId, id + 5000));
      return Task.FromResult(id);
    }
    public Task CancelPendingOrderAsync(long orderId, CancellationToken ct)
    {
      if (Pending.RemoveAll(o => o.OrderId == orderId) == 0) throw new CTraderOrderNotFoundException("ORDER_NOT_FOUND");
      return Task.CompletedTask;
    }
    public Task AmendPositionStopLossAsync(long positionId, decimal stopLoss, CancellationToken ct)
    {
      if (AmendFailure is not null && (AmendFailureFor is null || AmendFailureFor == positionId)) throw AmendFailure;
      Amended.Add(positionId);
      var index = Positions.FindIndex(p => p.PositionId == positionId);
      if (index >= 0) Positions[index] = Positions[index] with { StopLoss = stopLoss };
      return Task.CompletedTask;
    }
    public Task<TradeExecution> ClosePositionAsync(long positionId, long volume, CancellationToken ct) =>
      Task.FromResult(new TradeExecution(positionId, positionId, 0m, volume));
    public Task<PositionCloseLookup> DeterminePositionCloseReasonAsync(long positionId, long openedAt, long closedAt, CancellationToken ct) =>
      Task.FromResult(Lookup);
    public readonly List<PositionDealHistory> History = new();
    public readonly List<HistoricalOrderMatch> Orders = new();
    public Task<IReadOnlyList<PositionDealHistory>> GetDealHistoryAsync(long from, long to, CancellationToken ct) =>
      Task.FromResult<IReadOnlyList<PositionDealHistory>>(History.ToArray());
    public Task<IReadOnlyList<HistoricalOrderMatch>> FindHistoricalOrdersAsync(long from, long to, CancellationToken ct) =>
      Task.FromResult<IReadOnlyList<HistoricalOrderMatch>>(Orders.ToArray());
    public Task<IReadOnlyList<ClosingDeal>> GetClosingDealsAsync(long positionId, long from, long to, CancellationToken ct)
    {
      Lookups.Add(positionId);
      return Task.FromResult<IReadOnlyList<ClosingDeal>>(Deals.GetValueOrDefault(positionId)?.ToArray() ?? []);
    }

    // The resting order fills: the broker drops it and shows a position under the reserved id.
    public TradingPosition Fill(TradingPendingOrder order)
    {
      Pending.Remove(order);
      var position = new TradingPosition(order.PositionId!.Value, order.SymbolId, order.Direction, order.Volume, order.LimitPrice, Stop, order.Label, order.Comment, order.ClientOrderId);
      Positions.Add(position);
      return position;
    }

    public void Deal(TradingPosition position, decimal exit, decimal gross) =>
      Deals[position.PositionId] = [new ClosingDeal(position.EntryPrice, exit, position.Volume, 1_720_000_100_000, 9000 + position.PositionId, gross, -0.35m, 0m, 1000m + gross)];
  }

  private sealed class Rig
  {
    public readonly LadderRuntimeTests.FakeStore Store = new();
    public readonly Broker Broker = new();
    public long Now = 1_720_000_000;
    public TradePlanRuntime Runtime;

    public Rig()
    {
      Store.Stream.Add(new TradeStreamEntry("1-0", LadderRuntimeTests.LadderPlan("BUY", Buy, Ratios, 1.0m)));
      Runtime = NewRuntime();
    }

    public TradePlanRuntime NewRuntime() => new(
      new AutoTradeOptions(true, false, "test", 1000, "events", "zl1", Symbols: ["XAU"]),
      Store,
      () => DateTimeOffset.FromUnixTimeSeconds(Now),
      _ => { },
      resolveBoundSymbol: _ => Xau,
      resolveUnits: _ => (0.1m, 10m)
    );

    public Task Poll(decimal bid, decimal ask) =>
      Runtime.PollAsync(Broker, Xau, new SpotPrice("XAU", bid, ask, Now), CancellationToken.None);

    // Plan resting, then every leg filled and adopted.
    public async Task<TradingPosition[]> FillLadder()
    {
      await Poll(4309.80m, 4310.00m);
      var positions = Broker.Pending.ToArray().Select(Broker.Fill).ToArray();
      await Poll(4299.80m, 4300.00m);
      return positions;
    }

    public AutoTradeEvent[] Events(string type) => Store.Events.Where(e => e.Type == type).ToArray();

    public Task Settle() => Runtime.ProcessDealSettlementsAsync(Broker, CancellationToken.None);

    public async Task SettleAll()
    {
      for (var i = 0; i < 10; i++)
      {
        Now += 15;
        await Settle();
      }
    }
  }

  [Fact]
  public async Task AStopOutWithTheDealAvailableIsBookedAtTheDealPriceSlippageIncluded()
  {
    var rig = new Rig();
    var positions = await rig.FillLadder();
    rig.Broker.Positions.Clear();
    rig.Broker.Lookup = new PositionCloseLookup(PositionCloseReason.StopLossOrTakeProfit, 4292.10m);
    await rig.Poll(4292.00m, 4292.20m);
    var closed = Assert.Single(rig.Events("position_closed"));
    Assert.Equal(4292.10m, closed.Price);
    Assert.Equal(ExitSources.BrokerDeal, closed.ExitSource);
  }

  [Fact]
  public async Task AStopOutWithoutTheDealIsBookedAtTheQuoteNeverAtTheStopAndThenSettled()
  {
    var rig = new Rig();
    var positions = await rig.FillLadder();
    rig.Broker.Positions.Clear(); // the news spike: the broker closed all three legs, the lookup timed out
    await rig.Poll(4291.00m, 4291.20m);
    var closed = Assert.Single(rig.Events("position_closed"));
    Assert.Equal(4291.00m, closed.Price);
    Assert.NotEqual(Stop, closed.Price);
    Assert.Equal(ExitSources.EstimatedQuote, closed.ExitSource);
    Assert.Empty(rig.Events("position_close_settled"));

    foreach (var position in positions) rig.Broker.Deal(position, 4290.40m, -40m);
    await rig.SettleAll();
    var settled = rig.Events("position_close_settled");
    Assert.Equal(3, settled.Length);
    var l1 = settled.Single(e => e.PositionId == positions[0].PositionId);
    Assert.Equal(4290.40m, l1.Price);
    Assert.Equal(4291.00m, l1.BookedExitPrice);
    Assert.Equal(6m, l1.SlippagePips); // 4291.00 booked, 4290.40 real, pip 0.1, against a BUY
    Assert.Equal(46m, l1.StopSlippagePips); // stop 4295.00, filled 4290.40
    Assert.Equal(-40m, l1.GrossUsd);
    Assert.Equal(-40.35m, l1.NetUsd);
    Assert.Equal(960m, l1.BalanceAfterUsd);
    Assert.Equal(ExitSources.BrokerDeal, l1.ExitSource);
    Assert.Equal(positions.Select(p => p.PositionId).Order(), l1.GroupPositionIds!.Order());
  }

  [Fact]
  public async Task TheQueueSurvivesARestart()
  {
    var rig = new Rig();
    var positions = await rig.FillLadder();
    rig.Broker.Positions.Clear();
    await rig.Poll(4291.00m, 4291.20m);
    foreach (var position in positions) rig.Broker.Deal(position, 4290.40m, -40m);
    rig.Runtime = rig.NewRuntime();
    await rig.SettleAll();
    Assert.Equal(3, rig.Events("position_close_settled").Length);
  }

  [Fact]
  public async Task NoLookupWhileALiveRequestWaitsAndOnlyOnePerCall()
  {
    var rig = new Rig();
    var positions = await rig.FillLadder();
    rig.Broker.Positions.Clear();
    await rig.Poll(4291.00m, 4291.20m);
    foreach (var position in positions) rig.Broker.Deal(position, 4290.40m, -40m);
    rig.Now += 60;
    rig.Broker.Busy = true;
    rig.Broker.Lookups.Clear();
    await rig.Settle();
    Assert.Empty(rig.Broker.Lookups);
    rig.Broker.Busy = false;
    await rig.Settle();
    Assert.Single(rig.Broker.Lookups);
  }

  [Fact]
  public async Task AnEstimateIsRetriedWithBackoffAndReportedAsFailedAfterADay()
  {
    var rig = new Rig();
    await rig.FillLadder();
    rig.Broker.Positions.Clear();
    await rig.Poll(4291.00m, 4291.20m);
    var started = rig.Now;
    var attemptTimes = new List<long>();
    while (rig.Now - started < 26 * 3600)
    {
      rig.Now += 5;
      var before = rig.Broker.Lookups.Count;
      await rig.Settle();
      if (rig.Broker.Lookups.Count > before && rig.Broker.Lookups[^1] == rig.Broker.Lookups[0]) attemptTimes.Add(rig.Now - started);
    }
    Assert.True(attemptTimes[0] is >= 10 and <= 20, $"first at {attemptTimes[0]}");
    Assert.True(attemptTimes[1] - attemptTimes[0] is >= 30 and <= 40);
    Assert.True(attemptTimes[2] - attemptTimes[1] is >= 120 and <= 130);
    Assert.True(attemptTimes[3] - attemptTimes[2] is >= 600 and <= 610);
    Assert.True(attemptTimes[4] - attemptTimes[3] is >= 1800 and <= 1810);
    Assert.True(attemptTimes[5] - attemptTimes[4] is >= 3600 and <= 3610);
    Assert.Equal(3, rig.Events("position_close_settlement_failed").Length);
    Assert.Empty(rig.Events("position_close_settled"));
  }

  [Fact]
  public async Task AStopAmendOnAPositionTheBrokerNoLongerHasIsHandledAndTheOtherLegsStayManaged()
  {
    var rig = new Rig();
    await rig.Poll(4309.80m, 4310.00m);
    var orders = rig.Broker.Pending.ToArray();
    var first = rig.Broker.Fill(orders[0]);
    var second = rig.Broker.Fill(orders[1]);
    rig.Broker.AmendFailure = new InvalidOperationException("cTrader order error after ProtoOAAmendPositionSLTPReq: POSITION_NOT_FOUND: Position not found with id 45337784");
    rig.Broker.AmendFailureFor = first.PositionId;
    await rig.Poll(4299.80m, 4300.00m); // must not throw
    Assert.Contains(second.PositionId, rig.Broker.Amended);
    rig.Broker.Positions.RemoveAll(p => p.PositionId == first.PositionId);
    await rig.Poll(4299.80m, 4300.00m);
    var state = rig.Store.Values["execution:plan_runtime:v8:zl1-ladder"];
    Assert.Contains($"\"BrokerPositionId\":{second.PositionId}", state);
  }

  [Fact]
  public async Task ARestingOrderThatFillsAndClosesBetweenTwoPollsIsStillSettled()
  {
    // 10 Dec 2026 13:30: four resting sell orders filled and stopped inside one poll; the books said "never filled".
    var rig = new Rig();
    await rig.Poll(4309.80m, 4310.00m);
    await rig.Poll(4309.80m, 4310.00m); // the reserved position ids are recorded from the resting orders
    var orders = rig.Broker.Pending.ToArray();
    rig.Broker.Pending.Clear();
    foreach (var order in orders)
    {
      rig.Broker.Deals[order.PositionId!.Value] = [new ClosingDeal(order.LimitPrice, 4280.00m, order.Volume, 1_720_000_100_000, 1, -20m, -0.35m, 0m, 900m)];
    }
    // The executor cancels the group (expiry): every cancel answers ORDER_NOT_FOUND.
    rig.Store.Values["execution:plan_cancel:v8:zl1-ladder"] = JsonSerializer.Serialize(new { plan_id = "v8:zl1-ladder", reason = "plan_expired", source = "plan_expired", requested_at = rig.Now });
    await rig.Poll(4309.80m, 4310.00m);
    await rig.SettleAll();
    Assert.Equal(3, rig.Events("position_close_settled").Length);
  }

  [Fact]
  public async Task SettleHistoryPublishesEveryClosedPositionUnderItsPlanAndTheSameFiguresOnASecondRun()
  {
    var rig = new Rig();
    rig.Broker.History.Add(new PositionDealHistory(501, 1, TradeDirection.Sell, 11, 1_720_000_000_000, 1200,
      [new ClosingDeal(3812.00m, 3823.00m, 1200, 1_720_000_100_000, 1, -132m, -0.35m, 0m, 900m)]));
    rig.Broker.History.Add(new PositionDealHistory(502, 1, TradeDirection.Buy, 12, 1_720_000_000_000, 100,
      [new ClosingDeal(3700.00m, 3702.00m, 100, 1_720_000_200_000, 2, 2m, -0.05m, 0m, 901.95m)]));
    rig.Broker.Orders.Add(new HistoricalOrderMatch("manual:73:0:L1", true, 501, 1, 1200));
    Assert.Equal(2, await rig.Runtime.SettleHistoryAsync(rig.Broker, 1_719_000_000, CancellationToken.None));
    Assert.Equal(2, await rig.Runtime.SettleHistoryAsync(rig.Broker, 1_719_000_000, CancellationToken.None));
    var events = rig.Events("position_close_settled");
    Assert.Equal(4, events.Length);
    Assert.Equal("manual:73:0", events[0].GroupId);
    Assert.Equal("algo_manual", events[0].Stream);
    Assert.Equal("unattributed:502", events[1].GroupId);
    Assert.Equal(events[0] with { Timestamp = events[2].Timestamp }, events[2] with { GroupPositionIds = events[0].GroupPositionIds });
  }

  [Fact]
  public void TheLibrarysUndecodedDealAndOrderResponsesAreDecoded()
  {
    var deals = new ProtoOADealListByPositionIdRes { CtidTraderAccountId = 7 };
    var orders = new ProtoOAOrderListRes { CtidTraderAccountId = 7 };
    var rawDeals = new ProtoMessage { PayloadType = (uint)deals.PayloadType, Payload = deals.ToByteString() };
    var rawOrders = new ProtoMessage { PayloadType = (uint)orders.PayloadType, Payload = orders.ToByteString() };
    // the library really does hand them through raw: this is why every lookup timed out
    Assert.Null(OpenAPI.Net.Helpers.MessageFactory.GetMessage(rawDeals));
    Assert.Null(OpenAPI.Net.Helpers.MessageFactory.GetMessage(rawOrders));
    Assert.Equal(7, Assert.IsType<ProtoOADealListByPositionIdRes>(CTraderOpenApiFeedClient.Translate(rawDeals)).CtidTraderAccountId);
    Assert.Equal(7, Assert.IsType<ProtoOAOrderListRes>(CTraderOpenApiFeedClient.Translate(rawOrders)).CtidTraderAccountId);
  }

  [Fact]
  public void ClosingDealsCarryMoneyInAccountCurrencyWithBothSidesOfTheCommission()
  {
    var opening = new ProtoOADeal { DealId = 1, PositionId = 5, FilledVolume = 1000, Commission = -30, MoneyDigits = 2, ExecutionTimestamp = 10 };
    var half = new ProtoOADeal
    {
      DealId = 2, PositionId = 5, FilledVolume = 500, Commission = -15, MoneyDigits = 2, ExecutionTimestamp = 20, ExecutionPrice = 4310,
      ClosePositionDetail = new ProtoOAClosePositionDetail { EntryPrice = 4300, ClosedVolume = 500, GrossProfit = 5000, Swap = -7, Balance = 105000, MoneyDigits = 2 },
    };
    var deal = Assert.Single(CTraderOpenApiFeedClient.ToClosingDeals([opening, half]));
    Assert.Equal(50.00m, deal.GrossProfit);
    Assert.Equal(-0.30m, deal.Commission); // 0.15 on the close plus half of the 0.30 opening
    Assert.Equal(-0.07m, deal.Swap);
    Assert.Equal(1050.00m, deal.BalanceAfter);
    Assert.Equal(2, deal.DealId);
  }
}
