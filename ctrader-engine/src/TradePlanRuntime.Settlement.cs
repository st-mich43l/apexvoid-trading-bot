using System.Text.Json;
using System.Text.Json.Serialization;

namespace ApexVoid.CTraderFeed;

/// <summary>
/// ACC1: every closed position is settled from the broker's own closing deal - real exit price, gross, commission, swap and balance - however it was
/// closed and however the close was first booked. The queue lives in the executor's store so a restart resumes it. One lookup per loop, never while
/// another broker request holds the single in-flight slot, and each lookup keeps the deal list's 2 s timeout.
/// </summary>
public static class ExitSources
{
  public const string BrokerDeal = "broker_deal";
  public const string EstimatedQuote = "estimated_quote";
  public const string EstimatedStop = "estimated_stop";
}

public static class CloseKinds
{
  public const string StopLossOrTakeProfit = "stop_loss_or_take_profit";
  public const string Manual = "manual_or_external";
}

public sealed record SettlementEntry(
  long PositionId,
  string PlanId,
  string Symbol,
  string Direction,
  string Stream,
  long OpenedAt,
  long ClosedAt,
  // Volume the leg held; 0 for a probe (a resting order that vanished: it either never filled, or filled and closed unseen).
  long ExpectedVolume,
  decimal? EntryPrice,
  decimal? BookedExitPrice,
  string? CloseKind,
  decimal OriginalStop,
  decimal StopInForce,
  IReadOnlyList<long> GroupPositionIds,
  int Attempts = 0,
  long NextAttemptAt = 0
);

[JsonSourceGenerationOptions(PropertyNamingPolicy = JsonKnownNamingPolicy.SnakeCaseLower, DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull)]
[JsonSerializable(typeof(List<SettlementEntry>))]
internal sealed partial class SettlementJsonContext : JsonSerializerContext;

public sealed partial class TradePlanRuntime
{
  public const string SettlementQueueKey = "execution:deal_settlement_queue";
  private static readonly long[] SettlementBackoffSeconds = [10, 30, 120, 600, 1800];
  private const long SettlementRetryEverySeconds = 3600;
  public static readonly TimeSpan SettlementDeadline = TimeSpan.FromHours(24);
  // A vanished resting order with no deal this long after it was cancelled really was just cancelled.
  private const long ProbeGiveUpSeconds = 1800;
  private static string SettlementSeenKey(long positionId) => $"execution:deal_settlement_seen:{positionId}";

  private List<SettlementEntry>? _settlements;

  private static string CloseKindOf(PositionCloseReason reason) =>
    reason == PositionCloseReason.StopLossOrTakeProfit ? CloseKinds.StopLossOrTakeProfit : CloseKinds.Manual;

  // The worst source among the legs that closed in this event: one estimated leg makes the event's price an estimate.
  private static string GroupExitSource(
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    IReadOnlyList<(TradePlanLegRuntimeState Leg, PositionCloseReason Reason, decimal? ExitPrice)> reasons
  )
  {
    var sources = reasons
      .Select(item => legs.FirstOrDefault(leg => leg.LegId == item.Leg.LegId)?.ExitSource)
      .ToArray();
    if (sources.Contains(ExitSources.EstimatedStop))
    {
      return ExitSources.EstimatedStop;
    }
    return sources.Any(source => source != ExitSources.BrokerDeal) ? ExitSources.EstimatedQuote : ExitSources.BrokerDeal;
  }

  private async Task<List<SettlementEntry>> SettlementsAsync(CancellationToken cancellationToken)
  {
    if (_settlements is not null)
    {
      return _settlements;
    }
    var raw = await store.GetStringAsync(SettlementQueueKey, cancellationToken);
    try
    {
      _settlements = string.IsNullOrWhiteSpace(raw)
        ? []
        : JsonSerializer.Deserialize(raw, SettlementJsonContext.Default.ListSettlementEntry) ?? [];
    }
    catch (JsonException exception)
    {
      log($"deal_settlement queue unreadable, starting empty: {exception.Message}");
      _settlements = [];
    }
    return _settlements;
  }

  private async Task SaveSettlementsAsync(CancellationToken cancellationToken) =>
    await store.SetStringAsync(
      SettlementQueueKey,
      JsonSerializer.Serialize(await SettlementsAsync(cancellationToken), SettlementJsonContext.Default.ListSettlementEntry),
      cancellationToken
    );

  // Called on every persisted state change: a leg that closed, or a resting order that vanished without a position, is queued once.
  private async Task QueueSettlementsAsync(TradePlanRuntimeState state, CancellationToken cancellationToken)
  {
    if (!_plansById.TryGetValue(state.PlanId, out var plan))
    {
      return;
    }
    var legs = state.Legs ?? [];
    var groupPositions = legs.Where(leg => leg.BrokerPositionId is not null && leg.FilledVolume > 0)
      .Select(leg => leg.BrokerPositionId!.Value).ToArray();
    var now = clock().ToUnixTimeSeconds();
    var added = false;
    foreach (var leg in legs)
    {
      var closed = leg.BrokerPositionId is not null && leg.FilledVolume > 0 && leg.RemainingVolume <= 0;
      var vanished = leg.BrokerPositionId is null && leg.PendingPositionId is not null
        && leg.Stage is TradePlanLegStages.Cancelled or TradePlanLegStages.Expired;
      if (!closed && !vanished)
      {
        continue;
      }
      var positionId = closed ? leg.BrokerPositionId!.Value : leg.PendingPositionId!.Value;
      if (!await store.TryClaimStringAsync(SettlementSeenKey(positionId), now.ToString(), TimeSpan.FromDays(30), cancellationToken))
      {
        continue;
      }
      (await SettlementsAsync(cancellationToken)).Add(new SettlementEntry(
        positionId,
        plan.PlanId,
        plan.Symbol,
        plan.Analysis.Direction,
        IsManualPlan(plan) ? "algo_manual" : "algo_auto",
        leg.SubmittedAt ?? leg.FilledAt ?? now - 86400,
        now,
        closed ? leg.FilledVolume : 0,
        leg.FillPrice,
        leg.ExitPrice,
        leg.CloseKind,
        plan.Stop.Price,
        state.CurrentStop != 0 ? state.CurrentStop : state.GroupAbsoluteStop ?? plan.Stop.Price,
        groupPositions,
        NextAttemptAt: now + SettlementBackoffSeconds[0]
      ));
      added = true;
    }
    if (added)
    {
      await SaveSettlementsAsync(cancellationToken);
    }
  }

  /// <summary>A close the Algo Bot booked without a deal (runtime_reconcile): queue its position for the broker's figures.</summary>
  public async Task EnqueueSettlementAsync(long positionId, string planId, string symbol, string direction, string stream, CancellationToken cancellationToken)
  {
    var queue = await SettlementsAsync(cancellationToken);
    if (queue.Any(item => item.PositionId == positionId))
    {
      return;
    }
    var now = clock().ToUnixTimeSeconds();
    queue.Add(new SettlementEntry(
      positionId, planId, symbol.ToUpperInvariant(), direction.ToUpperInvariant(), stream,
      now - 7 * 86400, now, 0, null, null, null, 0m, 0m, [positionId], NextAttemptAt: now
    ));
    await SaveSettlementsAsync(cancellationToken);
  }

  /// <summary>At most one deal lookup: the oldest due entry. Does nothing while another request holds the broker slot.</summary>
  public async Task ProcessDealSettlementsAsync(ICTraderTradeClient client, CancellationToken cancellationToken)
  {
    var queue = await SettlementsAsync(cancellationToken);
    var now = clock().ToUnixTimeSeconds();
    var entry = queue.Where(item => item.NextAttemptAt <= now).OrderBy(item => item.NextAttemptAt).FirstOrDefault();
    if (entry is null || client.HasQueuedRequests)
    {
      return;
    }
    var deals = await client.GetClosingDealsAsync(
      entry.PositionId, Math.Max(0, entry.OpenedAt - 60) * 1000L, clock().ToUnixTimeMilliseconds(), cancellationToken
    );
    var closedVolume = deals.Sum(deal => deal.ClosedVolume);
    if (closedVolume > 0 && closedVolume >= entry.ExpectedVolume)
    {
      await PublishSettlementAsync(entry, deals, cancellationToken);
      queue.Remove(entry);
      await store.IncrementMetricAsync(entry.Symbol, "deal_settlement:settled", cancellationToken);
    }
    else if (entry.ExpectedVolume == 0 && closedVolume == 0 && now - entry.ClosedAt >= ProbeGiveUpSeconds)
    {
      queue.Remove(entry);
    }
    else if (now - entry.ClosedAt >= (long)SettlementDeadline.TotalSeconds)
    {
      queue.Remove(entry);
      await store.IncrementMetricAsync(entry.Symbol, "deal_settlement:failed", cancellationToken);
      log($"deal_settlement_failed group={entry.PlanId} position={entry.PositionId} attempts={entry.Attempts + 1} booked={entry.BookedExitPrice}");
      await store.PublishAutoTradeEventAsync(
        options.EventStream,
        new AutoTradeEvent(
          "position_close_settlement_failed", now, "no closing deal after 24h; the booked exit stays an estimate", entry.Symbol,
          CandidateId: entry.PlanId, GroupId: entry.PlanId, PositionId: entry.PositionId, Direction: entry.Direction, Stream: entry.Stream,
          BookedExitPrice: entry.BookedExitPrice, GroupPositionIds: entry.GroupPositionIds
        ),
        cancellationToken
      );
    }
    else
    {
      var delay = entry.Attempts < SettlementBackoffSeconds.Length - 1
        ? SettlementBackoffSeconds[entry.Attempts + 1]
        : SettlementRetryEverySeconds;
      queue[queue.IndexOf(entry)] = entry with { Attempts = entry.Attempts + 1, NextAttemptAt = now + delay };
      await store.IncrementMetricAsync(entry.Symbol, "deal_settlement:retry", cancellationToken);
    }
    await SaveSettlementsAsync(cancellationToken);
  }

  private async Task PublishSettlementAsync(SettlementEntry entry, IReadOnlyList<ClosingDeal> deals, CancellationToken cancellationToken)
  {
    var volume = deals.Sum(deal => deal.ClosedVolume);
    var exit = decimal.Round(deals.Sum(deal => deal.ExitPrice * deal.ClosedVolume) / volume, 6);
    var entryPrice = entry.EntryPrice ?? decimal.Round(deals.Sum(deal => deal.EntryPrice * deal.ClosedVolume) / volume, 6);
    var pip = PipSizeFor(entry.Symbol);
    var sign = entry.Direction == "BUY" ? 1m : -1m;
    decimal? gross = deals.All(deal => deal.GrossProfit is not null) ? deals.Sum(deal => deal.GrossProfit!.Value) : null;
    decimal? commission = deals.All(deal => deal.Commission is not null) ? deals.Sum(deal => deal.Commission!.Value) : null;
    decimal? swap = deals.All(deal => deal.Swap is not null) ? deals.Sum(deal => deal.Swap!.Value) : null;
    var net = gross is null || commission is null || swap is null ? null : gross + commission + swap;
    var last = deals.OrderByDescending(deal => deal.ExecutionTimestamp).First();
    decimal? slippage = entry.BookedExitPrice is decimal booked && pip > 0m
      ? decimal.Round((booked - exit) * sign / pip, 2)
      : null;
    // A stop-out: the broker's protective order (or a close booked as one) that exits on the loss side of the stop, or within 5 pips of it.
    decimal? stopSlippage = null;
    if (pip > 0m && entry.StopInForce > 0m && entry.CloseKind == CloseKinds.StopLossOrTakeProfit && (exit - entry.StopInForce) * sign <= 5m * pip)
    {
      stopSlippage = decimal.Round((entry.StopInForce - exit) * sign / pip, 2);
    }
    await store.PublishAutoTradeEventAsync(
      options.EventStream,
      new AutoTradeEvent(
        "position_close_settled", clock().ToUnixTimeSeconds(), "closing deal settled", entry.Symbol,
        CandidateId: entry.PlanId,
        GroupId: entry.PlanId,
        PositionId: entry.PositionId,
        Direction: entry.Direction,
        Stream: entry.Stream,
        Price: exit,
        Volume: volume,
        LegEntryPrice: entryPrice,
        StopLoss: entry.OriginalStop > 0m ? entry.OriginalStop : null,
        ExitSource: ExitSources.BrokerDeal,
        DealIds: string.Join(",", deals.Select(deal => deal.DealId)),
        GrossUsd: gross,
        CommissionUsd: commission,
        SwapUsd: swap,
        NetUsd: net,
        BalanceAfterUsd: last.BalanceAfter,
        BookedExitPrice: entry.BookedExitPrice,
        SlippagePips: slippage,
        StopSlippagePips: stopSlippage,
        PipSize: pip,
        DealTimestamp: last.ExecutionTimestamp / 1000L,
        GroupPositionIds: entry.GroupPositionIds
      ),
      cancellationToken
    );
    log(
      $"deal_settled group={entry.PlanId} position={entry.PositionId} booked={entry.BookedExitPrice} real={exit} "
      + $"slippage_pips={slippage} net_usd={net}"
    );
  }

  /// <summary>
  /// settle_history: every position with a closing deal since <paramref name="sinceUnixSeconds"/> is published as settled. Re-running it publishes the
  /// same figures again (consumers upsert by position id). A position whose plan cannot be traced is published under "unattributed:{position}".
  /// </summary>
  public async Task<int> SettleHistoryAsync(ICTraderTradeClient client, long sinceUnixSeconds, CancellationToken cancellationToken)
  {
    var nowMs = clock().ToUnixTimeMilliseconds();
    var history = await client.GetDealHistoryAsync(sinceUnixSeconds * 1000L, nowMs, cancellationToken);
    if (history.Count == 0)
    {
      log($"settle_history since={sinceUnixSeconds} positions=0");
      return 0;
    }
    // The order list is windowed to one week per request; read the whole span (and a week before it, for positions opened earlier) day by day.
    var orders = new List<HistoricalOrderMatch>();
    for (var from = (sinceUnixSeconds - 7 * 86400) * 1000L; from < nowMs; from += 86_400_000L)
    {
      orders.AddRange(await client.FindHistoricalOrdersAsync(from, Math.Min(from + 86_400_000L, nowMs), cancellationToken));
    }
    var clientOrderByPosition = orders
      .Where(order => order.PositionId is not null)
      .GroupBy(order => order.PositionId!.Value)
      .ToDictionary(group => group.Key, group => group.First().ClientOrderId);
    var planByPosition = new Dictionary<long, string>();
    foreach (var item in history)
    {
      clientOrderByPosition.TryGetValue(item.PositionId, out var clientOrderId);
      var planId = TradePlanOwnership.TryParseOwnership(null, clientOrderId)?.PlanId;
      planByPosition[item.PositionId] = planId ?? $"unattributed:{item.PositionId}";
    }
    foreach (var item in history.OrderBy(entry => entry.Closing.Max(deal => deal.ExecutionTimestamp)))
    {
      var planId = planByPosition[item.PositionId];
      var direction = item.Direction == TradeDirection.Buy ? "BUY" : "SELL";
      var symbol = (resolveSymbolName?.Invoke(item.SymbolId) ?? item.SymbolId.ToString()).ToUpperInvariant();
      await PublishSettlementAsync(
        new SettlementEntry(
          item.PositionId, planId, symbol, direction,
          planId.StartsWith("manual:", StringComparison.Ordinal) ? "algo_manual" : "algo_auto",
          item.OpenedAtMs / 1000L, item.Closing.Max(deal => deal.ExecutionTimestamp) / 1000L, 0,
          null, null, null, 0m, 0m,
          planByPosition.Where(pair => pair.Value == planId).Select(pair => pair.Key).ToArray()
        ),
        item.Closing,
        cancellationToken
      );
    }
    log($"settle_history since={sinceUnixSeconds} positions={history.Count}");
    return history.Count;
  }
}
