using System.Globalization;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ApexVoid.CTraderFeed;

/// <summary>
/// Lazily captures one account-wide broker reconcile snapshot for one bound
/// symbol poll. A new instance is created before every per-symbol PollAsync,
/// so failures and pre-mutation data are never retained across symbols or
/// cycles. Sharing that immutable response combines submitted-leg reconcile
/// and open-position management for the symbol while keeping all broker
/// mutations on AutoTradeEngine's existing serialized gate.
/// </summary>
internal sealed class AccountReconcileSnapshotCycle(
  ICTraderTradeClient client
)
{
  private readonly object _sync = new();
  private Task<TradingReconcileSnapshot>? _snapshot;

  public Task<TradingReconcileSnapshot> GetAsync(
    CancellationToken cancellationToken
  )
  {
    cancellationToken.ThrowIfCancellationRequested();
    lock (_sync)
    {
      return _snapshot ??= client.ReconcileAccountAsync(cancellationToken);
    }
  }
}

// TradePlan broker-execution runtime (Sections F-K of the TradePlan V8 cutover):
// consumes execution:trade_plans, arms the exact declared entry, submits
// exactly what Python declared, tracks the broker-confirmed fill/targets/
// stop, and persists enough state to restore after a restart. This is the
// piece TradePlanExecutionEngine.cs's own doc comment named as "not yet
// wired... a later phase" - that phase is this file.
//
// Deliberately a separate file/class from AutoTradeEngine.cs (the session
// shell) so TradePlanExecutionEngineDependencyTests can scan every TradePlan
// runtime source file for forbidden analysis/route/stop symbols. AutoTradeEngine
// composes this class into its own RunSessionAsync loop (see
// PollTradePlansSafelyAsync) rather than this class owning its own
// session/reconcile/heartbeat loop.

public enum TradePlanRuntimeStage
{
  // Waiting for activation (e.g. market_watch quote not yet in zone) or
  // finishing a mid-ladder submit after a partial broker failure.
  Received,
  Submitting,
  Submitted,
  PartiallyOpen,
  FullyOpen,
  // Legacy synonym of FullyOpen — kept so older persisted JSON still
  // deserializes; new writes use FullyOpen / PartiallyOpen.
  Open,
  Closed,
}

public static class TradePlanRuntimeStateSchema
{
  public const int Legacy = 1;
  public const int Current = 3;
}

public static class TradePlanLegStages
{
  public const string Planned = "planned";
  public const string Submitting = "submitting";
  public const string Submitted = "submitted";
  public const string Pending = "pending";
  public const string PartiallyFilled = "partially_filled";
  public const string Filled = "filled";
  public const string Managing = "managing";
  public const string Cancelled = "cancelled";
  public const string Expired = "expired";
  public const string Rejected = "rejected";
  public const string Closed = "closed";
}

public static class TradePlanGroupStages
{
  public const string Received = "received";
  public const string Submitting = "submitting";
  public const string Submitted = "submitted";
  public const string PartiallyOpen = "partially_open";
  public const string FullyOpen = "fully_open";
  public const string Managing = "managing";
  public const string PartiallyClosed = "partially_closed";
  public const string Closed = "closed";
  public const string Rejected = "rejected";
  public const string Expired = "expired";
  public const string Cancelled = "cancelled";
  public const string RecoveryRequired = "recovery_required";
}

public sealed record TradePlanLegRuntimeState(
  string LegId,
  decimal IntendedPrice,
  decimal DeclaredRatio,
  long IntendedVolume,
  decimal IntendedLots,
  string ClientOrderId,
  long? BrokerOrderId = null,
  long? BrokerPositionId = null,
  long? SubmittedAt = null,
  long? FilledAt = null,
  decimal? FillPrice = null,
  long FilledVolume = 0,
  long RemainingVolume = 0,
  bool StopVerified = false,
  string Stage = TradePlanLegStages.Planned,
  string? LastError = null,
  int Revision = 0,
  // Set the first poll a submitted leg's BrokerOrderId is missing from the
  // broker's pending-order snapshot with no matching position yet - either
  // a same-instant fill whose position hasn't landed in this poll's
  // snapshot (self-resolves next poll), or the owner cancelled it directly
  // on the broker platform. Cleared the moment a position or the pending
  // order reappears. Only once this persists across a follow-up poll does
  // ReconcileSubmittedLegsAsync treat it as a real cancel - see the
  // 2026-08-04 incident (a manually-cancelled Flip Zone limit-ladder leg
  // left its plan stuck reporting "submitted" forever, with Telegram never
  // told anything happened).
  long? PendingGoneSinceUnixSeconds = null,
  // The position id cTrader reserved for the resting order (ACC1): a leg that fills and closes between two polls is found by it.
  long? PendingPositionId = null,
  // The exit booked when the leg closed, and where it came from; settlement compares the broker's deal against it.
  decimal? ExitPrice = null,
  string? ExitSource = null,
  string? CloseKind = null
);

public sealed record TradePlanRuntimeState(
  string PlanId,
  string ThesisId,
  string SetupId,
  string Symbol,
  string Direction,
  string EntryType,
  TradePlanRuntimeStage Stage,
  long? PositionId = null,
  IReadOnlyList<long>? PendingOrderIds = null,
  decimal? EntryFillPrice = null,
  long RemainingVolume = 0,
  decimal CurrentStop = 0,
  int NextTargetIndex = 0,
  bool BreakEvenApplied = false,
  // Highest target index that actually closed broker volume (tp_booked / final
  // TP close). Touched-but-deferred targets advance NextTargetIndex without
  // booking; BE must key off this, not NextTargetIndex alone — otherwise a
  // 0.06-lot ladder moves SL to BE after TP1 while closing nothing
  // (prod 2026-08-10: fb13be6e… deferred TP1 desired=120 step=100 then BE).
  int HighestBookedTargetIndex = -1,
  // How many of Entry.Legs (or the single single_limit leg) have already
  // been submitted to the broker and durably recorded here. Resuming from
  // this index - instead of always restarting the ladder at leg 0 - is what
  // stops a mid-ladder broker error from resubmitting an already-accepted
  // leg on the next poll (see SubmitEntryAsync).
  int SubmittedLegCount = 0,
  int SchemaVersion = TradePlanRuntimeStateSchema.Current,
  IReadOnlyList<TradePlanLegRuntimeState>? Legs = null,
  long TotalIntendedVolume = 0,
  long TotalFilledVolume = 0,
  decimal? GroupWeightedFillPrice = null,
  decimal? GroupAbsoluteStop = null,
  bool GroupStopVerified = false,
  string GroupStage = TradePlanGroupStages.Received,
  string? TerminalReason = null,
  int Revision = 0,
  // In-memory only (never persisted to Redis - just a cheap per-poll
  // cache): the reason the last pending-entry poll didn't submit
  // ("outside_zone" / "spread_exceeds_declared_limit"). Wait decisions
  // fire on every poll and are otherwise completely silent, so without
  // this the "v8 plan expired" log line can't say why a market_watch
  // entry never filled even when price genuinely returned to the zone
  // before expiry - see the live incident this fixed.
  string? LastEntryWaitReason = null,
  // In-memory only, same reasoning as LastEntryWaitReason above: set when
  // RestoreAsync grants this plan a recovery grace window (its
  // Entry.ExpiresAt had already lapsed during a restart). While true, a
  // plain "outside_zone" wait also tries the recovery catch-up check
  // (TryRecoveryCatchUpAsync) - live price traded inside the zone while
  // this process was down and left again before recovery finished is
  // otherwise unrecoverable, since a plain live-tick check has no memory
  // of price it never polled.
  bool RecoveryGraceActive = false,
  // Zone midpoint / declared limit used as exposure identity before fill.
  // Python same-direction gates must see Received/Submitted plans, not only
  // FullyOpen fills (live 2026-08-17: two GBPJPY Key Level sells published
  // 5s apart while open_position_count was still 0).
  decimal? IntendedEntryPrice = null,
  // Manual Algo only: sum over booked target slices of signed pips from the
  // leg's own fill to the real close price, times the closed volume. The
  // group-economic TP1 stop spends it as room for the runners.
  decimal BookedPipVolume = 0m
);

public sealed record TradePlanRejectionRecord(
  string StreamId,
  string? PlanId,
  string ExceptionType,
  string ReasonCode,
  int? SchemaVersion,
  string Message,
  long RejectedAt
);

public sealed record TradePlanExecutorAcknowledgement(
  string PlanId,
  string State,
  long UpdatedAt,
  string Executor,
  string? StreamId = null,
  string? ReasonCode = null
);

[JsonSourceGenerationOptions(
  PropertyNamingPolicy = JsonKnownNamingPolicy.SnakeCaseLower,
  PropertyNameCaseInsensitive = true,
  GenerationMode = JsonSourceGenerationMode.Metadata
)]
[JsonSerializable(typeof(TradePlan))]
[JsonSerializable(typeof(TradePlanRejectionRecord))]
[JsonSerializable(typeof(TradePlanExecutorAcknowledgement))]
internal sealed partial class AutoTradeJsonContext : JsonSerializerContext;

[JsonSourceGenerationOptions(
  PropertyNameCaseInsensitive = true,
  UseStringEnumConverter = true,
  GenerationMode = JsonSourceGenerationMode.Metadata
)]
[JsonSerializable(typeof(TradePlanRuntimeState))]
[JsonSerializable(typeof(TradePlanLegRuntimeState))]
[JsonSerializable(typeof(IReadOnlyList<TradePlanLegRuntimeState>))]
internal sealed partial class TradePlanStateJsonContext : JsonSerializerContext;

public static class TradePlanJson
{
  private const string SelfTestPayload = """
  {
    "version":8,
    "plan_id":"v8:self-test",
    "thesis_id":"self-test-thesis",
    "setup_id":"self-test-setup",
    "symbol":"XAU",
    "created_at":1719999600,
    "expires_at":2000000000,
    "analysis":{
      "strategy":"Contract Self Test",
      "strategy_family":"contract",
      "direction":"BUY",
      "context_timeframes":["M15"],
      "formation_timeframe":"M5",
      "confirmation_timeframe":"M1",
      "formation_bar_ts":1719999300,
      "confirmation_bar_ts":1719999600,
      "score":3.0,
      "confluence":3,
      "bias":"up",
      "regime":"trend",
      "reasons":[],
      "tags":[]
    },
    "source_structure":{
      "structure_id":"self-test-zone",
      "kind":"demand",
      "timeframe":"M5",
      "low":"4088.10",
      "high":"4090.00",
      "invalidation_price":"4082.50"
    },
    "entry":{
      "type":"market_watch",
      "expires_at":2000000000,
      "zone_low":"4088.10",
      "zone_high":"4090.00",
      "activation":"quote_inside_zone",
      "price_side":"ask",
      "max_spread_ticks":8,
      "max_slippage_ticks":10,
      "legs":[]
    },
    "stop":{
      "type":"absolute",
      "price":"4082.50",
      "source":"structure",
      "structure_id":"self-test-zone",
      "reason":"contract self test"
    },
    "targets":[
      {
        "target_id":"TP1",
        "type":"absolute",
        "price":"4096.00",
        "close_ratio":"1.0"
      }
    ],
    "risk":{
      "risk_percent":"1.0",
      "risk_multiplier":"1.0",
      "max_volume":100000,
      "max_group_risk_percent":"2.0"
    },
    "sizing": {
      "mode": "equity_table",
      "table_version": "owner_equity_v1",
      "entry_distribution": "single",
      "leg_ratios": []
    },
    "management":{
      "be_after_target_id":null,
      "be_buffer_ticks":6,
      "never_worsen_stop":true
    },
    "execution_policy":{
      "allow_market":true,
      "allow_limit":false,
      "allow_partial_fill":true,
      "cancel_on_expiry":true
    },
    "provenance":{
      "analysis_engine_version":"self-test",
      "market_map_id":"",
      "config_fingerprint":""
    }
  }
  """;

  public static TradePlan DeserializePlan(string json) =>
    JsonSerializer.Deserialize(json, AutoTradeJsonContext.Default.TradePlan)
    ?? throw new TradePlanContractException("null plan payload");

  public static string SerializePlan(TradePlan plan) =>
    JsonSerializer.Serialize(plan, AutoTradeJsonContext.Default.TradePlan);

  public static string SerializeState(TradePlanRuntimeState state) =>
    JsonSerializer.Serialize(
      state,
      TradePlanStateJsonContext.Default.TradePlanRuntimeState
    );

  public static TradePlanRuntimeState? DeserializeState(string json)
  {
    // Completely remove Armed from the runtime: rewrite legacy persisted
    // snapshots before enum deserialization.
    var normalized = json
      .Replace("\"Stage\":\"Armed\"", "\"Stage\":\"Received\"", StringComparison.Ordinal)
      .Replace("\"stage\":\"Armed\"", "\"stage\":\"Received\"", StringComparison.Ordinal);
    var state = JsonSerializer.Deserialize(
      normalized,
      TradePlanStateJsonContext.Default.TradePlanRuntimeState
    );
    return state is null ? null : MigrateRuntimeState(state);
  }

  /// <summary>
  /// Upgrades pre-Legs runtime snapshots so multi-leg reconcile/manage can
  /// run after a restart. Ambiguous pending-only legacy state is marked
  /// recovery_required rather than guessed.
  /// </summary>
  public static TradePlanRuntimeState MigrateRuntimeState(TradePlanRuntimeState state)
  {
    if (
      state.Legs is { Count: > 0 }
      && state.SchemaVersion >= TradePlanRuntimeStateSchema.Current
    )
    {
      return state.Stage == TradePlanRuntimeStage.Open
        ? state with { Stage = TradePlanRuntimeStage.FullyOpen }
        : state;
    }

    var legs = new List<TradePlanLegRuntimeState>(state.Legs ?? []);
    var groupStage = state.GroupStage;
    var terminalReason = state.TerminalReason;
    var stage = state.Stage == TradePlanRuntimeStage.Open
      ? TradePlanRuntimeStage.FullyOpen
      : state.Stage;

    if (legs.Count == 0 && state.PositionId is long positionId)
    {
      legs.Add(new TradePlanLegRuntimeState(
        LegId: "L1",
        IntendedPrice: state.EntryFillPrice ?? 0m,
        DeclaredRatio: 1m,
        IntendedVolume: state.RemainingVolume,
        IntendedLots: 0m,
        ClientOrderId: TradePlanOwnership.FormatClientOrderId(state.PlanId, "L1"),
        BrokerPositionId: positionId,
        FillPrice: state.EntryFillPrice,
        FilledVolume: state.RemainingVolume,
        RemainingVolume: state.RemainingVolume,
        StopVerified: state.GroupStopVerified,
        Stage: TradePlanLegStages.Filled
      ));
      if (
        stage is TradePlanRuntimeStage.Submitted
          or TradePlanRuntimeStage.Received
          or TradePlanRuntimeStage.Submitting
      )
      {
        stage = TradePlanRuntimeStage.FullyOpen;
      }
      groupStage = string.IsNullOrWhiteSpace(groupStage)
        || groupStage == TradePlanGroupStages.Received
          ? TradePlanGroupStages.FullyOpen
          : groupStage;
    }

    var pending = state.PendingOrderIds ?? [];
    if (
      legs.Count == 0
      && pending.Count > 1
      && legs.All(leg => string.IsNullOrWhiteSpace(leg.ClientOrderId))
    )
    {
      // Multiple pending broker orders with no leg ClientOrderId mapping —
      // cannot safely assign which pending id belongs to which declared leg.
      groupStage = TradePlanGroupStages.RecoveryRequired;
      terminalReason ??= "ambiguous_pending_without_client_order_ids";
    }
    else if (legs.Count == 0 && pending.Count == 1)
    {
      legs.Add(new TradePlanLegRuntimeState(
        LegId: "L1",
        IntendedPrice: 0m,
        DeclaredRatio: 1m,
        IntendedVolume: 0,
        IntendedLots: 0m,
        ClientOrderId: TradePlanOwnership.FormatClientOrderId(state.PlanId, "L1"),
        BrokerOrderId: pending[0],
        Stage: TradePlanLegStages.Pending
      ));
      groupStage = TradePlanGroupStages.Submitted;
    }

    var totalFilled = legs.Sum(leg => leg.FilledVolume);
    var remaining = legs.Sum(leg => leg.RemainingVolume);
    var weighted = WeightedFillPrice(legs);
    // Schema 2→3: recover HighestBookedTargetIndex after restarts. Deferred
    // TP touches advance NextTargetIndex without reducing volume; a real
    // booked partial does. Prefer the pre-migration snapshot volumes so a
    // synthetic single-leg rewrite that copies Remaining into Filled does
    // not erase evidence of earlier closes.
    var highestBooked = InferHighestBookedTargetIndex(state, legs);

    return state with
    {
      SchemaVersion = TradePlanRuntimeStateSchema.Current,
      Stage = stage,
      Legs = legs,
      TotalFilledVolume = totalFilled > 0 ? totalFilled : state.TotalFilledVolume,
      RemainingVolume = remaining > 0 ? remaining : state.RemainingVolume,
      EntryFillPrice = weighted ?? state.EntryFillPrice,
      GroupWeightedFillPrice = weighted ?? state.GroupWeightedFillPrice,
      GroupStage = groupStage,
      TerminalReason = terminalReason,
      HighestBookedTargetIndex = highestBooked,
      PositionId = state.PositionId
        ?? legs.Select(leg => leg.BrokerPositionId).FirstOrDefault(id => id is not null),
    };
  }

  /// <summary>
  /// Schema 2→3 recovery: infer the highest TP that actually closed volume.
  /// NextTargetIndex alone is not enough — deferred undersized shares advance
  /// it without booking. Closed volume is the durable signal.
  /// </summary>
  public static int InferHighestBookedTargetIndex(
    TradePlanRuntimeState state,
    IReadOnlyList<TradePlanLegRuntimeState> legs
  )
  {
    if (state.HighestBookedTargetIndex >= 0)
    {
      return state.HighestBookedTargetIndex;
    }
    var closedFromLegs = legs.Sum(leg =>
      Math.Max(0L, leg.FilledVolume - leg.RemainingVolume)
    );
    var filled = state.TotalFilledVolume > 0
      ? state.TotalFilledVolume
      : legs.Sum(leg => leg.FilledVolume);
    var remaining = state.TotalFilledVolume > 0 || state.RemainingVolume > 0
      ? state.RemainingVolume
      : legs.Sum(leg => leg.RemainingVolume);
    var closed = closedFromLegs > 0
      ? closedFromLegs
      : Math.Max(0L, filled - remaining);
    if (closed <= 0 || state.NextTargetIndex <= 0)
    {
      return -1;
    }
    return state.NextTargetIndex - 1;
  }

  public static decimal? WeightedFillPrice(
    IReadOnlyList<TradePlanLegRuntimeState> legs
  )
  {
    var filled = legs
      .Where(leg => leg.FillPrice is not null && leg.FilledVolume > 0)
      .ToArray();
    if (filled.Length == 0)
    {
      return null;
    }
    var volume = filled.Sum(leg => leg.FilledVolume);
    if (volume <= 0)
    {
      return null;
    }
    return filled.Sum(leg => leg.FillPrice!.Value * leg.FilledVolume) / volume;
  }

  public static long RelativeStopLossForEntry(
    decimal entryPrice,
    decimal groupAbsoluteStop
  ) => decimal.ToInt64(Math.Abs(entryPrice - groupAbsoluteStop) * 100_000m);

  public static string SerializeRejection(TradePlanRejectionRecord rejection) =>
    JsonSerializer.Serialize(
      rejection,
      AutoTradeJsonContext.Default.TradePlanRejectionRecord
    );

  public static string SerializeAcknowledgement(
    TradePlanExecutorAcknowledgement acknowledgement
  ) => JsonSerializer.Serialize(
    acknowledgement,
    AutoTradeJsonContext.Default.TradePlanExecutorAcknowledgement
  );

  public static void AssertContractAvailable()
  {
    var plan = DeserializePlan(SelfTestPayload);
    TradePlanValidator.Validate(plan);
  }
}

public sealed partial class TradePlanRuntime(
  AutoTradeOptions options,
  IAutoTradeStore store,
  Func<DateTimeOffset> clock,
  Action<string> log,
  Func<string, SymbolInfo?>? resolveBoundSymbol = null,
  Func<string, (decimal PipSize, decimal PipValuePerLot)>? resolveUnits = null,
  Func<string, OppositePositionPolicy?>? resolveOppositePolicy = null,
  Func<long, string?>? resolveSymbolName = null
)
{
  private readonly Dictionary<string, TradePlan> _plansById = new();
  private readonly Dictionary<string, TradePlanRuntimeState> _statesById = new();
  private bool _restored;

  // How long a recovered market_watch plan gets to see a live quote after
  // a restart, when its own declared Entry.ExpiresAt already lapsed during
  // the downtime. Deliberately short - this is a fairness grace against
  // dead time the plan never got to use, not a way to keep a stale setup
  // alive; the plan's own thesis (structure/zone) is unchanged, only the
  // deadline the outage silently ate into is restored.
  private const int RestoreExpiryGraceSeconds = 90;

  private static string FormatEventPrice(decimal price, SymbolInfo? symbol)
  {
    var digits = symbol is { Digits: > 0 } ? symbol.Digits : 2;
    return decimal.Round(price, digits, MidpointRounding.AwayFromZero)
      .ToString($"F{digits}", CultureInfo.InvariantCulture);
  }

  private static string FormatEventPrice(decimal? price, SymbolInfo? symbol) =>
    price is decimal value ? FormatEventPrice(value, symbol) : "?";

  private static string FormatEventLot(long volumeUnits, SymbolInfo? symbol)
  {
    // Owner Telegram cards must show strategy lots (0.08), never raw cTrader
    // volume units (800 when LotSize=10000).
    var lotSize = symbol is { LotSize: > 0 } ? symbol.LotSize : 10_000m;
    var lots = (decimal)volumeUnits / lotSize;
    var text = lots.ToString("0.########", CultureInfo.InvariantCulture);
    return string.IsNullOrWhiteSpace(text) ? "0" : text;
  }

  private SymbolInfo BoundSymbol(string planSymbol, SymbolInfo sessionSymbol)
  {
    if (resolveBoundSymbol is null)
    {
      return sessionSymbol;
    }
    return resolveBoundSymbol(planSymbol)
      ?? throw new InvalidOperationException(
        $"no bound broker symbol for plan symbol {planSymbol}"
      );
  }

  private (decimal PipSize, decimal PipValuePerLot) UnitsFor(string planSymbol)
  {
    if (resolveUnits is null)
    {
      return (options.PipSize, options.PipValuePerLot);
    }
    var units = resolveUnits(planSymbol);
    if (units.PipSize <= 0m || units.PipValuePerLot <= 0m)
    {
      throw new InvalidOperationException(
        $"instrument units for {planSymbol} must be positive"
      );
    }
    return units;
  }

  private decimal PipSizeFor(string planSymbol)
  {
    if (resolveUnits is null)
    {
      return options.PipSize;
    }
    var units = resolveUnits(planSymbol);
    return units.PipSize > 0m ? units.PipSize : options.PipSize;
  }

  private static bool SameInstrument(string planSymbol, SymbolInfo session) =>
    CanonicalInstrument(planSymbol) == CanonicalInstrument(session.RedisSymbol)
    || string.Equals(
      planSymbol, session.CTraderSymbol, StringComparison.OrdinalIgnoreCase
    );

  private static bool SameInstrument(string planSymbol, SpotPrice quote) =>
    CanonicalInstrument(planSymbol) == CanonicalInstrument(quote.Symbol);

  private static decimal? ExecutableQuote(TradePlan plan, SpotPrice quote)
  {
    if (!SameInstrument(plan.Symbol, quote))
    {
      return null;
    }
    return plan.Analysis.Direction == "BUY" ? quote.Bid : quote.Ask;
  }

  private static string CanonicalInstrument(string symbol)
  {
    var upper = (symbol ?? "").Trim().ToUpperInvariant();
    return upper is "XAUUSD" or "GOLD" ? "XAU" : upper;
  }

  private static bool SameInstrumentKey(string left, string right) =>
    CanonicalInstrument(left) == CanonicalInstrument(right);

  private static readonly HashSet<string> ScalpStrategies = new(
    StringComparer.OrdinalIgnoreCase
  )
  {
    "Impulse Pullback Scalp",
    "Range Scalp",
    "Impulse Retrace Scalp",
    "Momentum Chase Scalp",
    "Range Box Scalp",
    "One-Sided Range Reaction",
    "Chop Zone Reaction",
  };

  // Decided by the plan's own strategy, never by the legacy strategy_family label
  // it also carries: every strategy that label ever grouped is listed below.
  private static bool IsScalpPlan(TradePlan plan) =>
    ScalpStrategies.Contains(plan.Analysis.Strategy ?? "");

  private static decimal? IntendedEntryPriceFrom(TradePlan plan)
  {
    try
    {
      var prices = plan.Entry.EntryPrices();
      if (prices.Count == 0)
      {
        return plan.Entry.OrderPrice;
      }
      return prices.Average();
    }
    catch (TradePlanContractException)
    {
      if (plan.Entry.OrderPrice is decimal orderPrice)
      {
        return orderPrice;
      }
      if (plan.Entry.ZoneLow is decimal low && plan.Entry.ZoneHigh is decimal high)
      {
        return (low + high) / 2m;
      }
      return null;
    }
  }

  // Non-scalp may not open a second same-direction plan while another is
  // still pending or open without TP2. Pending was invisible to Python
  // exposure (live 2026-08-17 GBPJPY two Key Level sells at 215.91).
  // Incoming scalps still stack — matching evaluate_entry_against_exposure.
  private bool HasBlockingSameDirectionLivePlan(TradePlan incoming)
  {
    // PR-SW1: the swing book neither blocks nor is blocked here (one swing group per symbol is the planner's rule).
    if (IsScalpPlan(incoming) || IsManualPlan(incoming) || OppositeExposureFence.IsSwingLane(incoming.ExposureLane))
    {
      return false;
    }
    foreach (var state in _statesById.Values)
    {
      if (string.Equals(state.PlanId, incoming.PlanId, StringComparison.Ordinal))
      {
        continue;
      }
      if (state.Stage is TradePlanRuntimeStage.Closed)
      {
        continue;
      }
      if (!SameInstrumentKey(state.Symbol, incoming.Symbol))
      {
        continue;
      }
      if (!string.Equals(
        state.Direction, incoming.Analysis.Direction,
        StringComparison.OrdinalIgnoreCase
      ))
      {
        continue;
      }
      if (state.HighestBookedTargetIndex >= 1 || IsSwingPlanState(state))
      {
        continue;
      }
      return true;
    }
    return false;
  }

  private bool IsSwingPlanState(TradePlanRuntimeState state) =>
    _plansById.TryGetValue(state.PlanId, out var plan) && OppositeExposureFence.IsSwingLane(plan.ExposureLane);

  private const decimal ProtectiveStopNearPips = 5m;

  private bool LooksLikeProtectiveStopHit(
    TradePlan plan,
    TradePlanRuntimeState state,
    decimal exitEstimate
  )
  {
    var stop =
      state.CurrentStop != 0 ? state.CurrentStop
      : state.GroupAbsoluteStop ?? plan.Stop.Price;
    if (stop <= 0)
    {
      return false;
    }
    var pipSize = PipSizeFor(plan.Symbol);
    // Live quote after an SL fill often pulls back a few pips (2026-08-28
    // XAU Flip Zone: exit 4604.16 vs stop 4604.47 misread as manual).
    var tolerance = Math.Max(pipSize * ProtectiveStopNearPips, 2m * pipSize);
    return Math.Abs(exitEstimate - stop) <= tolerance;
  }

  // Live dig 2026-08-26 HFS range scalp (v8:a80bf164…): L1 SL filled, deal
  // list timed out as Unknown, and the live bid kept printing the sweep past
  // SL 4640.67. Abs-near-stop alone missed it; abs-beyond with still-open L2
  // then raised GROUP RECOVERY REQUIRED and stranded L2. A quote strictly
  // past the protective stop on the loss side is the continuing wick.
  private bool ExitBeyondProtectiveStop(
    TradePlan plan,
    TradePlanRuntimeState state,
    decimal exitEstimate
  )
  {
    var stop =
      state.CurrentStop != 0 ? state.CurrentStop
      : state.GroupAbsoluteStop ?? plan.Stop.Price;
    if (stop <= 0)
    {
      return false;
    }
    return plan.Analysis.Direction == "BUY"
      ? exitEstimate < stop
      : exitEstimate > stop;
  }

  private bool LooksLikeStopOut(
    TradePlan plan,
    TradePlanRuntimeState state,
    decimal exitEstimate
  ) =>
    LooksLikeProtectiveStopHit(plan, state, exitEstimate)
    || ExitBeyondProtectiveStop(plan, state, exitEstimate);

  private PositionCloseReason ClassifyCloseReason(
    TradePlan plan,
    TradePlanRuntimeState state,
    PositionCloseLookup lookup
  )
  {
    if (lookup.Reason != PositionCloseReason.Unknown)
    {
      if (
        lookup.Reason == PositionCloseReason.ManualOrExternalOrder
        && lookup.ExecutionPrice is decimal manualExit
        && LooksLikeProtectiveStopHit(plan, state, manualExit)
      )
      {
        return PositionCloseReason.StopLossOrTakeProfit;
      }
      return lookup.Reason;
    }
    // Promote Unknown → SL/TP only when the deal lookup recovered a real
    // execution price sitting on the protective stop. Defaulting the exit
    // FROM CurrentStop and then comparing to that same stop is a tautology
    // — manual closes near BE/trail would read as stop-outs.
    if (
      lookup.ExecutionPrice is decimal exitPrice
      && LooksLikeStopOut(plan, state, exitPrice)
    )
    {
      return PositionCloseReason.StopLossOrTakeProfit;
    }
    // After TP1 we ourselves moved the stop to BE/trail. cTrader often
    // omits the auto-generated SLTP order from the short OrderList window
    // (see DeterminePositionCloseReasonAsync), so a genuine BE fill arrives
    // as Unknown with no execution price. That is not a tautology: the
    // runner was already protected, and a manual close usually still
    // returns a Market deal + fill.
    if (
      lookup.ExecutionPrice is null
      && (state.BreakEvenApplied || state.HighestBookedTargetIndex >= 0)
    )
    {
      var stop =
        state.CurrentStop != 0 ? state.CurrentStop
        : state.GroupAbsoluteStop ?? 0m;
      if (stop > 0)
      {
        return PositionCloseReason.StopLossOrTakeProfit;
      }
    }
    return PositionCloseReason.Unknown;
  }

  private bool _staleQuoteLogged;

  private bool QuoteIsStale(SpotPrice quote)
  {
    var maximumAge = options.MaximumQuoteAgeSeconds;
    if (maximumAge <= 0 || quote.Timestamp <= 0)
    {
      return false;
    }
    var age = clock().ToUnixTimeSeconds() - quote.Timestamp;
    if (age <= maximumAge)
    {
      return false;
    }
    if (!_staleQuoteLogged)
    {
      _staleQuoteLogged = true;
      log(
        $"v8 quote stale symbol={quote.Symbol} age_s={age} max_s={maximumAge} "
        + "- no new entry until a fresh tick"
      );
    }
    return true;
  }

  private static string PlanClaimKey(string planId) => $"execution:plan_claim:{planId}";
  private static string PlanStateKey(string planId) => $"execution:plan_runtime:{planId}";
  private static string PlanRecoveryKey(string planId) =>
    $"execution:plan_recovery:{planId}";
  private static string PlanRecoveryGraceKey(string planId) =>
    $"execution:plan_recovery_grace:{planId}";
  private static string PlanExecutorStateKey(string planId) =>
    $"execution:plan_state:{planId}";
  private static string PlanOwnershipKey(string token) =>
    $"execution:plan_owner:{token}";
  private static string PlanAcknowledgementKey(string planId) =>
    $"execution:plan_ack:{planId}";
  // Python writes a cancel intent here when a Go-derived plan's
  // opportunity was invalidated/expired or its authority scope was rolled
  // back (a tombstone: it may exist before the plan does). The executor
  // reports what it did in the ack key. See docs/redis-contract.md.
  private static string PlanCancelKey(string planId) =>
    $"execution:plan_cancel:{planId}";
  private static string PlanCancelAckKey(string planId) =>
    $"execution:plan_cancel_ack:{planId}";
  private static readonly TimeSpan PlanCancelAckTtl = TimeSpan.FromDays(7);
  private static string PlanRejectionKey(string streamId) =>
    $"execution:plan_rejection:{streamId}";
  private static string TrackedPlansKey() => "execution:trade_plan_runtime_ids";
  private static string NotifyDedupKey(string planId, string eventKey) =>
    $"auto_trade:v8_notify:{planId}:{eventKey}";
  private static readonly TimeSpan NotifyDedupTtl = TimeSpan.FromDays(7);
  // How long a submitted leg's BrokerOrderId must stay missing from the
  // broker's pending-order snapshot (no matching position either) before
  // ReconcileSubmittedLegsAsync treats it as a real cancel rather than a
  // same-instant fill whose position hasn't landed in this poll yet.
  private const long OrphanPendingOrderConfirmSeconds = 10;

  public IReadOnlyCollection<TradePlanRuntimeState> TrackedStates => _statesById.Values;

  /// <summary>
  /// One poll cycle: recover state on first call, claim any newly published
  /// plans and attempt L1+L2 submission in the same cycle when executable,
  /// finish any remaining Received/Submitting work, then reconcile and
  /// manage open positions. Call once per AutoTradeEngine.RunSessionAsync
  /// loop iteration - see AutoTradeEngine.PollTradePlansAsync.
  /// </summary>
  public async Task PollAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    SpotPrice? quote,
    CancellationToken cancellationToken,
    Func<CancellationToken, Task<TradingReconcileSnapshot>>? reconcileSnapshot = null
  )
  {
    if (!_restored)
    {
      await RestoreAsync(cancellationToken);
      _restored = true;
    }
    await ReadAndArmNewPlansAsync(client, symbol, cancellationToken);
    // Before any submission and independent of the quote: a withdrawn plan
    // must not place an order, and its resting orders must come off even
    // while the feed is stale.
    await ApplyPlanCancelIntentsAsync(client, symbol, cancellationToken);
    if (quote is null)
    {
      return;
    }
    // A tick that outlived a feed stall or a reconnect must not open new risk:
    // the zone, slippage, spread and stop-geometry checks would all judge a price
    // that is no longer there. Reconciliation and management of positions already
    // open keep running exactly as before; resting orders and broker stops are
    // untouched.
    if (!QuoteIsStale(quote))
    {
      _staleQuoteLogged = false;
      await EvaluatePendingEntryPlansAsync(client, symbol, quote, cancellationToken);
    }
    await ReconcileSubmittedLegsAsync(
      client, symbol, cancellationToken, reconcileSnapshot
    );
    await ManageOpenPositionsAsync(
      client, symbol, quote, cancellationToken, reconcileSnapshot
    );
  }

  /// <summary>
  /// Adopts a broker position whose comment/ClientOrderId carries TradePlan
  /// V8 ownership into the matching tracked plan leg.
  /// Idempotent: a leg already filled on the same broker position is a no-op
  /// so reconcile ticks do not re-log or re-amend every poll.
  /// </summary>
  public Task<bool> TryAdoptBrokerPositionAsync(
    TradingPosition position,
    CancellationToken cancellationToken
  ) => TryAdoptBrokerPositionAsync(
    client: null, symbol: null, position, cancellationToken
  );

  public async Task<bool> TryAdoptBrokerPositionAsync(
    ICTraderTradeClient? client,
    SymbolInfo? symbol,
    TradingPosition position,
    CancellationToken cancellationToken
  )
  {
    if (!_restored)
    {
      await RestoreAsync(cancellationToken);
      _restored = true;
    }
    // New V8 broker identities are compact because cTrader bounds both
    // ClientOrderId and comment fields. Resolve them against the exact
    // persisted leg first; legacy full IDs still use the parser fallback.
    var exact = _statesById.Values
      .SelectMany(state => (state.Legs ?? []).Select(leg => (state, leg)))
      .FirstOrDefault(item =>
        !string.IsNullOrWhiteSpace(position.ClientOrderId)
        && string.Equals(
          item.leg.ClientOrderId, position.ClientOrderId, StringComparison.Ordinal
        )
      );
    var compact = TradePlanOwnership.TryParseCompactComment(position.Comment);
    var ownership = exact.state is not null
      ? new TradePlanOwnership.Ownership(
        exact.state.PlanId, "", exact.leg.LegId
      )
      : TradePlanOwnership.TryParseOwnership(
        position.Comment, position.ClientOrderId
      );
    if (ownership is null && compact is not null)
    {
      var mappedPlanId = await store.GetStringAsync(
        PlanOwnershipKey(compact.PlanToken), cancellationToken
      );
      if (!string.IsNullOrWhiteSpace(mappedPlanId))
      {
        ownership = new TradePlanOwnership.Ownership(
          mappedPlanId, "", compact.LegId
        );
      }
    }
    if (ownership is null)
    {
      return false;
    }
    if (!_statesById.TryGetValue(ownership.PlanId, out var state))
    {
      state = await RestoreOwnedPlanAsync(ownership.PlanId, cancellationToken);
      if (state is null)
      {
        log(
          $"v8 adopt: no tracked plan for position={position.PositionId} "
          + $"plan_id={ownership.PlanId} leg={ownership.LegId}"
        );
        return true;
      }
    }
    _plansById.TryGetValue(ownership.PlanId, out var plan);
    var existingLeg = (state.Legs ?? [])
      .FirstOrDefault(leg => leg.LegId == ownership.LegId);
    if (
      existingLeg?.BrokerPositionId is long existingPositionId
      && existingPositionId != position.PositionId
    )
    {
      // A broker may expose duplicate positions carrying the same compact
      // client identity after an old pre-persistence retry loop. Do not
      // overwrite the durable leg mapping with each duplicate; recovery
      // keeps the first position authoritative and surfaces the duplicate
      // for operator reconciliation.
      log(
        $"v8 adopt: duplicate broker position ignored position={position.PositionId} "
        + $"plan_id={ownership.PlanId} leg={ownership.LegId} "
        + $"existing_position={existingPositionId}"
      );
      return true;
    }
    if (
      existingLeg is not null
      && existingLeg.BrokerPositionId == position.PositionId
      && existingLeg.Stage is TradePlanLegStages.Filled
        or TradePlanLegStages.Managing
    )
    {
      return true;
    }
    var absoluteStop = plan?.Stop.Price
      ?? state.GroupAbsoluteStop
      ?? state.CurrentStop;
    var next = AdoptFilledLeg(
      state,
      ownership.LegId,
      position,
      absoluteStop,
      clock().ToUnixTimeSeconds()
    );
    if (client is not null && symbol is not null)
    {
      next = await AmendAndVerifyLegStopAsync(
        client, symbol, next, ownership.LegId, absoluteStop, cancellationToken
      );
    }
    await PersistStateAsync(next, cancellationToken);
    await PersistPlanExecutionStateAsync(
      ownership.PlanId, "filled", null, cancellationToken
    );
    if (plan is not null)
    {
      await PublishEntryFillProgressAsync(
        plan, state, next, symbol, cancellationToken
      );
    }
    log(
      $"v8 adopt: position={position.PositionId} plan_id={ownership.PlanId} "
      + $"leg={ownership.LegId} stage={next.Stage}"
    );
    return true;
  }

  private async Task<TradePlanRuntimeState?> RestoreOwnedPlanAsync(
    string planId,
    CancellationToken cancellationToken
  )
  {
    var planJson = await store.GetStringAsync(
      PlanRecoveryKey(planId), cancellationToken
    ) ?? await store.GetStringAsync(
      TradePlanStreamKeys.PlanKey(planId), cancellationToken
    );
    if (string.IsNullOrWhiteSpace(planJson))
    {
      return null;
    }
    try
    {
      var plan = TradePlanJson.DeserializePlan(planJson);
      if (plan is null || !string.Equals(plan.PlanId, planId, StringComparison.Ordinal))
      {
        return null;
      }
      TradePlanValidator.Validate(plan);
      _plansById[planId] = plan;
      var state = new TradePlanRuntimeState(
        plan.PlanId,
        plan.ThesisId,
        plan.SetupId,
        plan.Symbol,
        plan.Analysis.Direction,
        plan.Entry.Type,
        TradePlanRuntimeStage.Received,
        CurrentStop: plan.Stop.Price,
        GroupStage: TradePlanGroupStages.Received,
        IntendedEntryPrice: IntendedEntryPriceFrom(plan)
      );
      await PersistStateAsync(state, cancellationToken);
      log($"v8 adopt: restored forgotten plan id={planId} from durable payload");
      return state;
    }
    catch (Exception exception) when (exception is not OperationCanceledException)
    {
      log(
        $"v8 adopt: failed restoring plan id={planId} "
        + $"exception={exception.GetType().Name} message={exception.Message}"
      );
      return null;
    }
  }

  private async Task PublishEntryFillProgressAsync(
    TradePlan plan,
    TradePlanRuntimeState previous,
    TradePlanRuntimeState next,
    SymbolInfo? symbol,
    CancellationToken cancellationToken
  )
  {
    if (
      next.Stage == TradePlanRuntimeStage.FullyOpen
      && previous.Stage != TradePlanRuntimeStage.FullyOpen
    )
    {
      await PublishEventAsync(
        "order_filled",
        $"ENTRY GROUP FULLY FILLED {plan.Analysis.Direction} "
        + $"lot={FormatEventLot(next.TotalFilledVolume, symbol)} "
        + $"weighted={FormatEventPrice(next.GroupWeightedFillPrice, symbol)}",
        plan,
        cancellationToken,
        positionId: next.PositionId,
        price: next.GroupWeightedFillPrice,
        volume: next.TotalFilledVolume,
        eventKey: "entry_group_fully_filled",
        state: TradePlanGroupStages.FullyOpen
      );
      return;
    }
    if (next.TotalFilledVolume <= previous.TotalFilledVolume)
    {
      return;
    }
    var filledLegs = (next.Legs ?? [])
      .Where(leg => leg.BrokerPositionId is not null)
      .Select(leg => leg.LegId)
      .ToArray();
    var pendingLegs = (next.Legs ?? [])
      .Where(leg => leg.BrokerOrderId is not null && leg.BrokerPositionId is null)
      .Select(leg => leg.LegId)
      .ToArray();
    var pendingSuffix = pendingLegs.Length == 0
      ? ""
      : $"; {string.Join("/", pendingLegs)} still pending";
    await PublishEventAsync(
      "order_filled",
      $"ENTRY {string.Join("/", filledLegs)} FILLED "
      + $"lot={FormatEventLot(next.TotalFilledVolume, symbol)} "
      + $"@ {FormatEventPrice(next.GroupWeightedFillPrice, symbol)}"
      + pendingSuffix,
      plan,
      cancellationToken,
      positionId: next.PositionId,
      price: next.GroupWeightedFillPrice,
      volume: next.TotalFilledVolume,
      eventKey: $"entry_partial_filled_{string.Join("_", filledLegs)}",
      state: TradePlanGroupStages.PartiallyOpen
    );
  }

  private async Task RestoreAsync(CancellationToken cancellationToken)
  {
    var raw = await store.GetStringAsync(TrackedPlansKey(), cancellationToken);
    if (string.IsNullOrWhiteSpace(raw))
    {
      return;
    }
    foreach (var planId in raw.Split(',', StringSplitOptions.RemoveEmptyEntries))
    {
      var stateJson = await store.GetStringAsync(PlanStateKey(planId), cancellationToken);
      if (string.IsNullOrWhiteSpace(stateJson))
      {
        continue;
      }
      var state = TradePlanJson.DeserializeState(stateJson);
      if (state is null || state.Stage == TradePlanRuntimeStage.Closed)
      {
        continue;
      }
      _statesById[planId] = state;
      var planJson = await store.GetStringAsync(
        PlanRecoveryKey(planId), cancellationToken
      ) ?? await store.GetStringAsync(
        TradePlanStreamKeys.PlanKey(planId), cancellationToken
      );
      if (!string.IsNullOrWhiteSpace(planJson))
      {
        try
        {
          var plan = TradePlanJson.DeserializePlan(planJson);
          if (plan is not null)
          {
            var isPendingMarketWatch =
              plan.Entry.Type == TradePlanContract.EntryTypeMarketWatch
              && IsPendingEntryStage(state);
            if (
              isPendingMarketWatch
              && plan.Entry.ExpiresAt <= clock().ToUnixTimeSeconds()
              // Claim-once: a repeatedly-restarting process (the exact
              // situation this exists for) must grant the grace a single
              // time, not reset a fresh window on every restart, or a plan
              // could outlive any real deadline for as long as restarts
              // keep happening. TryClaimStringAsync is atomic (SET NX) -
              // the same idempotency guard PlanClaimKey already uses.
              && await store.TryClaimStringAsync(
                PlanRecoveryGraceKey(planId),
                "1",
                TimeSpan.FromHours(1),
                cancellationToken
              )
            )
            {
              // A deploy/restart is dead time for a market_watch plan: it's
              // evaluated once per poll against the live quote, and nothing
              // is watching while this process is down. A plan recovered
              // here whose Entry.ExpiresAt already lapsed during that gap
              // (TradePlanExecutionEngine.EvaluateEntry's plan_expired
              // check reads exactly this field) would otherwise expire on
              // the very next poll having never once seen a live quote -
              // confirmed live: price traded inside the zone while a
              // restart was in flight, and the plan died without ever
              // getting a real look. Grant one genuine grace window
              // instead so it gets an actual chance post-recovery.
              var grantedUntil = clock().ToUnixTimeSeconds()
                + RestoreExpiryGraceSeconds;
              plan = plan with {
                Entry = plan.Entry with { ExpiresAt = grantedUntil },
              };
              // Persist the extension too, not just the in-memory copy, so
              // a later restart within the same grace window still sees
              // the extended deadline rather than the original stale one.
              await store.SetStringAsync(
                PlanRecoveryKey(planId),
                TradePlanJson.SerializePlan(plan),
                cancellationToken
              );
              log(
                $"v8 restore: granted {RestoreExpiryGraceSeconds}s recovery "
                + $"grace to {planId} (entry expired during downtime)"
              );
            }
            if (isPendingMarketWatch)
            {
              // Broader than the expiry-extension branch above: the
              // "price touched the zone and left again before recovery
              // finished" incident this exists for can happen even when
              // Entry.ExpiresAt hadn't lapsed yet - the plan still had
              // runway, it just had a blind spot while this process was
              // down. Every recovered pending market_watch plan gets the
              // more lenient recovery-aware check on its next poll(s),
              // not only the ones that also needed the deadline extended.
              _statesById[planId] = state with { RecoveryGraceActive = true };
            }
            _plansById[planId] = plan;
          }
        }
        catch (JsonException)
        {
          log($"v8 restore: could not re-parse plan {planId}");
        }
      }
      log($"v8 restore: recovered {planId} at stage {state.Stage}");
    }
  }

  private async Task PersistStateAsync(
    TradePlanRuntimeState state,
    CancellationToken cancellationToken
  )
  {
    _statesById[state.PlanId] = state;
    await store.SetStringAsync(
      PlanStateKey(state.PlanId),
      TradePlanJson.SerializeState(state),
      cancellationToken
    );
    await QueueSettlementsAsync(state, cancellationToken);
    var raw = await store.GetStringAsync(TrackedPlansKey(), cancellationToken);
    var ids = string.IsNullOrWhiteSpace(raw)
      ? new HashSet<string>()
      : raw.Split(',', StringSplitOptions.RemoveEmptyEntries).ToHashSet();
    if (ids.Add(state.PlanId))
    {
      await store.SetStringAsync(
        TrackedPlansKey(), string.Join(',', ids), cancellationToken
      );
    }
  }

  private async Task ForgetPlanAsync(string planId, CancellationToken cancellationToken)
  {
    _plansById.Remove(planId);
    _statesById.Remove(planId);
    await store.DeleteStringAsync(PlanStateKey(planId), cancellationToken);
    await store.DeleteStringAsync(PlanRecoveryKey(planId), cancellationToken);
    var raw = await store.GetStringAsync(TrackedPlansKey(), cancellationToken);
    if (string.IsNullOrWhiteSpace(raw))
    {
      return;
    }
    var ids = raw.Split(',', StringSplitOptions.RemoveEmptyEntries)
      .Where(id => id != planId)
      .ToArray();
    await store.SetStringAsync(TrackedPlansKey(), string.Join(',', ids), cancellationToken);
  }

  private async Task ReadAndArmNewPlansAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    CancellationToken cancellationToken
  )
  {
    var cursor = await store.GetTradePlanCursorAsync(cancellationToken);
    var entries = await store.ReadCandidatesAsync(
      options.TradePlanStream, cursor, 20, cancellationToken
    );
    foreach (var entry in entries)
    {
      try
      {
        await ProcessTradePlanEntryAsync(
          entry, client, symbol, cancellationToken
        );
        await store.SetTradePlanCursorAsync(entry.Id, cancellationToken);
      }
      catch (OperationCanceledException)
      {
        throw;
      }
      catch (Exception exception)
      {
        log(
          "auto_trade_plan_retry "
          + $"stream_id={entry.Id} exception={exception.GetType().Name} "
          + $"message={exception.Message}"
        );
        return;
      }
    }
  }

  private async Task ProcessTradePlanEntryAsync(
    TradeStreamEntry entry,
    ICTraderTradeClient client,
    SymbolInfo symbol,
    CancellationToken cancellationToken
  )
  {
    log($"auto_trade_plan_received stream_id={entry.Id}");
    TradePlan plan;
    try
    {
      plan = TradePlanJson.DeserializePlan(entry.Payload);
      TradePlanValidator.Validate(plan);
    }
    catch (Exception exception) when (
      exception is not OperationCanceledException
    )
    {
      // Any deserialize/validate failure is a durable contract reject.
      // Narrow filters previously missed source-gen NotSupportedException /
      // FormatException and let PollAsync's outer catch abort the batch,
      // poisoning the next valid stream item until restart.
      var (planId, version) = ExtractPlanIdentity(entry.Payload);
      await PersistRejectionAsync(
        entry.Id,
        planId,
        version,
        exception,
        cancellationToken
      );
      log(
        "auto_trade_plan_rejected "
        + $"stream_id={entry.Id} plan_id={planId ?? "-"} "
        + $"reason_code=invalid_contract exception={exception.GetType().Name}"
      );
      return;
    }
    log(
      "auto_trade_plan_deserialized "
      + $"stream_id={entry.Id} plan_id={plan.PlanId} version={plan.Version}"
    );
    var claimed = await store.TryClaimStringAsync(
      PlanClaimKey(plan.PlanId),
      options.Label,
      TimeSpan.FromHours(24),
      cancellationToken
    );
    if (!claimed)
    {
      var owner = await store.GetStringAsync(
        PlanClaimKey(plan.PlanId), cancellationToken
      );
      if (owner != options.Label)
      {
        await PersistPlanExecutionStateAsync(
          plan.PlanId,
          "received",
          entry.Id,
          cancellationToken
        );
        log(
          "auto_trade_plan_duplicate "
          + $"stream_id={entry.Id} plan_id={plan.PlanId}"
        );
        return;
      }
      // P1-3: the claim already belongs to THIS executor - by construction
      // that only happens when we already began processing this exact
      // plan_id at least once before (a redelivered/retried stream entry,
      // eg. after a restart re-reads from an earlier cursor). Falling
      // through to the fresh-receive path below used to unconditionally
      // overwrite whatever real progress had already happened (a
      // submitted/filled order) with a brand-new Received state and
      // risk a duplicate broker submission. A duplicate claim must never
      // look like a normal re-receive: reconcile against whatever evidence
      // exists (in-memory state first, durable Redis state second) and
      // never proceed past this point regardless of what is found.
      var evidenceStage = _statesById.TryGetValue(plan.PlanId, out var existingState)
        ? existingState.Stage.ToString()
        : await store.GetStringAsync(PlanStateKey(plan.PlanId), cancellationToken)
          is { } restoredJson
          ? TradePlanJson.DeserializeState(restoredJson)?.Stage.ToString() ?? "unknown"
          : "no_evidence_forgotten";
      log(
        "auto_trade_plan_duplicate_claim_reconciled "
        + $"stream_id={entry.Id} plan_id={plan.PlanId} stage={evidenceStage}"
      );
      return;
    }
    // Size against the live account before announcing receipt. A sizing
    // failure here is not transient (identical guard exists in
    // EvaluatePendingEntryPlansAsync/SubmitEntryAsync).
    try
    {
      var equity = await ResolveEquityForSizingAsync(client, cancellationToken);
      log(
        $"v8 sizing pre-submit id={plan.PlanId} {EquityResolver.FormatTelemetry(equity)}"
      );
      var bound = BoundSymbol(plan.Symbol, symbol);
      var units = UnitsFor(plan.Symbol);
      var volumePlan = TradePlanExecutionEngine.CalculateVolume(
        plan, equity, units.PipSize, units.PipValuePerLot, bound
      );
      var degraded = TradePlanExecutionEngine.DegradeScalpLadderForMinVolume(
        plan, volumePlan.TotalVolume, bound
      );
      if (degraded is not null)
      {
        plan = degraded;
        await store.IncrementMetricAsync(
          plan.Symbol, "ladder_degraded_min_volume", cancellationToken
        );
        await PublishEventAsync(
          "warning",
          "Scalp 1R/2R ladder degraded to a single final target because "
            + "broker minimum volume cannot support two step-aligned exits",
          plan,
          cancellationToken,
          reasonCode: "ladder_degraded_min_volume"
        );
      }
    }
    catch (Exception exception) when (
      exception is VolumePlanningException or TradePlanContractException
    )
    {
      await PersistPlanExecutionStateAsync(
        plan.PlanId, "rejected", entry.Id, cancellationToken,
        $"sizing_failed:{exception.GetType().Name}"
      );
      await PublishEventAsync(
        "plan_rejected",
        $"TradePlan V8 rejected: {exception.Message}",
        plan,
        cancellationToken
      );
      log(
        $"v8 plan sizing rejected pre-submit id={plan.PlanId} "
        + $"stream_id={entry.Id} "
        + $"exception={exception.GetType().Name} message={exception.Message}"
      );
      return;
    }
    if (HasBlockingSameDirectionLivePlan(plan))
    {
      await PersistPlanExecutionStateAsync(
        plan.PlanId, "rejected", entry.Id, cancellationToken,
        "same_direction_live_plan"
      );
      await PublishEventAsync(
        "plan_rejected",
        "TradePlan V8 rejected: same-direction plan already live on "
          + $"{plan.Symbol} before TP2",
        plan,
        cancellationToken
      );
      log(
        "v8 plan rejected same_direction_live_plan "
          + $"id={plan.PlanId} symbol={plan.Symbol} "
          + $"direction={plan.Analysis.Direction} stream_id={entry.Id}"
      );
      return;
    }
    _plansById[plan.PlanId] = plan;
    foreach (var token in TradePlanOwnership.PlanTokens(plan.PlanId))
    {
      await store.SetStringAsync(
        PlanOwnershipKey(token), plan.PlanId, cancellationToken
      );
    }
    // Keep the executor recovery copy independent of Python's payload TTL.
    await store.SetStringAsync(
      PlanRecoveryKey(plan.PlanId), entry.Payload, cancellationToken
    );
    var state = new TradePlanRuntimeState(
      plan.PlanId,
      plan.ThesisId,
      plan.SetupId,
      plan.Symbol,
      plan.Analysis.Direction,
      plan.Entry.Type,
      TradePlanRuntimeStage.Received,
      CurrentStop: plan.Stop.Price,
      GroupStage: TradePlanGroupStages.Received,
      IntendedEntryPrice: IntendedEntryPriceFrom(plan)
    );
    await PersistStateAsync(state, cancellationToken);
    await PersistPlanExecutionStateAsync(
      plan.PlanId,
      "received",
      entry.Id,
      cancellationToken
    );
    log(
      "auto_trade_plan_received_ready "
      + $"stream_id={entry.Id} plan_id={plan.PlanId} "
      + $"entry_type={plan.Entry.Type}"
    );
    // Submission happens in EvaluatePendingEntryPlansAsync on this same
    // PollAsync cycle (after the stream-read loop) so broker errors still
    // surface to the caller instead of being swallowed as stream retries.
  }

  private async Task PersistPlanExecutionStateAsync(
    string planId,
    string state,
    string? streamId,
    CancellationToken cancellationToken,
    string? reasonCode = null
  )
  {
    var current = await store.GetStringAsync(
      PlanExecutorStateKey(planId), cancellationToken
    );
    if (
      current is not null
      && PlanStatePriority(current) > PlanStatePriority(state)
    )
    {
      return;
    }
    await store.SetStringAsync(
      PlanExecutorStateKey(planId), state, cancellationToken
    );
    await store.SetStringAsync(
      PlanAcknowledgementKey(planId),
      TradePlanJson.SerializeAcknowledgement(
        new TradePlanExecutorAcknowledgement(
          planId,
          state,
          clock().ToUnixTimeSeconds(),
          options.Label,
          streamId,
          reasonCode
        )
      ),
      cancellationToken
    );
  }

  private static int PlanStatePriority(string state) => state switch
  {
    "published" => 10,
    "received" => 20,
    "armed" => 30,
    "submitted" => 40,
    "filled" => 50,
    "managing" => 60,
    "completed" => 100,
    "rejected" or "cancelled" or "expired" => 100,
    _ => 0,
  };

  private async Task PersistRejectionAsync(
    string streamId,
    string? planId,
    int? version,
    Exception exception,
    CancellationToken cancellationToken
  )
  {
    var record = new TradePlanRejectionRecord(
      streamId,
      planId,
      exception.GetType().Name,
      "invalid_contract",
      version,
      exception.Message,
      clock().ToUnixTimeSeconds()
    );
    await store.SetStringAsync(
      PlanRejectionKey(streamId),
      TradePlanJson.SerializeRejection(record),
      cancellationToken
    );
    if (!string.IsNullOrWhiteSpace(planId))
    {
      await PersistPlanExecutionStateAsync(
        planId,
        "rejected",
        streamId,
        cancellationToken,
        "invalid_contract"
      );
    }
    await store.PublishAutoTradeEventAsync(
      options.EventStream,
      new AutoTradeEvent(
        "plan_rejected",
        record.RejectedAt,
        $"TradePlan V8 rejected: {record.Message}",
        "UNKNOWN",
        CandidateId: planId,
        ReasonCode: record.ReasonCode,
        Stream: streamId
      ),
      cancellationToken
    );
  }

  private static (string? PlanId, int? Version) ExtractPlanIdentity(string payload)
  {
    try
    {
      using var document = JsonDocument.Parse(payload);
      var root = document.RootElement;
      var planId = root.TryGetProperty("plan_id", out var id)
        ? id.GetString()
        : null;
      int? version = root.TryGetProperty("version", out var schema)
        && schema.TryGetInt32(out var parsed)
          ? parsed
          : null;
      return (planId, version);
    }
    catch (JsonException)
    {
      return (null, null);
    }
  }

  private async Task<EquityResolution> ResolveEquityForSizingAsync(
    ICTraderTradeClient client,
    CancellationToken cancellationToken
  )
  {
    var account = await client.GetTradingAccountAsync(cancellationToken);
    var reconcile = await client.ReconcileAccountAsync(cancellationToken);
    var positions = reconcile.Positions;
    var pending = reconcile.PendingOrders;
    return EquityResolver.Resolve(
      account,
      positions.Count,
      pending.Count,
      positions
    );
  }

  private Task PublishEventAsync(
    string type,
    string message,
    TradePlan plan,
    CancellationToken cancellationToken,
    long? positionId = null,
    decimal? price = null,
    int? targetPips = null,
    long? volume = null,
    string? eventKey = null,
    string? previousState = null,
    string? state = null,
    long? remainingVolume = null,
    decimal? groupRealizedPips = null,
    string? reasonCode = null,
    TradePlanRuntimeState? runtimeState = null,
    int? highestBookedTargetIndex = null,
    decimal? volumeWeightedPips = null,
    decimal? volumeWeightedRiskPips = null,
    string? exitSource = null
  ) => PublishEventCoreAsync(
    type,
    message,
    plan,
    cancellationToken,
    positionId,
    price,
    targetPips,
    volume,
    eventKey,
    previousState,
    state,
    remainingVolume,
    groupRealizedPips,
    reasonCode,
    runtimeState,
    highestBookedTargetIndex,
    volumeWeightedPips,
    volumeWeightedRiskPips,
    exitSource
  );

  private async Task PublishEventCoreAsync(
    string type,
    string message,
    TradePlan plan,
    CancellationToken cancellationToken,
    long? positionId,
    decimal? price,
    int? targetPips,
    long? volume,
    string? eventKey,
    string? previousState,
    string? state,
    long? remainingVolume,
    decimal? groupRealizedPips,
    string? reasonCode = null,
    TradePlanRuntimeState? runtimeState = null,
    int? highestBookedTargetIndex = null,
    decimal? volumeWeightedPips = null,
    decimal? volumeWeightedRiskPips = null,
    string? exitSource = null
  )
  {
    if (!string.IsNullOrWhiteSpace(eventKey))
    {
      var stamp = clock().ToUnixTimeSeconds().ToString();
      var claimed = await store.TryClaimStringAsync(
        NotifyDedupKey(plan.PlanId, eventKey),
        stamp,
        NotifyDedupTtl,
        cancellationToken
      );
      if (!claimed)
      {
        log(
          $"v8 notify dedup skipped plan_id={plan.PlanId} event_key={eventKey} type={type}"
        );
        return;
      }
    }
    bool? breakEvenApplied = null;
    decimal? plannedRewardRisk = null;
    bool? targetRoomFallbackUsed = null;
    var isTerminalClose = type is "position_closed" or "group_result";
    // R is always measured against the same fill the pips are: the group's
    // deepest fill (RISK leg included) to the ORIGINAL stop - Manual Algo's rule.
    var riskPips = isTerminalClose || type is "tp_booked" or "take_profit"
      ? GroupRiskPips(plan, runtimeState, PipSizeFor(plan.Symbol), targetPips is not null)
      : null;
    if (isTerminalClose)
    {
      breakEvenApplied = runtimeState?.BreakEvenApplied;
      plannedRewardRisk = plan.Targets.Count >= 2 ? 2.0m : 1.0m;
      targetRoomFallbackUsed = plan.Targets.Count == 1;
    }
    // Which target this event concerns (and how many the plan declares) is
    // relevant on every tp_booked/position_closed report, not only the
    // final close - a mid-trade TP hit is exactly where the card needs to
    // say "1 of 2", not just the terminal summary.
    var bookedIndex = highestBookedTargetIndex
      ?? runtimeState?.HighestBookedTargetIndex;
    await store.PublishAutoTradeEventAsync(
      options.EventStream,
      new AutoTradeEvent(
        type,
        clock().ToUnixTimeSeconds(),
        message,
        plan.Symbol,
        CandidateId: plan.PlanId,
        MatchId: plan.SetupId,
        ThesisId: plan.ThesisId,
        Setup: plan.Analysis.Strategy,
        StrategyFamily: plan.Analysis.StrategyFamily,
        Direction: plan.Analysis.Direction,
        StructuralZoneId: plan.SourceStructure.StructureId,
        EntryType: plan.Entry.Type,
        PositionId: positionId,
        Price: price,
        TargetPips: targetPips,
        Volume: volume,
        StopLoss: plan.Stop.Price,
        Stream: IsManualPlan(plan) ? "algo_manual" : "algo_auto",
        GroupId: plan.PlanId,
        PreviousState: previousState,
        State: state,
        RemainingVolume: remainingVolume,
        GroupRealizedPips: groupRealizedPips,
        ReasonCode: reasonCode
          ?? (eventKey == "group_stop_loss"
            ? "stop_loss_or_take_profit"
            : null),
        BreakEvenApplied: breakEvenApplied,
        HighestBookedTargetIndex: bookedIndex,
        VolumeWeightedPips: volumeWeightedPips,
        RiskPips: riskPips,
        VolumeWeightedRiskPips: volumeWeightedRiskPips,
        TargetsTotal: plan.Targets.Count,
        PlannedRewardRisk: plannedRewardRisk,
        TargetRoomFallbackUsed: targetRoomFallbackUsed,
        ConfluenceV1: plan.Analysis.ConfluenceV1,
        ConfluenceV2: plan.Analysis.ConfluenceV2,
        ConfluenceV2Raw: plan.Analysis.ConfluenceV2Raw,
        ConfluenceScoringVersion: plan.Analysis.ConfluenceScoringVersion,
        MathFibRatio: plan.Analysis.MathFibRatio,
        MathVelocity: plan.Analysis.MathVelocity,
        MathAcceleration: plan.Analysis.MathAcceleration,
        MathPd: plan.Analysis.MathPd,
        MathFeatureVersion: plan.Analysis.MathFeatureVersion,
        MadVersion: plan.Analysis.MadVersion,
        MadPhase: plan.Analysis.MadPhase,
        MadConfidence: plan.Analysis.MadConfidence,
        MadAffinity: plan.Analysis.MadAffinity,
        MadDirection: plan.Analysis.MadDirection,
        MadSweepSide: plan.Analysis.MadSweepSide,
        MadReclaim: plan.Analysis.MadReclaim,
        MadRangeQualityAtr: plan.Analysis.MadRangeQualityAtr,
        MadBreakDistanceAtr: plan.Analysis.MadBreakDistanceAtr,
        MadDisplacementAtr: plan.Analysis.MadDisplacementAtr,
        MadAcceptanceCloses: plan.Analysis.MadAcceptanceCloses,
        MadSweepPenetrationAtr: plan.Analysis.MadSweepPenetrationAtr,
        MadReclaimDepthAtr: plan.Analysis.MadReclaimDepthAtr,
        MadReasonCode: plan.Analysis.MadReasonCode,
        CandleVersion: plan.Analysis.CandleVersion,
        CandlePrimaryPattern: plan.Analysis.CandlePrimaryPattern,
        CandlePatterns: plan.Analysis.CandlePatterns,
        CandleFinalScore: plan.Analysis.CandleFinalScore,
        CandleBaseScore: plan.Analysis.CandleBaseScore,
        CandleSynergyBonus: plan.Analysis.CandleSynergyBonus,
        CandleRejectionScore: plan.Analysis.CandleRejectionScore,
        CandleDisplacementScore: plan.Analysis.CandleDisplacementScore,
        CandleSequenceScore: plan.Analysis.CandleSequenceScore,
        CandleBodyFraction: plan.Analysis.CandleBodyFraction,
        CandleUpperWickFraction: plan.Analysis.CandleUpperWickFraction,
        CandleLowerWickFraction: plan.Analysis.CandleLowerWickFraction,
        CandleCloseLocation: plan.Analysis.CandleCloseLocation,
        CandleBodyAtr: plan.Analysis.CandleBodyAtr,
        CandleRangeAtr: plan.Analysis.CandleRangeAtr,
        CandleSweep: plan.Analysis.CandleSweep,
        CandleSweepPenetrationAtr: plan.Analysis.CandleSweepPenetrationAtr,
        CandleReclaim: plan.Analysis.CandleReclaim,
        CandleReclaimDepthAtr: plan.Analysis.CandleReclaimDepthAtr,
        CandleEngulfing: plan.Analysis.CandleEngulfing,
        CandleDoji: plan.Analysis.CandleDoji,
        CandleCompressionScore: plan.Analysis.CandleCompressionScore,
        CandleSequenceName: plan.Analysis.CandleSequenceName,
        CandleSequenceBars: plan.Analysis.CandleSequenceBars,
        KeyLevelOpposingZoneLow: plan.Analysis.KeyLevelOpposingZoneLow,
        KeyLevelOpposingZoneHigh: plan.Analysis.KeyLevelOpposingZoneHigh,
        KeyLevelOpposingZoneSide: plan.Analysis.KeyLevelOpposingZoneSide,
        OpposingZonePresent: plan.Analysis.OpposingZonePresent,
        OpposingZoneSide: plan.Analysis.OpposingZoneSide,
        OpposingZoneLow: plan.Analysis.OpposingZoneLow,
        OpposingZoneHigh: plan.Analysis.OpposingZoneHigh,
        OpposingZoneTier: plan.Analysis.OpposingZoneTier,
        OpposingZoneScore: plan.Analysis.OpposingZoneScore,
        OpposingZoneStrength: plan.Analysis.OpposingZoneStrength,
        OpposingRawRoomPrice: plan.Analysis.OpposingRawRoomPrice,
        OpposingRoomPips: plan.Analysis.OpposingRoomPips,
        OpposingRoomAtr: plan.Analysis.OpposingRoomAtr,
        OpposingRoomR: plan.Analysis.OpposingRoomR,
        OpposingBeforeTp1: plan.Analysis.OpposingBeforeTp1,
        OpposingDisplaced: plan.Analysis.OpposingDisplaced,
        OpposingMitigated: plan.Analysis.OpposingMitigated,
        OpposingRoomPressure: plan.Analysis.OpposingRoomPressure,
        OpposingRiskScore: plan.Analysis.OpposingRiskScore,
        OpposingAction: plan.Analysis.OpposingAction,
        OpposingReasonCode: plan.Analysis.OpposingReasonCode,
        ExitSource: exitSource
      ),
      cancellationToken
    );
    if (exitSource is not null)
    {
      await store.IncrementMetricAsync(plan.Symbol, $"close_exit_source:{exitSource}", cancellationToken);
    }
  }

  private async Task EvaluatePendingEntryPlansAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    foreach (var state in _statesById.Values.Where(IsPendingEntryStage).ToArray())
    {
      if (!_plansById.TryGetValue(state.PlanId, out var plan))
      {
        continue;
      }
      if (!SameInstrument(plan.Symbol, quote))
      {
        continue;
      }
      var bound = BoundSymbol(plan.Symbol, symbol);
      await TrySubmitReceivedPlanAsync(
        client, bound, plan, state, quote, cancellationToken
      );
    }
  }

  private static bool IsPendingEntryStage(TradePlanRuntimeState state) =>
    state.Stage is TradePlanRuntimeStage.Received
      or TradePlanRuntimeStage.Submitting;

  // How far beyond the zone edge, as a FRACTION OF THE ZONE'S OWN WIDTH,
  // the current live quote may still sit and be treated as "close enough"
  // for a recovery catch-up. Scales with the zone's own thesis-derived
  // width rather than a fixed pip amount. Deliberately conservative (half
  // the zone width on each side, not the whole thing) - this exists
  // specifically because a live-tick check alone has no memory of price
  // it never polled while this process was down, and the owner explicitly
  // asked for it after price traded inside a zone entirely during a
  // restart and left again before recovery finished. The real tradeoff:
  // the eventual fill price may differ from wherever price actually was
  // during the missed touch, since only the CURRENT quote is ever used to
  // execute - this never fires an order off stale/historical data alone.
  private const decimal RecoveryCatchUpToleranceFraction = 0.5m;
  // Beyond the zone in the direction of travel (below a SELL zone, above a
  // BUY zone) is a chase, not a better price: the fill lands past the planned
  // entry with less room to the targets and a wider stop. Live 2026-09-30 a
  // SELL zone 4215.22-4216.93 filled at 4214.52 through this path. Only a
  // sliver of the zone width is tolerated on that side; the better-price side
  // keeps RecoveryCatchUpToleranceFraction.
  private const decimal RecoveryCatchUpChaseFraction = 0.1m;
  // Bars searched for a missed touch - generous relative to how long a
  // restart plausibly takes, without scanning arbitrarily far back.
  private const int RecoveryCatchUpLookbackBars = 120;

  private async Task<bool> TryRecoveryCatchUpAsync(
    TradePlan plan,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    if (plan.Entry.ZoneLow is not decimal zoneLow || plan.Entry.ZoneHigh is not decimal zoneHigh)
    {
      return false;
    }
    IReadOnlyList<OhlcBar> bars;
    try
    {
      bars = await store.ReadRecentBarsAsync(
        plan.Symbol, "M1", RecoveryCatchUpLookbackBars, cancellationToken
      );
    }
    catch (Exception exception)
    {
      // A telemetry-adjacent read must never take down live entry
      // evaluation - fall back to "no catch-up", the plan keeps waiting
      // exactly as it would have without this feature.
      log(
        $"v8 recovery catch-up read failed id={plan.PlanId} "
        + $"exception={exception.GetType().Name}"
      );
      return false;
    }
    var touchedDuringGap = bars.Any(bar =>
      bar.Timestamp >= plan.CreatedAt
      && bar.Low <= zoneHigh
      && bar.High >= zoneLow
    );
    if (!touchedDuringGap)
    {
      return false;
    }
    var currentQuote = plan.Entry.PriceSide == "ask" ? quote.Ask : quote.Bid;
    var width = zoneHigh - zoneLow;
    var betterSide = width * RecoveryCatchUpToleranceFraction;
    var chaseSide = width * RecoveryCatchUpChaseFraction;
    var isBuy = plan.Analysis.Direction == "BUY";
    var floor = zoneLow - (isBuy ? betterSide : chaseSide);
    var ceiling = zoneHigh + (isBuy ? chaseSide : betterSide);
    return currentQuote >= floor && currentQuote <= ceiling;
  }

  private async Task<string> FormatPlanExpiredMessageAsync(
    TradePlan plan,
    string waitReasonForExpiry,
    CancellationToken cancellationToken
  )
  {
    var direction = plan.Analysis.Direction;
    if (waitReasonForExpiry == "never_evaluated")
    {
      return $"TradePlan V8 expired {direction} · "
        + $"executor never evaluated a live quote ({waitReasonForExpiry})";
    }
    if (waitReasonForExpiry == "spread_exceeds_declared_limit")
    {
      return $"TradePlan V8 expired {direction} · "
        + $"spread stayed above the plan limit while waiting ({waitReasonForExpiry})";
    }
    if (waitReasonForExpiry == "slippage_exceeds_declared_limit")
    {
      return $"TradePlan V8 expired {direction} · "
        + $"quote chased past the admitted slippage budget ({waitReasonForExpiry})";
    }
    if (waitReasonForExpiry == "chase_through_target")
    {
      return $"TradePlan V8 expired {direction} · "
        + $"quote already through the first take-profit before entry ({waitReasonForExpiry})";
    }
    if (waitReasonForExpiry == "outside_zone")
    {
      var touched = await ZoneTouchedSinceCreatedAsync(plan, cancellationToken);
      if (touched)
      {
        // Live incident: SETUP FORMING card showed price already inside the
        // entry zone, then expiry said "never returned". Prefer the truthful
        // "left without a fill" copy whenever M1 evidence shows a touch.
        return $"TradePlan V8 expired {direction} · "
          + $"price left the entry zone without a fill ({waitReasonForExpiry})";
      }
      return $"TradePlan V8 expired {direction} · "
        + $"price never entered the entry zone ({waitReasonForExpiry})";
    }
    return $"TradePlan V8 expired {direction} · "
      + $"entry wait timed out ({waitReasonForExpiry})";
  }

  private async Task<bool> ZoneTouchedSinceCreatedAsync(
    TradePlan plan,
    CancellationToken cancellationToken
  )
  {
    if (plan.Entry.ZoneLow is not decimal zoneLow || plan.Entry.ZoneHigh is not decimal zoneHigh)
    {
      return false;
    }
    try
    {
      var bars = await store.ReadRecentBarsAsync(
        plan.Symbol, "M1", RecoveryCatchUpLookbackBars, cancellationToken
      );
      return bars.Any(bar =>
        bar.Timestamp >= plan.CreatedAt
        && bar.Low <= zoneHigh
        && bar.High >= zoneLow
      );
    }
    catch (Exception exception)
    {
      log(
        $"v8 expiry touch check failed id={plan.PlanId} "
        + $"exception={exception.GetType().Name}"
      );
      return false;
    }
  }

  private async Task TrySubmitReceivedPlanAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    TradePlan plan,
    TradePlanRuntimeState state,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    // Re-read from the map in case a same-poll submit already progressed.
    if (
      !_statesById.TryGetValue(state.PlanId, out var latest)
      || !IsPendingEntryStage(latest)
    )
    {
      return;
    }
    state = latest;
    var now = clock().ToUnixTimeSeconds();
    var spreadTicks = StopTrailPlanner.RequireTickSize(symbol) > 0
      ? (quote.Ask - quote.Bid) / StopTrailPlanner.RequireTickSize(symbol)
      : 0m;
    var decision = TradePlanExecutionEngine.EvaluateEntry(
      plan,
      quote.Bid,
      quote.Ask,
      spreadTicks,
      now,
      StopTrailPlanner.RequireTickSize(symbol)
    );
    if (decision.RejectReason == "plan_expired")
    {
      await PersistPlanExecutionStateAsync(
        plan.PlanId,
        "expired",
        null,
        cancellationToken,
        "plan_expired"
      );
      var waitReasonForExpiry = state.LastEntryWaitReason ?? "never_evaluated";
      // Every other terminal transition in this file (plan_rejected,
      // order_filled, position_closed, ...) publishes an event so Python
      // can resolve the forming card and the owner learns what happened.
      // This branch used to just log and forget the plan - the owner had
      // no way to tell a market_watch setup died from a stale "SETUP
      // FORMING" card short of noticing on their own and asking why.
      var expiryMessage = await FormatPlanExpiredMessageAsync(
        plan, waitReasonForExpiry, cancellationToken
      );
      await PublishEventAsync(
        "plan_expired",
        expiryMessage,
        plan,
        cancellationToken
      );
      await ForgetPlanAsync(state.PlanId, cancellationToken);
      log(
        $"v8 plan expired id={state.PlanId} "
        + $"last_wait_reason={waitReasonForExpiry}"
      );
      return;
    }
    if (!decision.ShouldSubmit)
    {
      var caughtUp = false;
      // Apply M1 missed-touch catch-up for ANY pending market_watch wait
      // on outside_zone, not only RecoveryGraceActive. Polling can miss a
      // brief overlap even without a restart (live 2026-08-05: zone
      // overlapped on M1 for ~2 minutes while last_wait_reason ended as
      // outside_zone and no order fired).
      if (
        decision.RejectReason == "outside_zone"
        && (
          plan.Entry.MaxSpreadTicks is not int maxSpread
          || spreadTicks <= maxSpread
        )
      )
      {
        caughtUp = await TryRecoveryCatchUpAsync(plan, quote, cancellationToken);
      }
      if (!caughtUp)
      {
        if (decision.RejectReason is string waitReason)
        {
          if (!string.Equals(state.LastEntryWaitReason, waitReason, StringComparison.Ordinal))
          {
            var zoneLow = plan.Entry.ZoneLow?.ToString(CultureInfo.InvariantCulture) ?? "-";
            var zoneHigh = plan.Entry.ZoneHigh?.ToString(CultureInfo.InvariantCulture) ?? "-";
            log(
              $"v8 entry wait id={plan.PlanId} reason={waitReason} "
              + $"bid={quote.Bid.ToString(CultureInfo.InvariantCulture)} "
              + $"ask={quote.Ask.ToString(CultureInfo.InvariantCulture)} "
              + $"spread_ticks={spreadTicks.ToString(CultureInfo.InvariantCulture)} "
              + $"zone={zoneLow}-{zoneHigh}"
            );
          }
          _statesById[state.PlanId] = state with { LastEntryWaitReason = waitReason };
        }
        return;
      }
      log(
        $"v8 zone catch-up: id={plan.PlanId} submitting - the zone "
        + "was touched on M1 and the live quote is still close"
      );
      state = state with { RecoveryGraceActive = false };
    }
    if (!ShouldSubmitOrders)
    {
      // DryRun / non-submitting contract mode: the plan is valid and would
      // have fired, but places no orders. Left Received so the next poll
      // re-evaluates it.
      log(
        $"v8 dry run: would submit id={plan.PlanId} entry_type={plan.Entry.Type}"
      );
      return;
    }
    // Owner /auto_pause: new orders wait (the plan stays Received and simply
    // expires if the pause outlasts it); open positions keep being managed.
    if (await IsExecutorPausedAsync(cancellationToken))
    {
      log($"v8 paused: holding id={plan.PlanId}");
      return;
    }
    // Second fence for the instrument-owned opposite-exposure rule. Runs
    // before the first broker mutation of this plan (a ladder already
    // submitting its legs is never torn down by it) and judges tracked
    // runtime state plus actual broker positions/orders, not Python's verdict.
    if (state.SubmittedLegCount == 0)
    {
      var fence = await CheckOppositeExposureAsync(
        client, symbol, plan, quote, cancellationToken
      );
      if (fence is null)
      {
        return;
      }
      if (!fence.Allowed)
      {
        await RejectForOppositeExposureAsync(
          plan, state, fence, cancellationToken
        );
        return;
      }
    }
    try
    {
      await SubmitEntryAsync(
        client, symbol, plan, state, quote, cancellationToken
      );
    }
    catch (Exception exception) when (
      exception is VolumePlanningException or TradePlanContractException
    )
    {
      await PersistPlanExecutionStateAsync(
        plan.PlanId, "rejected", null, cancellationToken,
        $"sizing_failed:{exception.GetType().Name}"
      );
      await PublishEventAsync(
        "plan_rejected",
        $"TradePlan V8 rejected: {exception.Message}",
        plan,
        cancellationToken
      );
      await ForgetPlanAsync(state.PlanId, cancellationToken);
      log(
        $"v8 plan sizing rejected id={state.PlanId} "
        + $"exception={exception.GetType().Name} message={exception.Message}"
      );
    }
  }

  // Null = could not establish broker truth this poll; the plan stays
  // Received and is retried (fail closed without rejecting).
  private async Task<OppositeExposureVerdict?> CheckOppositeExposureAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    TradePlan plan,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    // Owner-authored /algo plans are a direct instruction, not analysis
    // output: the autonomous opposite-exposure rule does not apply to them.
    if (IsManualPlan(plan) || OppositeExposureFence.IsSwingLane(plan.ExposureLane))
    {
      return OppositeExposureVerdict.Clear;
    }
    TradingReconcileSnapshot snapshot;
    try
    {
      snapshot = await client.ReconcileAccountAsync(cancellationToken);
    }
    catch (Exception exception) when (
      exception is not OperationCanceledException
    )
    {
      log(
        "v8 opposite exposure check deferred "
        + $"id={plan.PlanId} symbol={plan.Symbol} "
        + $"reason=broker_state_unavailable exception={exception.GetType().Name}"
      );
      return null;
    }
    var groups = OppositeExposureFence.CollectOppositeGroups(
      plan.Analysis.Direction,
      plan.Symbol,
      symbol.SymbolId,
      _statesById.Values.Where(item => CountsAgainstIncoming(item, plan)),
      snapshot.Positions,
      snapshot.PendingOrders,
      IsSwingPlanState
    );
    if (groups.Count == 0)
    {
      return OppositeExposureVerdict.Clear;
    }
    var policy = resolveOppositePolicy?.Invoke(plan.Symbol);
    if (policy is null)
    {
      // Opposite exposure exists but this instrument declares no policy:
      // never guess, never fall back to broker netting.
      log(
        "v8 opposite exposure policy unavailable "
        + $"id={plan.PlanId} symbol={plan.Symbol} groups={groups.Count}"
      );
      return new OppositeExposureVerdict(
        false,
        "opposite_exposure_policy_unavailable",
        $"{plan.Symbol} declares no exposure.opposite_position policy",
        groups[0]
      );
    }
    var entryReference = plan.Entry.Type is TradePlanContract.EntryTypeMarket
      or TradePlanContract.EntryTypeMarketWatch
        ? (plan.Analysis.Direction == "BUY" ? quote.Ask : quote.Bid)
        : IntendedEntryPriceFrom(plan) ?? 0m;
    return OppositeExposureFence.Evaluate(
      plan.Symbol, plan.Analysis.Direction, entryReference, groups, policy,
      plan.ExposureLane
    );
  }

  // A plan that has only been received (nothing at the broker yet) blocks an
  // incoming plan only when it arrived first - otherwise two opposite pending
  // plans would reject each other and evaluation order would pick the winner.
  // Plans with any broker footprint always count.
  private bool CountsAgainstIncoming(TradePlanRuntimeState other, TradePlan incoming)
  {
    if (string.Equals(other.PlanId, incoming.PlanId, StringComparison.Ordinal))
    {
      return false;
    }
    var hasBrokerFootprint =
      other.Stage != TradePlanRuntimeStage.Received
      || other.SubmittedLegCount > 0
      || other.TotalFilledVolume > 0;
    if (hasBrokerFootprint || !_plansById.TryGetValue(other.PlanId, out var otherPlan))
    {
      return true;
    }
    return otherPlan.CreatedAt != incoming.CreatedAt
      ? otherPlan.CreatedAt < incoming.CreatedAt
      : string.CompareOrdinal(otherPlan.PlanId, incoming.PlanId) < 0;
  }

  private async Task RejectForOppositeExposureAsync(
    TradePlan plan,
    TradePlanRuntimeState state,
    OppositeExposureVerdict verdict,
    CancellationToken cancellationToken
  )
  {
    var code = verdict.ReasonCode ?? "opposite_exposure_blocked";
    await PersistPlanExecutionStateAsync(
      plan.PlanId, "rejected", null, cancellationToken, code
    );
    await PublishEventAsync(
      "plan_rejected",
      $"TradePlan V8 rejected: {verdict.Message}",
      plan,
      cancellationToken,
      reasonCode: code
    );
    await ForgetPlanAsync(state.PlanId, cancellationToken);
    var nearest = verdict.Nearest;
    log(
      "v8 plan rejected opposite_exposure "
      + $"id={plan.PlanId} symbol={plan.Symbol} "
      + $"incoming_direction={plan.Analysis.Direction} reason_code={code} "
      + $"existing_source={nearest?.Source ?? "-"} "
      + $"existing_group={nearest?.GroupId ?? "-"} "
      + $"existing_direction={nearest?.Direction ?? "-"} "
      + $"existing_entry={nearest?.EntryPrice.ToString(CultureInfo.InvariantCulture) ?? "-"} "
      + $"distance_pips={verdict.DistancePips?.ToString("0.0", CultureInfo.InvariantCulture) ?? "-"}"
    );
  }

  // EvaluateArmedPlansAsync removed — Armed is not part of the runtime.

  private bool ShouldSubmitOrders => !options.DryRun;

  private async Task<bool> IsExecutorPausedAsync(CancellationToken cancellationToken) =>
    await store.GetStringAsync(ExecutorPausedKey, cancellationToken) == "1";

  private const string ExecutorPausedKey = "auto_trade:paused";

  private async Task SubmitEntryAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    TradePlan plan,
    TradePlanRuntimeState state,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    var equity = await ResolveEquityForSizingAsync(client, cancellationToken);
    log(
      $"v8 sizing submit id={plan.PlanId} {EquityResolver.FormatTelemetry(equity)}"
    );
    var units = UnitsFor(plan.Symbol);
    var volumePlan = TradePlanExecutionEngine.CalculateVolume(
      plan, equity, units.PipSize, units.PipValuePerLot, symbol
    );
    var direction = plan.Analysis.Direction == "BUY"
      ? TradeDirection.Buy
      : TradeDirection.Sell;
    var now = clock().ToUnixTimeSeconds();
    var absoluteStop = plan.Stop.Price;

    if (
      plan.Entry.Type is TradePlanContract.EntryTypeMarket
        or TradePlanContract.EntryTypeMarketWatch
    )
    {
      ValidateLiveMarketStopGeometry(
        plan, direction, absoluteStop, quote
      );
      const string legId = "L1";
      var entryPrice = direction == TradeDirection.Buy ? quote.Ask : quote.Bid;
      var comment = TradePlanOwnership.FormatComment(
        plan.PlanId, plan.ThesisId, legId
      );
      var clientOrderId = TradePlanOwnership.FormatClientOrderId(
        plan.PlanId, legId
      );
      var execution = await client.PlaceMarketOrderAsync(
        new MarketOrderRequest(
          symbol.SymbolId,
          direction,
          volumePlan.TotalVolume,
          TradePlanJson.RelativeStopLossForEntry(entryPrice, absoluteStop),
          options.Label,
          comment,
          clientOrderId
        ),
        cancellationToken
      );
      var lots = volumePlan.TotalVolume / (decimal)symbol.LotSize;
      var leg = new TradePlanLegRuntimeState(
        LegId: legId,
        IntendedPrice: entryPrice,
        DeclaredRatio: 1m,
        IntendedVolume: volumePlan.TotalVolume,
        IntendedLots: lots,
        ClientOrderId: clientOrderId,
        BrokerPositionId: execution.PositionId,
        SubmittedAt: now,
        FilledAt: now,
        FillPrice: execution.ExecutionPrice,
        FilledVolume: execution.ExecutedVolume,
        RemainingVolume: execution.ExecutedVolume,
        Stage: TradePlanLegStages.Filled
      );
      var next = AggregateState(
        state with
        {
          Stage = TradePlanRuntimeStage.FullyOpen,
          GroupStage = TradePlanGroupStages.FullyOpen,
          SubmittedLegCount = 1,
          TotalIntendedVolume = volumePlan.TotalVolume,
          GroupAbsoluteStop = absoluteStop,
          CurrentStop = absoluteStop,
          Legs = [leg],
        }
      );
      // The broker order is already accepted at this point. Persist the
      // accepted position before the verification/amend call so an amend
      // failure cannot replay the market order on the next poll.
      await PersistStateAsync(next, cancellationToken);
      try
      {
        next = await AmendAndVerifyLegStopAsync(
          client, symbol, next, legId, absoluteStop, cancellationToken
        );
      }
      catch (Exception exception)
      {
        log(
          $"v8 initial stop amend failed id={plan.PlanId} leg={legId} "
          + $"message={exception.Message}"
        );
      }
      await PersistStateAsync(next, cancellationToken);
      await PersistPlanExecutionStateAsync(
        plan.PlanId, "filled", null, cancellationToken
      );
      log(
        $"auto_trade_plan_submitted plan_id={plan.PlanId} "
        + $"position={execution.PositionId} "
        + $"price={execution.ExecutionPrice}"
      );
      await PublishEventAsync(
        "order_filled",
        $"ORDER FILLED {plan.Analysis.Direction} "
        + $"lot={FormatEventLot(execution.ExecutedVolume, symbol)} "
        + $"@ {FormatEventPrice(execution.ExecutionPrice, symbol)}",
        plan,
        cancellationToken,
        positionId: execution.PositionId,
        price: execution.ExecutionPrice,
        volume: execution.ExecutedVolume
      );
      return;
    }

    // single_limit, limit_ladder, market_with_limit_scale: submit every
    // declared leg. Explicit order_type (market_with_limit_scale, or
    // limit_ladder legs that declare one) bypasses marketable-limit
    // detection — L1 market / L2 limit must place exactly those order types.
    var declaredLegs = BuildDeclaredLegs(plan, volumePlan, symbol);
    if (
      plan.Entry.Type == TradePlanContract.EntryTypeMarketWithLimitScale
      && declaredLegs.Count == 1
      && (plan.Entry.Legs?.Count ?? 0) > 1
    )
    {
      // Split collapsed (undersized volume). single_market policy → 100% L1 market.
      if (
        !string.Equals(
          options.ReactionScaleInvalidPolicy,
          "single_market",
          StringComparison.OrdinalIgnoreCase
        )
      )
      {
        throw new TradePlanContractException(
          "market_with_limit_scale volume cannot cover both legs"
        );
      }
      declaredLegs =
      [
        declaredLegs[0] with
        {
          OrderType = TradePlanContract.OrderTypeMarket,
          Ratio = 1m,
        },
      ];
    }
    if (plan.Entry.RiskLeg is { } declaredRiskLeg)
    {
      // The planner owns the risk leg (price, size, whether there is one); the
      // contract validation already guarantees a multi-leg ladder and positive
      // price and lots. The executor places exactly the leg the plan declares.
      var riskLegVolume = VolumePlanner.VolumeForLots(declaredRiskLeg.Lots, symbol);
      declaredLegs =
      [
        .. declaredLegs,
        new DeclaredLeg(
          ReactionRiskLegId,
          decimal.Round(
            declaredRiskLeg.Price, symbol.Digits, MidpointRounding.AwayFromZero
          ),
          0m, // fixed size declared in lots, not a share of the plan's own
              // equity-table volume.
          riskLegVolume,
          riskLegVolume / (decimal)symbol.LotSize,
          TradePlanContract.OrderTypeLimit
        ),
      ];
    }

    var runtimeLegs = new List<TradePlanLegRuntimeState>(state.Legs ?? []);
    EnsurePlannedLegs(runtimeLegs, declaredLegs, plan);

    ValidateLiveMarketStopGeometry(
      plan, direction, absoluteStop, quote, declaredLegs
    );

    // Resume from the first leg not yet durably recorded as submitted -
    // never restart the ladder at leg 0.
    var pendingOrderIds = new List<long>(state.PendingOrderIds ?? []);
    for (var index = state.SubmittedLegCount; index < declaredLegs.Count; index++)
    {
      var declared = declaredLegs[index];
      var existing = runtimeLegs.FirstOrDefault(leg => leg.LegId == declared.LegId);
      if (
        existing is not null
        && (
          existing.BrokerPositionId is not null
          || existing.BrokerOrderId is not null
          || existing.Stage is TradePlanLegStages.Filled
            or TradePlanLegStages.Pending
            or TradePlanLegStages.Submitted
            or TradePlanLegStages.Managing
            // ZL-1: a leg the guard skipped (cancelled, never owned by the broker)
            // is a decision, not a gap: a restart never submits it under any price.
            or TradePlanLegStages.Cancelled
        )
      )
      {
        // Restart / resume: do not resubmit an already-owned leg.
        state = state with { SubmittedLegCount = index + 1 };
        await PersistStateAsync(
          AggregateState(state with { Legs = runtimeLegs }),
          cancellationToken
        );
        continue;
      }

      var legComment = TradePlanOwnership.FormatComment(
        plan.PlanId, plan.ThesisId, declared.LegId
      );
      var legClientOrderId = TradePlanOwnership.FormatClientOrderId(
        plan.PlanId, declared.LegId
      );
      // ZL-1: every leg after the first is decided on a quote that is still
      // fresh. Broker calls take time; a quote that has outlived the limit
      // is not the market any more. The ladder stays Submitting and the next
      // poll (which resumes at this leg) judges it on a fresh tick.
      if (index > state.SubmittedLegCount && QuoteIsStale(quote))
      {
        await PersistStateAsync(
          AggregateState(
            state with
            {
              Legs = runtimeLegs.ToArray(),
              PendingOrderIds = pendingOrderIds,
              Stage = TradePlanRuntimeStage.Submitting,
              GroupStage = TradePlanGroupStages.Submitting,
            }
          ),
          cancellationToken
        );
        log(
          $"v8 ladder paused on a stale quote id={plan.PlanId} next_leg={declared.LegId}"
        );
        return;
      }
      // Owner 30 Nov 2026: an XAU entry ladder (the plan declares its leg spacing) is always all of its legs, one step apart from where L1 actually
      // entered. After a market L1 fill the later entry legs are re-anchored on that fill (L2 one step, L3 two steps toward the stop); the stop never moves.
      declared = ReanchorOnMarketFill(plan, declared, index, declaredLegs, runtimeLegs, direction, absoluteStop, symbol, log);
      var useMarket = ResolveLegUsesMarket(declared, direction, quote);
      var fullVolumeLadderLeg = IsFullVolumeLadderLeg(plan, declared);
      // RC-1: a leg that fills at the market is judged on the live executable price against the declared execution ceiling, immediately before it is submitted. L1 is gated
      // by EvaluateEntry on the same quote; a later leg that would fill past the ceiling is skipped like any other leg the market has made invalid (never moved, never resized).
      var ceilingSkip = useMarket && index > 0
        && TradePlanExecutionEngine.ExceedsRiskCeiling(
          plan,
          direction == TradeDirection.Buy,
          direction == TradeDirection.Buy ? quote.Ask : quote.Bid
        )
        ? TradePlanExecutionEngine.RiskCeilingExceededAtSubmission
        : null;
      if (ceilingSkip is not null || IsGuardedLimitLeg(plan, declared, index))
      {
        var siblingPrices = runtimeLegs
          .Where(leg =>
            leg.LegId != declared.LegId
            && (
              leg.BrokerPositionId is not null
              || leg.BrokerOrderId is not null
              || leg.Stage is TradePlanLegStages.Filled
                or TradePlanLegStages.Pending
                or TradePlanLegStages.Submitted
                or TradePlanLegStages.Managing
            )
          )
          .Select(leg => leg.FillPrice ?? leg.IntendedPrice)
          .ToArray();
        var skipReason = ceilingSkip ?? TradePlanExecutionEngine.GuardRestingLeg(
          direction == TradeDirection.Buy,
          declared.Price,
          quote.Bid,
          quote.Ask,
          StopTrailPlanner.RequireTickSize(symbol),
          plan.Entry.MinLegSpacing,
          siblingPrices
        );
        if (skipReason is not null && fullVolumeLadderLeg && ceilingSkip is null)
        {
          // Owner 30 Nov 2026: an XAU entry leg is never dropped. A leg the price has already passed fills at market (at the better price); one that sits
          // near a sibling is still placed at its declared price.
          log(
            $"v8 ladder leg kept id={plan.PlanId} leg={declared.LegId} guard={skipReason} "
            + $"price={declared.Price.ToString(CultureInfo.InvariantCulture)} "
            + $"bid={quote.Bid.ToString(CultureInfo.InvariantCulture)} ask={quote.Ask.ToString(CultureInfo.InvariantCulture)} "
            + $"order={(skipReason == TradePlanExecutionEngine.LegSkippedMarketable ? "market" : "limit")}"
          );
          if (skipReason == TradePlanExecutionEngine.LegSkippedMarketable)
          {
            useMarket = true;
          }
          skipReason = null;
        }
        if (skipReason is not null)
        {
          // The price moved through this leg, or it would sit on a sibling:
          // submitting it would fill it at the current price next to the
          // others. It is skipped - never resubmitted at another price, its
          // size never moved to another leg - and the reason is persisted.
          var skipped = new TradePlanLegRuntimeState(
            LegId: declared.LegId,
            IntendedPrice: declared.Price,
            DeclaredRatio: declared.Ratio,
            IntendedVolume: declared.Volume,
            IntendedLots: declared.Lots,
            ClientOrderId: legClientOrderId,
            Stage: TradePlanLegStages.Cancelled,
            LastError: $"skipped:{skipReason}"
          );
          UpsertLeg(runtimeLegs, skipped);
          state = AggregateState(
            state with
            {
              Legs = runtimeLegs.ToArray(),
              PendingOrderIds = pendingOrderIds,
              SubmittedLegCount = index + 1,
              TotalIntendedVolume = declaredLegs.Sum(leg => leg.Volume),
              GroupAbsoluteStop = absoluteStop,
              CurrentStop = absoluteStop,
              Stage = index + 1 < declaredLegs.Count
                ? TradePlanRuntimeStage.Submitting
                : DeriveRuntimeStage(runtimeLegs),
              GroupStage = index + 1 < declaredLegs.Count
                ? TradePlanGroupStages.Submitting
                : DeriveGroupStage(runtimeLegs),
            }
          );
          await PersistStateAsync(state, cancellationToken);
          log(
            $"v8 ladder leg skipped id={plan.PlanId} leg={declared.LegId} "
            + $"reason={skipReason} price={declared.Price.ToString(CultureInfo.InvariantCulture)} "
            + $"bid={quote.Bid.ToString(CultureInfo.InvariantCulture)} "
            + $"ask={quote.Ask.ToString(CultureInfo.InvariantCulture)}"
          );
          await PublishEventAsync(
            "leg_skipped",
            $"LADDER LEG {declared.LegId} SKIPPED {plan.Analysis.Direction} "
            + $"@ {FormatEventPrice(declared.Price, symbol)}: {skipReason}",
            plan,
            cancellationToken,
            price: declared.Price,
            eventKey: $"leg_skipped_{declared.LegId}"
          );
          continue;
        }
      }
      // Market legs use the live executable quote for relative SL;
      // resting limits use their declared limit price.
      var relativeEntry = useMarket
        ? (direction == TradeDirection.Buy ? quote.Ask : quote.Bid)
        : declared.Price;
      var relativeStop = TradePlanJson.RelativeStopLossForEntry(
        relativeEntry, absoluteStop
      );

      TradePlanLegRuntimeState updatedLeg;
      if (useMarket)
      {
        var execution = await client.PlaceMarketOrderAsync(
          new MarketOrderRequest(
            symbol.SymbolId,
            direction,
            declared.Volume,
            relativeStop,
            options.Label,
            legComment,
            legClientOrderId
          ),
          cancellationToken
        );
        updatedLeg = new TradePlanLegRuntimeState(
          LegId: declared.LegId,
          IntendedPrice: declared.Price,
          DeclaredRatio: declared.Ratio,
          IntendedVolume: declared.Volume,
          IntendedLots: declared.Lots,
          ClientOrderId: legClientOrderId,
          BrokerPositionId: execution.PositionId,
          SubmittedAt: now,
          FilledAt: now,
          FillPrice: execution.ExecutionPrice,
          FilledVolume: execution.ExecutedVolume,
          RemainingVolume: execution.ExecutedVolume,
          Stage: TradePlanLegStages.Filled
        );
      }
      else
      {
        var orderId = await client.PlaceLimitOrderAsync(
          new LimitOrderRequest(
            symbol.SymbolId,
            direction,
            declared.Volume,
            declared.Price,
            relativeStop,
            options.Label,
            legComment,
            legClientOrderId
          ),
          cancellationToken
        );
        pendingOrderIds.Add(orderId);
        updatedLeg = new TradePlanLegRuntimeState(
          LegId: declared.LegId,
          IntendedPrice: declared.Price,
          DeclaredRatio: declared.Ratio,
          IntendedVolume: declared.Volume,
          IntendedLots: declared.Lots,
          ClientOrderId: legClientOrderId,
          BrokerOrderId: orderId,
          SubmittedAt: now,
          Stage: TradePlanLegStages.Pending
        );
      }

      UpsertLeg(runtimeLegs, updatedLeg);
      state = AggregateState(
        state with
        {
          Legs = runtimeLegs.ToArray(),
          PendingOrderIds = pendingOrderIds,
          SubmittedLegCount = index + 1,
          TotalIntendedVolume = declaredLegs.Sum(leg => leg.Volume),
          GroupAbsoluteStop = absoluteStop,
          CurrentStop = absoluteStop,
          // Stay Submitting until every declared leg has been attempted so
          // the next poll can finish a mid-ladder failure.
          Stage = index + 1 < declaredLegs.Count
            ? TradePlanRuntimeStage.Submitting
            : DeriveRuntimeStage(runtimeLegs),
          GroupStage = index + 1 < declaredLegs.Count
            ? TradePlanGroupStages.Submitting
            : DeriveGroupStage(runtimeLegs),
        }
      );
      if (updatedLeg.BrokerPositionId is not null)
      {
        // The market order has already been accepted. Save the broker
        // position and SubmittedLegCount before touching its stop so an
        // amend rejection cannot cause this leg to be submitted again.
        await PersistStateAsync(state, cancellationToken);
        try
        {
          state = await AmendAndVerifyLegStopAsync(
            client, symbol, state, updatedLeg.LegId, absoluteStop, cancellationToken
          );
        }
        catch (Exception exception)
        {
          log(
            $"v8 initial stop amend failed id={plan.PlanId} "
            + $"leg={updatedLeg.LegId} message={exception.Message}"
          );
        }
        // AmendAndVerify rewrites Legs (StopVerified); keep the local list
        // in sync so the post-loop AggregateState does not clobber it.
        runtimeLegs = (state.Legs ?? []).ToList();
      }
      await PersistStateAsync(state, cancellationToken);
    }

    state = AggregateState(
      state with
      {
        Legs = runtimeLegs.ToArray(),
        PendingOrderIds = pendingOrderIds,
        Stage = DeriveRuntimeStage(runtimeLegs),
        GroupStage = DeriveGroupStage(runtimeLegs),
        TotalIntendedVolume = declaredLegs.Sum(leg => leg.Volume),
        GroupAbsoluteStop = absoluteStop,
      }
    );
    await PersistStateAsync(state, cancellationToken);
    var filledVolume = state.TotalFilledVolume;
    if (pendingOrderIds.Count == 0 && filledVolume == 0)
    {
      // ZL-1: every leg was skipped (the price had moved through all of them):
      // nothing was ordered and nothing filled. That is a rejection with its
      // reason, not a "filled" plan.
      await PersistPlanExecutionStateAsync(
        plan.PlanId, "rejected", null, cancellationToken, "all_ladder_legs_skipped"
      );
      log($"v8 ladder skipped entirely id={plan.PlanId}");
      return;
    }
    await PersistPlanExecutionStateAsync(
      plan.PlanId,
      pendingOrderIds.Count == 0 ? "filled" : "submitted",
      null,
      cancellationToken
    );
    log(
      $"auto_trade_plan_submitted plan_id={plan.PlanId} legs={declaredLegs.Count} "
      + $"filled_volume={filledVolume} pending_legs={pendingOrderIds.Count}"
    );
    if (filledVolume > 0 && pendingOrderIds.Count == 0)
    {
      await PublishEventAsync(
        "order_filled",
        $"ENTRY GROUP FULLY FILLED {plan.Analysis.Direction} "
        + $"lot={FormatEventLot(filledVolume, symbol)} "
        + $"weighted={FormatEventPrice(state.GroupWeightedFillPrice, symbol)}",
        plan,
        cancellationToken,
        positionId: state.PositionId,
        price: state.GroupWeightedFillPrice,
        volume: filledVolume,
        eventKey: "entry_group_fully_filled",
        state: TradePlanGroupStages.FullyOpen
      );
    }
    else if (filledVolume > 0)
    {
      var filledLegs = (state.Legs ?? [])
        .Where(leg => leg.BrokerPositionId is not null)
        .Select(leg => leg.LegId)
        .ToArray();
      var pendingLegs = (state.Legs ?? [])
        .Where(leg => leg.BrokerOrderId is not null && leg.BrokerPositionId is null)
        .Select(leg => leg.LegId)
        .ToArray();
      await PublishEventAsync(
        "order_filled",
        $"ENTRY {string.Join("/", filledLegs)} FILLED lot={FormatEventLot(filledVolume, symbol)} "
        + $"@ {FormatEventPrice(state.GroupWeightedFillPrice, symbol)}; "
        + $"{string.Join("/", pendingLegs)} still pending",
        plan,
        cancellationToken,
        positionId: state.PositionId,
        price: state.GroupWeightedFillPrice,
        volume: filledVolume,
        eventKey: $"entry_partial_filled_{string.Join("_", filledLegs)}",
        state: TradePlanGroupStages.PartiallyOpen
      );
    }
    if (pendingOrderIds.Count > 0 || filledVolume == 0)
    {
      var legVolumes = (state.Legs ?? [])
        .Select(leg => $"{leg.LegId}={leg.IntendedVolume}")
        .ToArray();
      await PublishEventAsync(
        "v8_order_submitted",
        $"ORDERS SUBMITTED {plan.Analysis.Direction} "
        + $"{string.Join(" ", legVolumes)} "
        + $"(pending={pendingOrderIds.Count})",
        plan,
        cancellationToken,
        volume: state.TotalIntendedVolume,
        eventKey: "orders_submitted",
        state: TradePlanGroupStages.Submitted
      );
    }
  }

  private async Task ReconcileSubmittedLegsAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    CancellationToken cancellationToken,
    Func<CancellationToken, Task<TradingReconcileSnapshot>>? reconcileSnapshot
  )
  {
    // _statesById is account-wide. Filter to this bound runtime before the
    // lazy snapshot is touched, otherwise every idle FX target repeats a
    // full account reconcile merely because XAU has a submitted plan.
    var candidates = _statesById.Values
      .Where(state =>
        NeedsSubmittedReconcile(state)
        && _plansById.TryGetValue(state.PlanId, out var plan)
        && SameInstrument(plan.Symbol, symbol)
      )
      .ToArray();
    if (candidates.Length == 0)
    {
      return;
    }
    var reconcile = reconcileSnapshot is null
      ? await client.ReconcileAccountAsync(cancellationToken)
      : await reconcileSnapshot(cancellationToken);
    var positions = reconcile.Positions;
    var pending = reconcile.PendingOrders;
    var pendingById = pending.ToDictionary(order => order.OrderId);
    var positionsById = positions.ToDictionary(position => position.PositionId);
    var now = clock().ToUnixTimeSeconds();

    foreach (var initial in candidates)
    {
      if (!_plansById.TryGetValue(initial.PlanId, out var plan))
      {
        continue;
      }
      var state = initial;
      var legs = (state.Legs ?? []).ToList();
      if (legs.Count == 0)
      {
        continue;
      }
      var absoluteStop = plan.Stop.Price;
      var changed = false;
      IReadOnlyList<HistoricalOrderMatch>? historicalOrders = null;
      var historicalOrderLookupFailed = false;

      // Match broker positions onto legs via ownership tokens.
      foreach (var position in positions)
      {
        var ownership = TradePlanOwnership.TryParseOwnership(
          position.Comment, position.ClientOrderId
        );
        var exactLeg = !string.IsNullOrWhiteSpace(position.ClientOrderId)
          ? legs.FirstOrDefault(leg => string.Equals(
            leg.ClientOrderId, position.ClientOrderId, StringComparison.Ordinal
          ))
          : null;
        if (
          exactLeg is null
          && (ownership is null || ownership.PlanId != state.PlanId)
        )
        {
          continue;
        }
        var legId = exactLeg?.LegId ?? ownership!.LegId;
        var before = legs.FirstOrDefault(leg => leg.LegId == legId);
        if (before?.BrokerPositionId == position.PositionId
            && before.Stage is TradePlanLegStages.Filled or TradePlanLegStages.Managing)
        {
          continue;
        }
        state = AdoptFilledLeg(state, legId, position, absoluteStop, now);
        legs = (state.Legs ?? []).ToList();
        state = await AmendAndVerifyLegStopAsync(
          client, symbol, state, legId, absoluteStop, cancellationToken
        );
        legs = (state.Legs ?? []).ToList();
        changed = true;
      }

      // Pending order disappeared without a matched position yet: keep
      // looking; when the position appears above, adopt. If the pending
      // order is still live, refresh BrokerOrderId mapping.
      for (var i = 0; i < legs.Count; i++)
      {
        var leg = legs[i];
        if (leg.BrokerOrderId is not long orderId)
        {
          continue;
        }
        if (pendingById.TryGetValue(orderId, out var resting))
        {
          if (leg.PendingGoneSinceUnixSeconds is not null || (resting.PositionId is long reserved && reserved != leg.PendingPositionId))
          {
            legs[i] = leg with { PendingGoneSinceUnixSeconds = null, PendingPositionId = resting.PositionId ?? leg.PendingPositionId };
            changed = true;
          }
          continue;
        }
        if (leg.BrokerPositionId is not null)
        {
          // Already adopted via position match; drop the stale pending id.
          if (leg.Stage == TradePlanLegStages.Pending)
          {
            legs[i] = leg with
            {
              Stage = TradePlanLegStages.Filled,
              PendingGoneSinceUnixSeconds = null,
            };
            changed = true;
          }
          continue;
        }
        // Order gone, no matching position: either a same-instant fill
        // whose position hasn't landed in this poll's snapshot yet (self-
        // resolves next poll via the position-match loop above), or the
        // owner cancelled it directly on the broker (23 Aug incident: a
        // manually-cancelled Flip Zone limit-ladder leg left the plan
        // stuck reporting "submitted" forever - Telegram was never told).
        // Require the gap to survive one more poll before treating it as a
        // real cancel, so a fill's position has a full cycle to appear.
        if (leg.PendingGoneSinceUnixSeconds is null)
        {
          legs[i] = leg with { PendingGoneSinceUnixSeconds = now };
          changed = true;
          continue;
        }
        if (now - leg.PendingGoneSinceUnixSeconds.Value < OrphanPendingOrderConfirmSeconds)
        {
          continue;
        }
        if (historicalOrders is null && !historicalOrderLookupFailed)
        {
          try
          {
            var oldestSubmission = legs
              .Where(item => item.SubmittedAt is not null)
              .Select(item => item.SubmittedAt!.Value)
              .DefaultIfEmpty(now - 3600)
              .Min();
            historicalOrders = await client.FindHistoricalOrdersAsync(
              oldestSubmission * 1000L,
              clock().ToUnixTimeMilliseconds(),
              cancellationToken
            );
          }
          catch (Exception exception) when (exception is not OperationCanceledException)
          {
            historicalOrderLookupFailed = true;
            log(
              $"v8 pending history lookup failed id={state.PlanId} "
              + $"exception={exception.GetType().Name} message={exception.Message}"
            );
          }
        }
        var historical = historicalOrders?.FirstOrDefault(item =>
          string.Equals(
            item.ClientOrderId, leg.ClientOrderId, StringComparison.Ordinal
          )
        );
        if (historical?.Filled == true && historical.PositionId is long positionId)
        {
          TradingPosition? filledPosition = positionsById.GetValueOrDefault(positionId);
          var positionStillOpen = filledPosition is not null;
          if (filledPosition is null)
          {
            var deals = await client.GetClosingDealsAsync(
              positionId,
              (leg.SubmittedAt ?? now - 3600) * 1000L,
              clock().ToUnixTimeMilliseconds(),
              cancellationToken
            );
            var dealVolume = deals.Sum(deal => deal.ClosedVolume);
            if (dealVolume <= 0)
            {
              // Broker history confirms a fill, but deal history has not
              // caught up yet. Never downgrade this to an owner cancel.
              continue;
            }
            var entryPrice = deals.Sum(
              deal => deal.EntryPrice * deal.ClosedVolume
            ) / dealVolume;
            filledPosition = new TradingPosition(
              positionId,
              historical.SymbolId,
              string.Equals(
                plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase
              ) ? TradeDirection.Buy : TradeDirection.Sell,
              historical.ExecutedVolume > 0
                ? historical.ExecutedVolume
                : dealVolume,
              entryPrice,
              absoluteStop,
              options.Label,
              "",
              leg.ClientOrderId
            );
          }
          state = AdoptFilledLeg(
            state, leg.LegId, filledPosition, absoluteStop, now
          );
          legs = (state.Legs ?? []).ToList();
          if (positionStillOpen)
          {
            state = await AmendAndVerifyLegStopAsync(
              client, symbol, state, leg.LegId, absoluteStop, cancellationToken
            );
            legs = (state.Legs ?? []).ToList();
          }
          changed = true;
          log(
            $"v8 pending reconciled from broker history id={state.PlanId} "
            + $"leg={leg.LegId} position={positionId} open={positionStillOpen}"
          );
          continue;
        }
        if (historical is null)
        {
          // An empty/lagging history response is not proof of cancellation.
          // Keep ownership and retry on the next poll.
          continue;
        }
        legs[i] = leg with
        {
          Stage = TradePlanLegStages.Cancelled,
          BrokerOrderId = null,
          PendingGoneSinceUnixSeconds = null,
        };
        changed = true;
      }

      var pendingIds = legs
        .Where(leg =>
          leg.BrokerOrderId is not null
          && leg.BrokerPositionId is null
          && pendingById.ContainsKey(leg.BrokerOrderId.Value)
        )
        .Select(leg => leg.BrokerOrderId!.Value)
        .ToArray();
      state = AggregateState(
        state with
        {
          Legs = legs,
          PendingOrderIds = pendingIds,
          GroupAbsoluteStop = absoluteStop,
          Stage = DeriveRuntimeStage(legs),
          GroupStage = DeriveGroupStage(legs),
        }
      );
      if (changed || state.Stage != initial.Stage
          || !Equals(state.PendingOrderIds, initial.PendingOrderIds))
      {
        await PersistStateAsync(state, cancellationToken);
        if (state.Stage is TradePlanRuntimeStage.FullyOpen
            or TradePlanRuntimeStage.PartiallyOpen)
        {
          await PersistPlanExecutionStateAsync(
            plan.PlanId,
            state.Stage == TradePlanRuntimeStage.FullyOpen ? "filled" : "submitted",
            null,
            cancellationToken
          );
        }
        if (changed)
        {
          await PublishEntryFillProgressAsync(
            plan, initial, state, symbol, cancellationToken
          );
        }
        if (
          changed
          && state.GroupStage == TradePlanGroupStages.Cancelled
          && initial.GroupStage != TradePlanGroupStages.Cancelled
        )
        {
          // No leg of this plan ever reached a broker position - the owner
          // cancelled the pending order(s) directly on the broker platform
          // (see the OrphanPendingOrderConfirmSeconds comment above). Tell
          // Telegram so the forming card reflects reality instead of
          // sitting on "SETUP FORMING" / "submitted" forever, and stop
          // tracking a plan with nothing left to do.
          await PublishEventAsync(
            "plan_cancelled",
            $"TradePlan V8 cancelled {plan.Analysis.Direction} · "
              + "owner cancelled the pending order on the broker",
            plan,
            cancellationToken,
            eventKey: "plan_cancelled",
            state: TradePlanGroupStages.Cancelled
          );
          await PersistPlanExecutionStateAsync(
            plan.PlanId,
            "cancelled",
            null,
            cancellationToken,
            "owner_cancelled_on_broker"
          );
          log($"v8 plan cancelled id={state.PlanId} reason=owner_cancelled_on_broker");
          await ForgetPlanAsync(state.PlanId, cancellationToken);
        }
      }
    }
  }

  private async Task ManageOpenPositionsAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    SpotPrice quote,
    CancellationToken cancellationToken,
    Func<CancellationToken, Task<TradingReconcileSnapshot>>? reconcileSnapshot
  )
  {
    // As above, do not trigger an account snapshot for an idle runtime just
    // because another symbol owns an open plan in this shared state table.
    var openStates = _statesById.Values
      .Where(state =>
        IsManagingStage(state)
        && _plansById.TryGetValue(state.PlanId, out var plan)
        && SameInstrument(plan.Symbol, symbol)
        && SameInstrument(plan.Symbol, quote)
      )
      .ToArray();
    if (openStates.Length == 0)
    {
      return;
    }
    var reconcile = reconcileSnapshot is null
      ? await client.ReconcileAccountAsync(cancellationToken)
      : await reconcileSnapshot(cancellationToken);
    var positions = reconcile.Positions;
    var byId = positions.ToDictionary(p => p.PositionId);
    foreach (var initialState in openStates)
    {
      var state = AggregateState(initialState);
      if (!_plansById.TryGetValue(state.PlanId, out var plan))
      {
        continue;
      }
      var missingHandled = await ClassifyMissingLegsAsync(
        client, symbol, plan, state, byId, quote, cancellationToken
      );
      if (missingHandled is not null)
      {
        state = missingHandled;
        if (!_statesById.ContainsKey(state.PlanId))
        {
          // Plan closed / recovery — nothing left to manage this poll.
          continue;
        }
      }

      var openLegs = (state.Legs ?? [])
        .Where(leg =>
          leg.BrokerPositionId is long id
          && byId.ContainsKey(id)
          && leg.RemainingVolume > 0
          && leg.Stage is not TradePlanLegStages.Closed
        )
        .ToArray();
      if (openLegs.Length == 0)
      {
        continue;
      }

      var currentPrice = plan.Analysis.Direction == "BUY" ? quote.Bid : quote.Ask;
      decimal? fillPrice;
      if (state.GroupWeightedFillPrice is decimal weightedFill)
      {
        fillPrice = weightedFill;
      }
      else
      {
        fillPrice = state.EntryFillPrice;
        if (
          fillPrice is not null
          && plan.Management.BeAfterTargetId is not null
          && !state.BreakEvenApplied
        )
        {
          log(
            $"v8 BE fill fallback to EntryFillPrice id={plan.PlanId} "
            + $"fill={fillPrice} (GroupWeightedFillPrice unavailable)"
          );
        }
      }
      var target = plan.Targets.ElementAtOrDefault(state.NextTargetIndex);
      if (target is not null && TradePlanExecutionEngine.HasReachedTarget(
        plan, target, currentPrice
      ))
      {
        // Live 2026-08-24 HFS SELL: fill @ 4667.17 already through TP1
        // 4667.29 → next poll booked "TP1 +1 pip" on a losing close. Skip
        // targets that are not beyond the broker fill, and never close
        // unless the live exit quote is actually favorable vs fill.
        if (
          fillPrice is not decimal confirmedFill
          || !TradePlanExecutionEngine.TargetIsBeyondFill(
            plan.Analysis.Direction,
            confirmedFill,
            target.Price
          )
        )
        {
          log(
            $"v8 target skipped past fill id={plan.PlanId} "
            + $"target={target.TargetId} fill={fillPrice} "
            + $"target_price={target.Price} quote={currentPrice}"
          );
          state = AggregateState(
            state with { NextTargetIndex = state.NextTargetIndex + 1 }
          );
          await PersistStateAsync(state, cancellationToken);
          continue;
        }
        if (
          !TradePlanExecutionEngine.ExitIsFavorableVsFill(
            plan.Analysis.Direction,
            confirmedFill,
            currentPrice
          )
        )
        {
          continue;
        }
        state = await CancelUnfilledEntryLegsAsync(
          client, plan, state, "before_tp", cancellationToken
        );
        openLegs = (state.Legs ?? [])
          .Where(leg =>
            leg.BrokerPositionId is long id
            && byId.ContainsKey(id)
            && leg.RemainingVolume > 0
            && leg.Stage is not TradePlanLegStages.Closed
          )
          .ToArray();
        if (openLegs.Length == 0)
        {
          continue;
        }

        var remainingTargetsSum = plan.Targets
          .Skip(state.NextTargetIndex)
          .Sum(t => t.CloseRatio);
        if (remainingTargetsSum <= 0)
        {
          continue;
        }
        // Recalculate from the live filled remainder only — cancelled
        // unfilled L2/etc. must not keep the original ladder total in the
        // close math. Then snap to broker StepVolume.
        var groupRemaining = openLegs.Sum(leg => leg.RemainingVolume);
        var isFinalTarget = state.NextTargetIndex >= plan.Targets.Count - 1;
        // Owner 25 Nov 2026: every TP level books a partial of the FILLED remainder by the plan's declared close ratios (VolumePlanner.PlanTargetShare: no step lost
        // to rounding, at least the broker minimum per target while the volume allows one for each, the earliest targets first when it does not, a minimum always
        // left for the final target). This replaces the 7 Aug two-step floor, which left TP1 and TP2 empty on small fills.
        var desiredClose = isFinalTarget
          ? groupRemaining
          : VolumePlanner.PlanTargetShare(
              groupRemaining,
              plan.Targets.Skip(state.NextTargetIndex).Select(t => t.CloseRatio).ToArray(),
              symbol
            );
        var closeVolume = !isFinalTarget && desiredClose <= 0
          ? 0
          : VolumePlanner.PlanPartialCloseVolume(
              groupRemaining,
              desiredClose,
              symbol,
              isFinalTarget
            );
        if (closeVolume <= 0)
        {
          // Cannot book a broker-valid partial against the filled remainder
          // (e.g. one StepVolume position vs a 20% TP). Advance past just
          // this one target - jumping straight to Targets.Count - 1 used to
          // live here, but that corrupts NextTargetIndex for every target
          // still ahead of price: the trail-stop step below reads
          // `NextTargetIndex - 3` assuming NextTargetIndex tracks genuinely
          // reached targets, so a premature jump makes it compute a stop
          // price from a target the market hasn't reached yet, and the
          // broker then rejects that amend on every poll forever
          // (TRADING_BAD_STOPS) - trading one infinite-retry log spam for
          // another, and leaving the position's stop stuck at BE instead of
          // trailing. Advancing by one still avoids re-retrying this same
          // unclosable target (HasReachedTarget only fires again once price
          // reaches the next index), without skipping targets price hasn't
          // touched. Now the normal path for any non-final target whose
          // declared % share of a small partially-filled remainder rounds
          // under two broker steps - deferred honestly to whichever later
          // target's cumulative share clears that bar, or to the final
          // target, which always closes what's left regardless of size.
          log(
            $"v8 target partial deferred id={plan.PlanId} "
            + $"target={target.TargetId} remaining={groupRemaining} "
            + $"desired={desiredClose} step={symbol.StepVolume} "
            + "reason=volume_reserved_for_final_target"
          );
          state = AggregateState(
            state with { NextTargetIndex = state.NextTargetIndex + 1 }
          );
          await PersistStateAsync(state, cancellationToken);
          continue;
        }
        // Owner 2026-09-08: shallow-first, not pro-rata - openLegs preserves
        // plan.Entry.Legs declaration order (L1/market/shallow first), so
        // draining index 0 before any deeper sibling matches manual algo's
        // own ladder and lets the remaining-weighted-fill BE reference above
        // actually reach the deeper leg's own (better) price once shallow
        // empties, instead of staying pinned near it target after target.
        var allocations = VolumePlanner.AllocateShallowFirstStepped(
          openLegs.Select(leg => leg.RemainingVolume).ToArray(),
          closeVolume,
          symbol
        );
        if (allocations.Sum() <= 0)
        {
          // Same NextTargetIndex-corruption hazard as the closeVolume <= 0
          // branch above - advance past only this target, not to the end.
          log(
            $"v8 target partial skipped id={plan.PlanId} "
            + $"target={target.TargetId} remaining={groupRemaining} "
            + "reason=stepped_allocation_empty"
          );
          state = AggregateState(
            state with { NextTargetIndex = state.NextTargetIndex + 1 }
          );
          await PersistStateAsync(state, cancellationToken);
          continue;
        }
        var closedTotal = 0L;
        var bookedPipVolumeAdded = 0m;
        var allSucceeded = true;
        TradeExecution? lastExecution = null;
        var legs = (state.Legs ?? []).ToList();
        var perLegCloses = new List<string>();
        for (var i = 0; i < openLegs.Length; i++)
        {
          var slice = allocations[i];
          if (slice <= 0)
          {
            continue;
          }
          try
          {
            var execution = await client.ClosePositionAsync(
              openLegs[i].BrokerPositionId!.Value, slice, cancellationToken
            );
            lastExecution = execution;
            closedTotal += execution.ExecutedVolume;
            if (
              openLegs[i].FillPrice is decimal legFill
              && PipSizeFor(plan.Symbol) is var legPipSize and > 0m
            )
            {
              var exitPrice = execution.ExecutionPrice;
              bookedPipVolumeAdded += (
                plan.Analysis.Direction == "BUY"
                  ? exitPrice - legFill
                  : legFill - exitPrice
              ) / legPipSize * execution.ExecutedVolume;
            }
            perLegCloses.Add(
              $"{openLegs[i].LegId} lot={FormatEventLot(execution.ExecutedVolume, symbol)}"
            );
            var idx = legs.FindIndex(leg => leg.LegId == openLegs[i].LegId);
            if (idx >= 0)
            {
              var remaining = Math.Max(
                0, legs[idx].RemainingVolume - execution.ExecutedVolume
              );
              legs[idx] = legs[idx] with
              {
                RemainingVolume = remaining,
                Stage = remaining <= 0
                  ? TradePlanLegStages.Closed
                  : TradePlanLegStages.Managing,
              };
            }
          }
          catch (Exception exception)
          {
            allSucceeded = false;
            log(
              $"v8 target close failed id={plan.PlanId} "
              + $"leg={openLegs[i].LegId} message={exception.Message}"
            );
          }
        }
        if (!allSucceeded)
        {
          state = AggregateState(state with { Legs = legs });
          await PersistStateAsync(state, cancellationToken);
          continue;
        }
        var remainingAfter = legs.Sum(leg => leg.RemainingVolume);
        var openCount = legs.Count(leg =>
          leg.BrokerPositionId is not null && leg.RemainingVolume > 0
        );
        var totalLegs = legs.Count(leg => leg.BrokerPositionId is not null);
        var bookedTargetIndex = Math.Max(
          state.HighestBookedTargetIndex,
          IndexOfTarget(plan, target.TargetId)
        );
        log(
          $"v8 target hit id={plan.PlanId} target={target.TargetId} "
          + $"lot={closedTotal} remaining={remainingAfter}"
        );
        string tpMessage;
        if (remainingAfter <= 0)
        {
          // Final close: report highest TP archived only — no per-leg dump.
          tpMessage =
            $"PLAN CLOSED · highest TP archived {target.TargetId}";
        }
        else
        {
          // Owner-reported 2026-09-22: this trailing "(open/total)" is
          // ENTRY-leg bookkeeping (L1/L2 fills), not target progress - but
          // sitting right after the target id it read as "target N of M",
          // implying TP1 was the plan's only target even when TP2+ were
          // still pending. Structured target-progress fields now travel on
          // the event itself (HighestBookedTargetIndex/TargetsTotal, see
          // PublishEventCoreAsync) for the delivery layer to render
          // unambiguously; this text keeps its original, regex-matched
          // shape (app.autotrade.delivery._TP_BOOKED_RE) unchanged.
          tpMessage =
            $"TP COMPLETED {target.TargetId} closed {string.Join(" ", perLegCloses)} "
            + $"remaining lot={FormatEventLot(remainingAfter, symbol)} "
            + $"({openCount}/{Math.Max(totalLegs, 1)})";
        }
        await PublishEventAsync(
          remainingAfter <= 0 ? "position_closed" : "tp_booked",
          tpMessage,
          plan,
          cancellationToken,
          positionId: state.PositionId,
          price: lastExecution?.ExecutionPrice,
          targetPips: ArchivedTargetPips(
            plan, state, target.TargetId, lastExecution?.ExecutionPrice
          ),
          volume: closedTotal,
          eventKey: remainingAfter <= 0
            ? $"tp_completed_{target.TargetId}_closed"
            : $"tp_completed_{target.TargetId}",
          state: remainingAfter <= 0
            ? TradePlanGroupStages.Closed
            : TradePlanGroupStages.PartiallyClosed,
          remainingVolume: remainingAfter,
          runtimeState: state,
          highestBookedTargetIndex: bookedTargetIndex,
          volumeWeightedPips: remainingAfter <= 0
            ? VolumeWeightedPips(
                plan, legs, state.BookedPipVolume + bookedPipVolumeAdded,
                PipSizeFor(plan.Symbol), _ => null
              )
            : null,
          volumeWeightedRiskPips: remainingAfter <= 0
            ? VolumeWeightedRiskPips(plan, legs, PipSizeFor(plan.Symbol))
            : null
        );
        state = AggregateState(
          state with
          {
            Legs = legs,
            NextTargetIndex = state.NextTargetIndex + 1,
            HighestBookedTargetIndex = bookedTargetIndex,
            BookedPipVolume = state.BookedPipVolume + bookedPipVolumeAdded,
            GroupStage = remainingAfter <= 0
              ? TradePlanGroupStages.Closed
              : TradePlanGroupStages.PartiallyClosed,
          }
        );
        await PersistStateAsync(state, cancellationToken);
        if (remainingAfter <= 0)
        {
          await PersistPlanExecutionStateAsync(
            plan.PlanId, "completed", null, cancellationToken
          );
          await ForgetPlanAsync(state.PlanId, cancellationToken);
          continue;
        }
        await PersistPlanExecutionStateAsync(
          plan.PlanId, "managing", null, cancellationToken
        );
        // Refresh openLegs after TP closes.
        openLegs = legs
          .Where(leg =>
            leg.BrokerPositionId is long id
            && byId.ContainsKey(id)
            && leg.RemainingVolume > 0
          )
          .ToArray();
      }

      var beAfterIndex = plan.Management.BeAfterTargetId is null
        ? -1
        : IndexOfTarget(plan, plan.Management.BeAfterTargetId);
      // ENTRY_LOGIC_REVIEW_2026-09-17: the RISK leg's own fill must not
      // skew the BE reference toward its deliberately-worse price, same
      // exclusion SignedExitPips already applies to the loss-pips
      // reference - so beFill is computed off non-RISK legs only.
      var beReferenceLegs = (state.Legs ?? [])
        .Where(leg => !IsReactionRiskLeg(leg.LegId))
        .ToArray();
      var beFillPrice = TradePlanJson.WeightedFillPrice(beReferenceLegs)
        ?? state.EntryFillPrice;
      if (
        !state.BreakEvenApplied
        && beAfterIndex >= 0
        && beFillPrice is decimal beFill
        // Require a real booked TP at/after BeAfterTargetId. Advancing
        // NextTargetIndex on deferred undersized shares must not move BE.
        && state.HighestBookedTargetIndex >= beAfterIndex
      )
      {
        state = await CancelUnfilledEntryLegsAsync(
          client, plan, state, "before_be", cancellationToken
        );
        openLegs = (state.Legs ?? [])
          .Where(leg =>
            leg.BrokerPositionId is long id
            && byId.ContainsKey(id)
            && leg.RemainingVolume > 0
          )
          .ToArray();
        // Owner 2026-09-08: GroupWeightedFillPrice is the WHOLE position's
        // original blend (e.g. 80% shallow / 20% deep) and never changes as
        // legs close, so BE after the shallow-dominated leg closes on TP1
        // still moved every remaining leg's stop to a price skewed toward
        // the shallow entry - the manual-algo ladder's equivalent moment
        // (PlanGroupEconomicBreakeven, AutoTradeEngine.cs) already weights
        // only the legs still actually open. Recompute the same way here:
        // once a leg closes, it drops out of the reference, so the deeper
        // still-open leg's own (better) fill dominates instead.
        // The RISK leg is excluded from this reference too (same reasoning
        // as beFillPrice above), but stays in `openLegs` below so its own
        // stop still gets amended to BE like every other open leg.
        var remainingReferenceLegs = openLegs
          .Where(leg => !IsReactionRiskLeg(leg.LegId))
          .ToArray();
        var remainingWeightedFill = remainingReferenceLegs.Length > 0
          && remainingReferenceLegs.All(leg => leg.FillPrice is not null)
          ? remainingReferenceLegs.Sum(leg => leg.FillPrice!.Value * leg.RemainingVolume)
            / remainingReferenceLegs.Sum(leg => leg.RemainingVolume)
          : beFill;
        // Manual Algo keeps its pre-V8 TP1 rule: one shared group-economic
        // stop funded by the booked TP1 profit, not a per-leg BE+buffer.
        var be = IsManualPlan(plan)
          ? TradePlanExecutionEngine.CalculateManualGroupBreakEven(
              plan,
              openLegs,
              (state.Legs ?? []).Sum(leg => leg.FilledVolume),
              state.BookedPipVolume,
              PipSizeFor(plan.Symbol),
              state.CurrentStop,
              symbol,
              PlannedDeepestEntry(plan, state)
            )
          : TradePlanExecutionEngine.CalculateBreakEven(
              plan, remainingWeightedFill, state.CurrentStop, symbol
            );
        if (be.Improved && openLegs.Length > 0)
        {
          var beOk = true;
          foreach (var leg in openLegs)
          {
            try
            {
              await client.AmendPositionStopLossAsync(
                leg.BrokerPositionId!.Value, be.NewStop, cancellationToken
              );
            }
            catch (Exception exception)
            {
              beOk = false;
              log(
                $"v8 BE amend failed id={plan.PlanId} leg={leg.LegId} "
                + $"message={exception.Message}"
              );
            }
          }
          if (beOk)
          {
            state = state with { CurrentStop = be.NewStop, BreakEvenApplied = true };
            await PersistStateAsync(state, cancellationToken);
            var n = openLegs.Length;
            log($"v8 stop moved to BE id={plan.PlanId} stop={be.NewStop}");
            await PublishEventAsync(
              "sl_moved",
              $"GROUP SL MOVED TO BE {be.NewStop} ({n}/{n})",
              plan,
              cancellationToken,
              positionId: state.PositionId,
              price: be.NewStop,
              eventKey: "group_sl_moved_to_be"
            );
          }
        }
      }

      if (IsManualPlan(plan))
      {
        state = await ApplyManualTrailAsync(
          client, plan, state, byId, symbol, cancellationToken
        );
      }
      var trailToIndex = IsManualPlan(plan)
        ? -1
        : TradePlanExecutionEngine.ResolveTrailTargetIndex(
          plan,
          state.NextTargetIndex,
          state.HighestBookedTargetIndex
        );
      if (trailToIndex >= 0 && trailToIndex < plan.Targets.Count)
      {
        state = await CancelUnfilledEntryLegsAsync(
          client, plan, state, "before_trail", cancellationToken
        );
        openLegs = (state.Legs ?? [])
          .Where(leg =>
            leg.BrokerPositionId is long id
            && byId.ContainsKey(id)
            && leg.RemainingVolume > 0
          )
          .ToArray();
        var desired = decimal.Round(
          plan.Targets[trailToIndex].Price, symbol.Digits, MidpointRounding.AwayFromZero
        );
        var improves = plan.Analysis.Direction == "BUY"
          ? desired > state.CurrentStop
          : desired < state.CurrentStop;
        if (improves && openLegs.Length > 0)
        {
          var trailOk = true;
          foreach (var leg in openLegs)
          {
            try
            {
              await client.AmendPositionStopLossAsync(
                leg.BrokerPositionId!.Value, desired, cancellationToken
              );
            }
            catch (Exception exception)
            {
              trailOk = false;
              log(
                $"v8 trail amend failed id={plan.PlanId} leg={leg.LegId} "
                + $"message={exception.Message}"
              );
            }
          }
          if (trailOk)
          {
            state = state with { CurrentStop = desired };
            await PersistStateAsync(state, cancellationToken);
            log(
              $"v8 stop trailed id={plan.PlanId} stop={desired} "
              + $"to_target={plan.Targets[trailToIndex].TargetId}"
            );
            await PublishEventAsync(
              "sl_moved",
              $"SL MOVED to {desired} (trail {plan.Targets[trailToIndex].TargetId})",
              plan,
              cancellationToken,
              positionId: state.PositionId,
              price: desired,
              eventKey: $"sl_trail_{plan.Targets[trailToIndex].TargetId}"
            );
          }
        }
      }
    }
  }

  private async Task<TradePlanRuntimeState?> ClassifyMissingLegsAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    TradePlan plan,
    TradePlanRuntimeState state,
    Dictionary<long, TradingPosition> byId,
    SpotPrice quote,
    CancellationToken cancellationToken
  )
  {
    var legs = (state.Legs ?? []).ToList();
    var missing = legs
      .Where(leg =>
        leg.BrokerPositionId is long id
        && !byId.ContainsKey(id)
        && leg.RemainingVolume > 0
        && leg.Stage is not TradePlanLegStages.Closed
      )
      .ToArray();
    if (missing.Length == 0)
    {
      return null;
    }

    var now = clock().ToUnixTimeSeconds();
    var reasons = new List<(TradePlanLegRuntimeState Leg, PositionCloseReason Reason, decimal? ExitPrice)>();
    foreach (var leg in missing)
    {
      var openedAt = leg.FilledAt ?? leg.SubmittedAt ?? now - 3600;
      var lookup = await client.DeterminePositionCloseReasonAsync(
        leg.BrokerPositionId!.Value,
        openedAt,
        now,
        cancellationToken
      );
      var reason = ClassifyCloseReason(plan, state, lookup);
      decimal? exit = lookup.ExecutionPrice;
      var exitSource = exit is null ? null : ExitSources.BrokerDeal;
      if (
        exit is null
        && reason == PositionCloseReason.StopLossOrTakeProfit
      )
      {
        // ACC1: never the stop price. A stop that slipped must show as slipped; the deal settles it later.
        exit = ExecutableQuote(plan, quote);
        exitSource = ExitSources.EstimatedQuote;
        if (exit is null)
        {
          var stop =
            state.CurrentStop != 0 ? state.CurrentStop
            : state.GroupAbsoluteStop ?? plan.Stop.Price;
          if (stop > 0)
          {
            exit = stop;
            exitSource = ExitSources.EstimatedStop;
          }
        }
      }
      reasons.Add((leg, reason, exit));
      var idx = legs.FindIndex(item => item.LegId == leg.LegId);
      if (idx >= 0)
      {
        legs[idx] = legs[idx] with
        {
          RemainingVolume = 0,
          Stage = TradePlanLegStages.Closed,
          LastError = reason.ToString(),
          ExitPrice = exit,
          ExitSource = exitSource,
          CloseKind = CloseKindOf(reason),
        };
      }
    }

    var stillOpen = legs.Count(leg =>
      leg.BrokerPositionId is long id
      && byId.ContainsKey(id)
      && leg.RemainingVolume > 0
    );
    var previousGroupStage = state.GroupStage;

    // Promote Unknown legs with no deal fill using the live quote (near or
    // past the protective stop). Applies to full-group and partial (L1 gone,
    // L2 still open) so market_with_limit_scale SL hits do not stall in
    // recovery_required and strand the remaining legs.
    var liveExitHint = ExecutableQuote(plan, quote);
    if (liveExitHint is decimal liveExitForPromote)
    {
      for (var i = 0; i < reasons.Count; i++)
      {
        var item = reasons[i];
        if (
          item.Reason != PositionCloseReason.Unknown
          || item.ExitPrice is not null
        )
        {
          continue;
        }
        if (!LooksLikeStopOut(plan, state, liveExitForPromote))
        {
          continue;
        }
        reasons[i] = (item.Leg, PositionCloseReason.StopLossOrTakeProfit, liveExitForPromote);
        var legIdx = legs.FindIndex(leg => leg.LegId == item.Leg.LegId);
        if (legIdx >= 0)
        {
          legs[legIdx] = legs[legIdx] with
          {
            LastError = PositionCloseReason.StopLossOrTakeProfit.ToString(),
            ExitPrice = liveExitForPromote,
            ExitSource = ExitSources.EstimatedQuote,
            CloseKind = CloseKindOf(PositionCloseReason.StopLossOrTakeProfit),
          };
        }
      }
    }

    var anyUnknown = reasons.Any(item => item.Reason == PositionCloseReason.Unknown);
    var allHaveExitPrice = reasons.All(item => item.ExitPrice is not null);
    var totalTracked = legs.Count(leg => leg.BrokerPositionId is not null);
    var closedCount = reasons.Count;
    var allMissingAreSl = reasons.All(
      item => item.Reason == PositionCloseReason.StopLossOrTakeProfit
    );
    var allManual = reasons.All(
      item => item.Reason == PositionCloseReason.ManualOrExternalOrder
    );

    if (anyUnknown && !allHaveExitPrice)
    {
      // Full-group vanish with no deal fill (common after owner manual close
      // on cTrader when the short deal window misses the exit). Finalize with
      // the live executable quote instead of leaving recovery_required behind.
      if (stillOpen == 0)
      {
        var liveExit = liveExitHint ?? ExecutableQuote(plan, quote);
        if (liveExit is decimal exit)
        {
          var fallbackIsStop = LooksLikeStopOut(plan, state, exit)
            || (
              (state.BreakEvenApplied || state.HighestBookedTargetIndex >= 0)
              && (
                state.CurrentStop != 0
                || state.GroupAbsoluteStop is not null
              )
            );
          var fallbackReason = fallbackIsStop
            ? PositionCloseReason.StopLossOrTakeProfit
            : PositionCloseReason.ManualOrExternalOrder;
          // ACC1: the live quote is the best available estimate, past the stop too; the broker's deal settles the real price and money later.
          var patched = reasons
            .Select(item => (
              item.Leg,
              fallbackReason,
              (decimal?)exit
            ))
            .ToList();
          foreach (var item in reasons)
          {
            var legIdx = legs.FindIndex(leg => leg.LegId == item.Leg.LegId);
            if (legIdx >= 0)
            {
              legs[legIdx] = legs[legIdx] with
              {
                ExitPrice = exit,
                ExitSource = ExitSources.EstimatedQuote,
                CloseKind = CloseKindOf(fallbackReason),
              };
            }
          }
          return await FinalizeBrokerAbsentCloseAsync(
            symbol,
            plan,
            state,
            legs,
            patched,
            terminalReason: fallbackIsStop
              ? "group_stop_loss"
              : "manual_or_external_close",
            eventKey: fallbackIsStop
              ? "group_stop_loss"
              : "manual_or_external_close",
            reasonCode: fallbackIsStop
              ? "stop_loss_or_take_profit"
              : "manual_or_external_close",
            closeKind: fallbackIsStop
              ? "stop_loss_or_take_profit"
              : "manual_or_external",
            previousGroupStage,
            cancellationToken
          );
        }
      }
      else
      {
        // Partial unknown with remaining open legs: do not raise recovery —
        // that freezes IsManagingStage and strands L2/L3. Treat the vanished
        // leg as manual/external and keep managing what is still open.
        var partialExit = liveExitHint;
        for (var i = 0; i < reasons.Count; i++)
        {
          var item = reasons[i];
          if (item.Reason != PositionCloseReason.Unknown)
          {
            continue;
          }
          reasons[i] = (
            item.Leg,
            PositionCloseReason.ManualOrExternalOrder,
            item.ExitPrice ?? partialExit
          );
          var legIdx = legs.FindIndex(leg => leg.LegId == item.Leg.LegId);
          if (legIdx >= 0)
          {
            legs[legIdx] = legs[legIdx] with
            {
              LastError = PositionCloseReason.ManualOrExternalOrder.ToString(),
              ExitPrice = item.ExitPrice ?? partialExit,
              ExitSource = item.ExitPrice is null ? ExitSources.EstimatedQuote : ExitSources.BrokerDeal,
              CloseKind = CloseKindOf(PositionCloseReason.ManualOrExternalOrder),
            };
          }
        }
        anyUnknown = false;
        allHaveExitPrice = reasons.All(item => item.ExitPrice is not null);
        allManual = reasons.All(
          item => item.Reason == PositionCloseReason.ManualOrExternalOrder
        );
        allMissingAreSl = false;
      }

      if (anyUnknown && !allHaveExitPrice)
      {
        var next = AggregateState(
          state with
          {
            Legs = legs,
            GroupStage = TradePlanGroupStages.RecoveryRequired,
            TerminalReason = "unknown_leg_close",
          }
        );
        await PersistStateAsync(next, cancellationToken);
        var unknownBits = reasons
          .Where(r => r.Reason == PositionCloseReason.Unknown)
          .Select(r =>
            r.ExitPrice is decimal exit
              ? $"{r.Leg.LegId}@{FormatEventPrice(exit, symbol)}"
              : r.Leg.LegId
          );
        await PublishEventAsync(
          "warning",
          $"GROUP RECOVERY REQUIRED unknown close on "
          + $"{string.Join(",", unknownBits)}",
          plan,
          cancellationToken,
          positionId: state.PositionId,
          eventKey: "recovery_required_unknown_close",
          state: TradePlanGroupStages.RecoveryRequired
        );
        log($"v8 recovery_required id={plan.PlanId} reason=unknown_leg_close");
        return next;
      }
    }

    if (allMissingAreSl && stillOpen > 0)
    {
      var next = AggregateState(
        state with
        {
          Legs = legs,
          GroupStage = TradePlanGroupStages.PartiallyClosed,
        }
      );
      await PersistStateAsync(next, cancellationToken);
      await PublishEventAsync(
        "sl_moved",
        $"GROUP PARTIALLY CLOSED by SL ({closedCount}/{Math.Max(totalTracked, 1)}); "
        + "continuing management",
        plan,
        cancellationToken,
        positionId: state.PositionId,
        eventKey: $"group_partial_sl_{closedCount}",
        state: TradePlanGroupStages.PartiallyClosed
      );
      return next;
    }

    if (allMissingAreSl && stillOpen == 0)
    {
      return await FinalizeBrokerAbsentCloseAsync(
        symbol,
        plan,
        state,
        legs,
        reasons,
        terminalReason: "group_stop_loss",
        eventKey: "group_stop_loss",
        reasonCode: "stop_loss_or_take_profit",
        closeKind: "stop_loss_or_take_profit",
        previousGroupStage,
        cancellationToken
      );
    }

    if (stillOpen > 0 && !anyUnknown && !allMissingAreSl)
    {
      var partialExit = reasons
        .Select(item => item.ExitPrice)
        .FirstOrDefault(price => price is not null);
      var next = AggregateState(
        state with
        {
          Legs = legs,
          GroupStage = TradePlanGroupStages.PartiallyClosed,
        }
      );
      await PersistStateAsync(next, cancellationToken);
      await PublishEventAsync(
        "position_closed",
        $"GROUP PARTIALLY CLOSED manual/external "
        + $"({closedCount}/{Math.Max(totalTracked, 1)}); continuing management",
        plan,
        cancellationToken,
        positionId: state.PositionId,
        price: partialExit,
        remainingVolume: legs.Sum(leg => leg.RemainingVolume),
        eventKey: "group_partial_manual_close",
        previousState: previousGroupStage,
        state: TradePlanGroupStages.PartiallyClosed,
        groupRealizedPips: partialExit is decimal exit
          ? SignedExitPips(plan, state, exit)
          : null,
        reasonCode: "manual_or_external_close",
        runtimeState: state
      );
      return next;
    }

    if (stillOpen == 0 && allManual)
    {
      var manualExit = reasons
        .Select(item => item.ExitPrice)
        .FirstOrDefault(price => price is not null)
        ?? liveExitHint;
      if (
        manualExit is decimal exit
        && (
          LooksLikeStopOut(plan, state, exit)
          || state.BreakEvenApplied
          || state.HighestBookedTargetIndex >= 0
        )
      )
      {
        var patched = reasons
          .Select(item => (
            item.Leg,
            PositionCloseReason.StopLossOrTakeProfit,
            (decimal?)(item.ExitPrice ?? exit)
          ))
          .ToList();
        foreach (var item in patched)
        {
          var legIdx = legs.FindIndex(leg => leg.LegId == item.Leg.LegId);
          if (legIdx >= 0 && legs[legIdx].ExitPrice is null)
          {
            legs[legIdx] = legs[legIdx] with
            {
              ExitPrice = item.Item3,
              ExitSource = ExitSources.EstimatedQuote,
              CloseKind = CloseKindOf(PositionCloseReason.StopLossOrTakeProfit),
            };
          }
        }
        return await FinalizeBrokerAbsentCloseAsync(
          symbol,
          plan,
          state,
          legs,
          patched,
          terminalReason: "group_stop_loss",
          eventKey: "group_stop_loss",
          reasonCode: "stop_loss_or_take_profit",
          closeKind: "stop_loss_or_take_profit",
          previousGroupStage,
          cancellationToken
        );
      }
    }

    if (stillOpen == 0 && (allManual || (allHaveExitPrice && !allMissingAreSl)))
    {
      return await FinalizeBrokerAbsentCloseAsync(
        symbol,
        plan,
        state,
        legs,
        reasons,
        terminalReason: allManual
          ? "manual_or_external_close"
          : "broker_close_unconfirmed",
        eventKey: allManual
          ? "manual_or_external_close"
          : "broker_close_unconfirmed",
        reasonCode: allManual ? "manual_or_external_close" : null,
        closeKind: allManual ? "manual_or_external" : "unconfirmed",
        previousGroupStage,
        cancellationToken
      );
    }

    // Manual / external close on one or more legs without a recoverable exit
    // price — do not guess; require recovery.
    var nextManual = AggregateState(
      state with
      {
        Legs = legs,
        GroupStage = TradePlanGroupStages.RecoveryRequired,
        TerminalReason = "manual_or_external_close",
      }
    );
    await PersistStateAsync(nextManual, cancellationToken);
    await PublishEventAsync(
      "warning",
      "GROUP RECOVERY REQUIRED manual/external close",
      plan,
      cancellationToken,
      positionId: state.PositionId,
      eventKey: "recovery_required_manual_close",
      state: TradePlanGroupStages.RecoveryRequired
    );
    return nextManual;
  }

  private async Task<TradePlanRuntimeState> FinalizeBrokerAbsentCloseAsync(
    SymbolInfo symbol,
    TradePlan plan,
    TradePlanRuntimeState state,
    List<TradePlanLegRuntimeState> legs,
    IReadOnlyList<(
      TradePlanLegRuntimeState Leg,
      PositionCloseReason Reason,
      decimal? ExitPrice
    )> reasons,
    string terminalReason,
    string eventKey,
    string? reasonCode,
    string closeKind,
    string previousGroupStage,
    CancellationToken cancellationToken
  )
  {
    var highestTp = HighestBookedTargetId(plan, state);
    var highestTpPips = highestTp is null
      ? null
      : ArchivedTargetPips(plan, state, highestTp);
    var exitSource = GroupExitSource(legs, reasons);
    var exitHint = reasons
      .Select(item => item.ExitPrice)
      .FirstOrDefault(price => price is not null);
    if (
      exitHint is null
      && closeKind == "stop_loss_or_take_profit"
    )
    {
      var stop =
        state.CurrentStop != 0 ? state.CurrentStop
        : state.GroupAbsoluteStop ?? 0m;
      if (stop > 0)
      {
        exitHint = stop;
      }
      else if (highestTp is null && plan.Stop.Price > 0)
      {
        exitHint = plan.Stop.Price;
      }
      if (exitHint is not null)
      {
        exitSource = ExitSources.EstimatedStop;
      }
    }
    var next = AggregateState(
      state with
      {
        Legs = legs,
        GroupStage = TradePlanGroupStages.Closed,
        TerminalReason = terminalReason,
        Stage = TradePlanRuntimeStage.Closed,
      }
    );
    await PersistStateAsync(next, cancellationToken);
    int? realizedPips = null;
    if (exitHint is decimal exitPrice)
    {
      if (closeKind != "stop_loss_or_take_profit" || highestTp is null)
      {
        realizedPips = SignedExitPips(plan, state, exitPrice);
      }
    }
    string closeMessage;
    if (highestTp is not null)
    {
      closeMessage = exitHint is decimal exit
        ? $"PLAN CLOSED · highest TP archived {highestTp} · @ {FormatEventPrice(exit, symbol)}"
        : $"PLAN CLOSED · highest TP archived {highestTp}";
    }
    else if (realizedPips is int lossPips && lossPips < 0)
    {
      closeMessage = exitHint is decimal exit
        ? closeKind == "stop_loss_or_take_profit"
          ? $"PLAN CLOSED · no TP archived · losing {lossPips} pips · @ {FormatEventPrice(exit, symbol)}"
          : $"PLAN CLOSED · {closeKind} · losing {lossPips} pips · @ {FormatEventPrice(exit, symbol)}"
        : closeKind == "stop_loss_or_take_profit"
          ? $"PLAN CLOSED · no TP archived · losing {lossPips} pips"
          : $"PLAN CLOSED · {closeKind} · losing {lossPips} pips";
    }
    else if (realizedPips is int winPips && winPips > 0)
    {
      closeMessage = exitHint is decimal exit
        ? $"PLAN CLOSED · {closeKind} · winning {winPips} pips · @ {FormatEventPrice(exit, symbol)}"
        : $"PLAN CLOSED · {closeKind} · winning {winPips} pips";
    }
    else if (realizedPips is 0)
    {
      closeMessage = exitHint is decimal exit
        ? $"PLAN CLOSED · {closeKind} · break-even · @ {FormatEventPrice(exit, symbol)}"
        : $"PLAN CLOSED · {closeKind} · break-even";
    }
    else
    {
      closeMessage = exitHint is decimal exit
        ? closeKind == "stop_loss_or_take_profit"
          ? $"PLAN CLOSED · no TP archived · @ {FormatEventPrice(exit, symbol)}"
          : $"PLAN CLOSED · {closeKind} · @ {FormatEventPrice(exit, symbol)}"
        : closeKind == "stop_loss_or_take_profit"
          ? "PLAN CLOSED · no TP archived"
          : $"PLAN CLOSED · {closeKind}";
    }
    await PublishEventAsync(
      "position_closed",
      closeMessage,
      plan,
      cancellationToken,
      positionId: state.PositionId,
      price: exitHint,
      targetPips: highestTpPips,
      eventKey: eventKey,
      previousState: previousGroupStage,
      state: TradePlanGroupStages.Closed,
      groupRealizedPips: realizedPips,
      reasonCode: reasonCode,
      runtimeState: next,
      volumeWeightedPips: VolumeWeightedPips(
        plan,
        LegsAsTheyHeldVolumeAtClose(legs, reasons),
        state.BookedPipVolume,
        PipSizeFor(plan.Symbol),
        leg => reasons.Where(item => item.Leg.LegId == leg.LegId).Select(item => item.ExitPrice).FirstOrDefault()
          ?? exitHint
      ),
      volumeWeightedRiskPips: VolumeWeightedRiskPips(
        plan, LegsAsTheyHeldVolumeAtClose(legs, reasons), PipSizeFor(plan.Symbol)
      ),
      exitSource: exitSource
    );
    await PersistPlanExecutionStateAsync(
      plan.PlanId, "completed", null, cancellationToken, terminalReason
    );
    await ForgetPlanAsync(state.PlanId, cancellationToken);
    return next;
  }

  // Plans whose cancel intent was fully applied this process; a restart simply
  // re-applies it (every step is idempotent).
  private readonly HashSet<string> _cancelIntentsSettled = new(StringComparer.Ordinal);

  /// <summary>
  /// Honours the cancel intent Python writes when a Go-derived plan's
  /// opportunity was invalidated/expired or its authority scope was rolled
  /// back. Outcome by how far the plan got:
  ///   - not yet submitted           -> cancelled, no broker call, never submits
  ///   - resting/unfilled orders     -> every pending entry leg cancelled at
  ///                                    the broker (retried until it sticks)
  ///   - some legs already filled    -> those are positions: they keep their
  ///                                    stop and normal TP/BE management; only
  ///                                    the unfilled remainder is withdrawn
  /// Never closes a position and never touches a plan without an intent.
  /// </summary>
  private async Task ApplyPlanCancelIntentsAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    CancellationToken cancellationToken
  )
  {
    foreach (var initial in _statesById.Values.ToArray())
    {
      if (_cancelIntentsSettled.Contains(initial.PlanId))
      {
        continue;
      }
      if (
        !_plansById.TryGetValue(initial.PlanId, out var plan)
        || !SameInstrument(plan.Symbol, symbol)
      )
      {
        continue;
      }
      var raw = await store.GetStringAsync(
        PlanCancelKey(initial.PlanId), cancellationToken
      );
      string source;
      string reason;
      if (string.IsNullOrWhiteSpace(raw))
      {
        // No explicit withdrawal: a plan whose validity has ended must not
        // leave entry orders resting at the broker (cancel_on_expiry).
        if (!HasExpiredWithRestingEntries(plan, initial))
        {
          continue;
        }
        (source, reason) = (PlanExpiredCancelSource, "entry validity ended");
      }
      else
      {
        (source, reason) = ParseCancelIntent(raw);
      }
      var state = initial;
      var legs = (state.Legs ?? []).ToList();
      bool StillResting(TradePlanLegRuntimeState leg) =>
        leg.BrokerOrderId is not null
        && leg.BrokerPositionId is null
        && leg.Stage is not TradePlanLegStages.Cancelled;
      var hadResting = legs.Any(StillResting);
      if (hadResting && ShouldSubmitOrders)
      {
        state = await CancelUnfilledEntryLegsAsync(
          client, plan, state, $"plan_cancel_intent:{source}",
          cancellationToken, force: true
        );
        legs = (state.Legs ?? []).ToList();
        if (legs.Any(StillResting))
        {
          // The broker refused or the call failed: the order is still live.
          // Do not report success; the next poll retries.
          log(
            $"v8 plan cancel intent incomplete id={plan.PlanId} "
            + $"source={source} - resting order still live, will retry"
          );
          continue;
        }
      }
      // Legs that never reached the broker must never be submitted later
      // (a Submitting plan retries its remaining legs every poll).
      var neverSent = 0;
      for (var i = 0; i < legs.Count; i++)
      {
        var leg = legs[i];
        if (
          leg.BrokerOrderId is null
          && leg.BrokerPositionId is null
          && leg.Stage is TradePlanLegStages.Planned
            or TradePlanLegStages.Pending
            or TradePlanLegStages.Submitted
        )
        {
          legs[i] = leg with
          {
            Stage = TradePlanLegStages.Cancelled,
            LastError = $"plan_cancel_intent:{source}",
          };
          neverSent++;
        }
      }
      for (var i = 0; i < legs.Count; i++)
      {
        // A withdrawn leg no longer has a live broker order; leaving the id
        // on it would keep the plan derived as PartiallyOpen forever (the
        // same clearing the owner-cancelled-on-broker path does).
        if (
          legs[i].Stage == TradePlanLegStages.Cancelled
          && legs[i].BrokerPositionId is null
          && legs[i].BrokerOrderId is not null
        )
        {
          legs[i] = legs[i] with { BrokerOrderId = null };
        }
      }
      var hasPosition = legs.Any(leg => leg.BrokerPositionId is not null);
      string outcome;
      if (!hasPosition && source == PlanExpiredCancelSource)
      {
        await PersistPlanExecutionStateAsync(
          plan.PlanId, "expired", null, cancellationToken, "plan_expired"
        );
        await PublishEventAsync(
          "plan_expired",
          $"TradePlan V8 expired {plan.Analysis.Direction} · "
            + "resting entry orders withdrawn when the plan's validity ended",
          plan,
          cancellationToken
        );
        await ForgetPlanAsync(state.PlanId, cancellationToken);
        outcome = hadResting ? "cancelled_pending_orders" : "cancelled_unsubmitted";
        log(
          $"v8 plan expired id={plan.PlanId} reason=cancel_on_expiry "
          + $"outcome={outcome}"
        );
      }
      else if (!hasPosition)
      {
        await PersistPlanExecutionStateAsync(
          plan.PlanId, "cancelled", null, cancellationToken,
          $"plan_cancel_intent:{source}"
        );
        await PublishEventAsync(
          "plan_cancelled",
          $"TradePlan V8 cancelled {plan.Analysis.Direction} · "
            + $"analysis withdrawn ({reason})",
          plan,
          cancellationToken,
          eventKey: "plan_cancelled",
          state: TradePlanGroupStages.Cancelled,
          reasonCode: $"plan_cancel_intent:{source}"
        );
        await ForgetPlanAsync(state.PlanId, cancellationToken);
        outcome = hadResting ? "cancelled_pending_orders" : "cancelled_unsubmitted";
        log(
          $"v8 plan cancelled id={plan.PlanId} reason=plan_cancel_intent "
          + $"source={source} outcome={outcome}"
        );
      }
      else
      {
        var next = AggregateState(
          state with
          {
            Legs = legs,
            PendingOrderIds = Array.Empty<long>(),
            Stage = DeriveRuntimeStage(legs),
            GroupStage = DeriveGroupStage(legs),
          }
        );
        await PersistStateAsync(next, cancellationToken);
        outcome = hadResting || neverSent > 0
          ? "positions_kept_unfilled_cancelled"
          : "positions_kept";
        log(
          $"v8 plan cancel intent id={plan.PlanId} source={source} "
          + $"outcome={outcome} - open positions stay managed"
        );
      }
      await WritePlanCancelAckAsync(
        plan.PlanId, outcome, source, legs, cancellationToken
      );
      _cancelIntentsSettled.Add(plan.PlanId);
    }
  }

  private const string PlanExpiredCancelSource = "plan_expired";

  /// <summary>
  /// True when the plan asked for cancel_on_expiry, its entry validity has
  /// ended and at least one entry order is still resting at the broker. Legs
  /// that already filled are positions and stay managed; only the unfilled
  /// remainder is withdrawn.
  /// </summary>
  private bool HasExpiredWithRestingEntries(
    TradePlan plan, TradePlanRuntimeState state
  ) =>
    plan.ExecutionPolicy.CancelOnExpiry
    && clock().ToUnixTimeSeconds() >= plan.Entry.ExpiresAt
    && (state.Legs ?? []).Any(leg =>
      leg.BrokerOrderId is not null
      && leg.BrokerPositionId is null
      && leg.Stage is not TradePlanLegStages.Cancelled
    );

  private static (string Source, string Reason) ParseCancelIntent(string raw)
  {
    try
    {
      using var doc = System.Text.Json.JsonDocument.Parse(raw);
      string Field(string name, string fallback) =>
        doc.RootElement.ValueKind == System.Text.Json.JsonValueKind.Object
        && doc.RootElement.TryGetProperty(name, out var value)
        && value.ValueKind == System.Text.Json.JsonValueKind.String
          ? value.GetString() ?? fallback
          : fallback;
      return (Field("source", "unspecified"), Field("reason", "unspecified"));
    }
    catch (System.Text.Json.JsonException)
    {
      // An unparseable intent still cancels: failing to withdraw is worse.
      return ("unparseable", "unparseable");
    }
  }

  private async Task WritePlanCancelAckAsync(
    string planId,
    string outcome,
    string source,
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    CancellationToken cancellationToken
  )
  {
    using var stream = new MemoryStream();
    using (var writer = new System.Text.Json.Utf8JsonWriter(stream))
    {
      writer.WriteStartObject();
      writer.WriteString("plan_id", planId);
      writer.WriteString("outcome", outcome);
      writer.WriteString("source", source);
      writer.WriteNumber("cancelled_legs", legs.Count(leg => leg.Stage == TradePlanLegStages.Cancelled));
      writer.WriteNumber("open_legs", legs.Count(leg => leg.BrokerPositionId is not null));
      writer.WriteNumber("at", clock().ToUnixTimeSeconds());
      writer.WriteString("executor", options.Label);
      writer.WriteEndObject();
    }
    // Expiring claim (NX + TTL): the ack is written once, when the intent
    // is fully applied, and does not accumulate forever.
    await store.TryClaimStringAsync(
      PlanCancelAckKey(planId),
      System.Text.Encoding.UTF8.GetString(stream.ToArray()),
      PlanCancelAckTtl,
      cancellationToken
    );
  }

  private async Task<TradePlanRuntimeState> CancelUnfilledEntryLegsAsync(
    ICTraderTradeClient client,
    TradePlan plan,
    TradePlanRuntimeState state,
    string reason,
    CancellationToken cancellationToken,
    // A cancel intent is not the after-TP policy: the opportunity
    // behind these entries is gone, so resting legs come off regardless of
    // UnfilledLegAfterTpPolicy.
    bool force = false
  )
  {
    if (
      !force
      && !string.Equals(
        options.UnfilledLegAfterTpPolicy,
        "cancel",
        StringComparison.OrdinalIgnoreCase
      )
    )
    {
      return state;
    }
    var legs = (state.Legs ?? []).ToList();
    var pending = legs
      .Where(leg =>
        leg.BrokerOrderId is not null
        && leg.BrokerPositionId is null
        && leg.Stage is TradePlanLegStages.Pending
          or TradePlanLegStages.Submitted
          or TradePlanLegStages.Planned
      )
      .ToArray();
    if (pending.Length == 0)
    {
      return state;
    }
    foreach (var leg in pending)
    {
      try
      {
        await client.CancelPendingOrderAsync(
          leg.BrokerOrderId!.Value, cancellationToken
        );
        var idx = legs.FindIndex(item => item.LegId == leg.LegId);
        if (idx >= 0)
        {
          legs[idx] = legs[idx] with
          {
            Stage = TradePlanLegStages.Cancelled,
            LastError = reason,
          };
        }
        log(
          $"v8 cancel unfilled leg id={plan.PlanId} leg={leg.LegId} "
          + $"order={leg.BrokerOrderId} reason={reason}"
        );
      }
      catch (CTraderOrderNotFoundException exception)
      {
        // The broker no longer has this order: it filled, or it was cancelled
        // or expired on the broker side. Retrying the cancel can never succeed
        // (it looped every poll for a manual plan whose legs the owner had
        // cancelled in cTrader), so decide from the live positions instead:
        // a position carrying this leg's client order id means it filled and
        // reconcile adopts it; otherwise there is nothing left to cancel.
        var positions = (await client.ReconcileAccountAsync(cancellationToken)).Positions;
        var filled = positions.Any(position =>
          !string.IsNullOrWhiteSpace(position.ClientOrderId)
          && string.Equals(
            position.ClientOrderId, leg.ClientOrderId, StringComparison.Ordinal
          )
        );
        if (filled)
        {
          log(
            $"v8 cancel unfilled leg found a fill id={plan.PlanId} leg={leg.LegId} "
            + $"order={leg.BrokerOrderId}: {exception.Message}"
          );
          continue;
        }
        var idx = legs.FindIndex(item => item.LegId == leg.LegId);
        if (idx >= 0)
        {
          legs[idx] = legs[idx] with
          {
            Stage = TradePlanLegStages.Cancelled,
            BrokerOrderId = null,
            LastError = "order_not_found_at_broker",
          };
        }
        log(
          $"v8 cancel unfilled leg already gone id={plan.PlanId} leg={leg.LegId} "
          + $"order={leg.BrokerOrderId} reason={reason}"
        );
      }
      catch (Exception exception)
      {
        log(
          $"v8 cancel unfilled leg failed id={plan.PlanId} leg={leg.LegId} "
          + $"message={exception.Message}"
        );
      }
    }
    // Reconcile pending so cancelled orders leave the broker snapshot.
    _ = await client.ReconcilePendingOrdersAsync(cancellationToken);
    var next = AggregateState(
      state with
      {
        Legs = legs,
        PendingOrderIds = legs
          .Where(leg =>
            leg.BrokerOrderId is not null
            && leg.BrokerPositionId is null
            && leg.Stage is not TradePlanLegStages.Cancelled
          )
          .Select(leg => leg.BrokerOrderId!.Value)
          .ToArray(),
      }
    );
    await PersistStateAsync(next, cancellationToken);
    return next;
  }

  /// <summary>
  /// The deepest entry the plan declared (lowest for BUY, highest for SELL): the
  /// deep EDGE of the entry zone the owner typed (SELL 4138-4141 is 4141), or a
  /// non-RISK leg's own price when that is deeper. The RISK leg is excluded: it
  /// sits beyond the zone on purpose. Cancelled legs keep their declared price,
  /// so this is still known after unfilled legs are withdrawn at the first target.
  /// (Owner 2026-10-08, manual 10: the TP1 stop is the zone's deep edge, 4141; the
  /// deepest non-RISK LEG was only 4139.5, which left the funded stop at 4142.73.)
  /// </summary>
  private static decimal? PlannedDeepestEntry(
    TradePlan plan,
    TradePlanRuntimeState state
  )
  {
    var buy = plan.Analysis.Direction == "BUY";
    var prices = (state.Legs ?? [])
      .Where(leg => !IsReactionRiskLeg(leg.LegId))
      .Select(leg => leg.FillPrice ?? leg.IntendedPrice)
      .Where(price => price > 0m)
      .ToList();
    var zoneEdge = buy ? plan.Entry.ZoneLow : plan.Entry.ZoneHigh;
    if (zoneEdge is decimal edge && edge > 0m)
    {
      prices.Add(edge);
    }
    if (prices.Count == 0)
    {
      return null;
    }
    return buy ? prices.Min() : prices.Max();
  }

  /// <summary>
  /// Manual Algo stop moves after TP2 and later targets (see
  /// <see cref="TradePlanExecutionEngine.PlanManualTrailStop"/>). Keyed off
  /// the highest booked target, so it is idempotent and never loosens a stop.
  /// </summary>
  private async Task<TradePlanRuntimeState> ApplyManualTrailAsync(
    ICTraderTradeClient client,
    TradePlan plan,
    TradePlanRuntimeState state,
    IReadOnlyDictionary<long, TradingPosition> byId,
    SymbolInfo symbol,
    CancellationToken cancellationToken
  )
  {
    var move = TradePlanExecutionEngine.PlanManualTrailStop(
      plan, state.HighestBookedTargetIndex + 1, state.Legs ?? [], symbol
    );
    if (move is not (decimal stop, string label))
    {
      return state;
    }
    var buy = plan.Analysis.Direction == "BUY";
    if (buy ? stop <= state.CurrentStop : stop >= state.CurrentStop)
    {
      return state;
    }
    state = await CancelUnfilledEntryLegsAsync(
      client, plan, state, "before_trail", cancellationToken
    );
    var openLegs = (state.Legs ?? [])
      .Where(leg =>
        leg.BrokerPositionId is long id
        && byId.ContainsKey(id)
        && leg.RemainingVolume > 0
      )
      .ToArray();
    if (openLegs.Length == 0)
    {
      return state;
    }
    var ok = true;
    foreach (var leg in openLegs)
    {
      try
      {
        await client.AmendPositionStopLossAsync(
          leg.BrokerPositionId!.Value, stop, cancellationToken
        );
      }
      catch (Exception exception)
      {
        ok = false;
        log(
          $"v8 manual trail amend failed id={plan.PlanId} leg={leg.LegId} "
          + $"message={exception.Message}"
        );
      }
    }
    if (!ok)
    {
      return state;
    }
    state = state with { CurrentStop = stop };
    await PersistStateAsync(state, cancellationToken);
    log($"v8 manual stop trailed id={plan.PlanId} stop={stop} to={label}");
    var ordinal = state.HighestBookedTargetIndex + 1;
    await PublishEventAsync(
      "sl_moved",
      $"SL MOVED to {stop} (trail {label})",
      plan,
      cancellationToken,
      positionId: state.PositionId,
      price: stop,
      eventKey: $"sl_trail_TP{ordinal}"
    );
    return state;
  }

  private static bool NeedsSubmittedReconcile(TradePlanRuntimeState state) =>
    state.Stage is TradePlanRuntimeStage.Submitted
      or TradePlanRuntimeStage.PartiallyOpen
    || (state.Legs?.Any(leg =>
        leg.Stage is TradePlanLegStages.Pending or TradePlanLegStages.Submitted
        || (leg.BrokerOrderId is not null && leg.BrokerPositionId is null)
      ) ?? false);

  private static bool IsManagingStage(TradePlanRuntimeState state) =>
    (
      state.Stage is TradePlanRuntimeStage.Open
        or TradePlanRuntimeStage.PartiallyOpen
        or TradePlanRuntimeStage.FullyOpen
    )
    && (
      state.PositionId is not null
      || (state.Legs?.Any(leg => leg.BrokerPositionId is not null) ?? false)
    )
    && state.GroupStage != TradePlanGroupStages.RecoveryRequired;

  private static TradePlanRuntimeState AdoptFilledLeg(
    TradePlanRuntimeState state,
    string legId,
    TradingPosition position,
    decimal absoluteStop,
    long filledAt
  )
  {
    var legs = (state.Legs ?? []).ToList();
    var idx = legs.FindIndex(leg => leg.LegId == legId);
    if (idx < 0)
    {
      legs.Add(new TradePlanLegRuntimeState(
        LegId: legId,
        IntendedPrice: position.EntryPrice,
        DeclaredRatio: 0m,
        IntendedVolume: position.Volume,
        IntendedLots: 0m,
        ClientOrderId: position.ClientOrderId,
        BrokerPositionId: position.PositionId,
        FilledAt: filledAt,
        FillPrice: position.EntryPrice,
        FilledVolume: position.Volume,
        RemainingVolume: position.Volume,
        Stage: TradePlanLegStages.Filled
      ));
    }
    else
    {
      var prior = legs[idx];
      legs[idx] = prior with
      {
        BrokerPositionId = position.PositionId,
        BrokerOrderId = prior.BrokerOrderId,
        FilledAt = filledAt,
        FillPrice = position.EntryPrice,
        FilledVolume = position.Volume,
        RemainingVolume = position.Volume,
        Stage = TradePlanLegStages.Filled,
      };
    }
    return AggregateState(
      state with
      {
        Legs = legs,
        GroupAbsoluteStop = absoluteStop,
        CurrentStop = state.CurrentStop == 0 ? absoluteStop : state.CurrentStop,
        Stage = DeriveRuntimeStage(legs),
        GroupStage = DeriveGroupStage(legs),
      }
    );
  }

  private async Task<TradePlanRuntimeState> AmendAndVerifyLegStopAsync(
    ICTraderTradeClient client,
    SymbolInfo symbol,
    TradePlanRuntimeState state,
    string legId,
    decimal absoluteStop,
    CancellationToken cancellationToken
  )
  {
    var legs = (state.Legs ?? []).ToList();
    var idx = legs.FindIndex(leg => leg.LegId == legId);
    if (idx < 0 || legs[idx].BrokerPositionId is not long positionId)
    {
      return state;
    }
    try
    {
      await client.AmendPositionStopLossAsync(
        positionId, absoluteStop, cancellationToken
      );
    }
    catch (Exception exception) when (IsPositionNotFound(exception))
    {
      // The broker closed it between our snapshot and this amend (10 Dec 2026, 13:30: a news spike filled and stopped resting orders inside one poll,
      // and this error restarted the whole session). The next reconcile classifies the vanished leg and settlement books its deal.
      legs[idx] = legs[idx] with { LastError = "position_not_found" };
      log($"v8 stop amend skipped, position gone id={state.PlanId} leg={legId} position={positionId}");
      return AggregateState(state with { Legs = legs });
    }
    catch (Exception exception) when (IsBrokerStopRejection(exception))
    {
      // A broker-side stop geometry rejection is terminal for this exact
      // amend, not a reason to replay an already accepted entry. Keep the
      // position mapped to its leg and leave StopVerified=false so recovery
      // can inspect it without losing the durable broker identity.
      legs[idx] = legs[idx] with { LastError = exception.Message };
      log(
        $"v8 stop amend rejected id={state.PlanId} leg={legId} "
        + $"message={exception.Message}"
      );
      // A fill already beyond its own stop (a fast move between the decision
      // quote and the fill) can never accept that stop and the thesis is
      // already invalidated: close it now instead of leaving it unprotected.
      // The next reconcile books the vanished position as a stop-out because
      // its exit is beyond the protective stop.
      var rejected = legs[idx];
      if (
        FillIsBeyondStop(state.Direction, rejected.FillPrice, absoluteStop)
        && rejected.RemainingVolume > 0
      )
      {
        try
        {
          await client.ClosePositionAsync(
            positionId, rejected.RemainingVolume, cancellationToken
          );
          log(
            $"v8 filled beyond stop, position closed id={state.PlanId} "
            + $"leg={legId} fill={rejected.FillPrice} stop={absoluteStop}"
          );
        }
        catch (Exception closeException)
        {
          log(
            $"v8 filled beyond stop, close failed id={state.PlanId} "
            + $"leg={legId} message={closeException.Message}"
          );
        }
      }
      return AggregateState(state with { Legs = legs });
    }
    var positions = await client.ReconcilePositionsAsync(cancellationToken);
    var position = positions.FirstOrDefault(item => item.PositionId == positionId);
    var tick = StopTrailPlanner.RequireTickSize(symbol);
    var verified = position?.StopLoss is decimal stop
      && Math.Abs(stop - absoluteStop) <= tick;
    legs[idx] = legs[idx] with { StopVerified = verified };
    var allVerified = legs
      .Where(leg => leg.BrokerPositionId is not null && leg.RemainingVolume > 0)
      .All(leg => leg.StopVerified);
    return AggregateState(
      state with
      {
        Legs = legs,
        GroupAbsoluteStop = absoluteStop,
        CurrentStop = absoluteStop,
        GroupStopVerified = allVerified,
      }
    );
  }

  private static bool FillIsBeyondStop(
    string direction, decimal? fillPrice, decimal stop
  ) =>
    fillPrice is decimal fill
    && (direction == "BUY" ? stop >= fill : direction == "SELL" && stop <= fill);

  private static bool IsPositionNotFound(Exception exception) =>
    exception.Message.Contains("POSITION_NOT_FOUND", StringComparison.OrdinalIgnoreCase);

  private static bool IsBrokerStopRejection(Exception exception) =>
    exception.Message.Contains("TRADING_BAD_STOPS", StringComparison.OrdinalIgnoreCase);

  private static void ValidateLiveMarketStopGeometry(
    TradePlan plan,
    TradeDirection direction,
    decimal absoluteStop,
    SpotPrice quote,
    IReadOnlyList<DeclaredLeg>? declaredLegs = null
  )
  {
    var hasMarketOrder = plan.Entry.Type
      is TradePlanContract.EntryTypeMarket
      or TradePlanContract.EntryTypeMarketWatch;
    if (!hasMarketOrder && declaredLegs is not null)
    {
      hasMarketOrder = declaredLegs.Any(leg =>
        ResolveLegUsesMarket(leg, direction, quote)
      );
    }
    if (!hasMarketOrder)
    {
      return;
    }

    // cTrader validates a BUY stop against the live BID and a SELL stop
    // against the live ASK. The plan contract validates the declared entry
    // geometry, but a market leg can cross that stop while waiting in the
    // stream/poll pipeline. Reject before the first broker call instead of
    // submitting an unprotected/wrong-side position.
    var executableSide = direction == TradeDirection.Buy ? quote.Bid : quote.Ask;
    var valid = direction == TradeDirection.Buy
      ? absoluteStop < executableSide
      : absoluteStop > executableSide;
    if (!valid)
    {
      var side = direction == TradeDirection.Buy ? "BID" : "ASK";
      throw new TradePlanContractException(
        $"live market stop geometry invalid: {direction} stop={absoluteStop} "
        + $"must be {(direction == TradeDirection.Buy ? "below" : "above")} "
        + $"current {side}={executableSide}"
      );
    }
  }

  private static TradePlanRuntimeState AggregateState(TradePlanRuntimeState state)
  {
    var legs = state.Legs ?? [];
    var filled = legs.Sum(leg => leg.FilledVolume);
    var remaining = legs.Sum(leg => leg.RemainingVolume);
    var weighted = TradePlanJson.WeightedFillPrice(legs);
    var positionId = legs
      .Select(leg => leg.BrokerPositionId)
      .FirstOrDefault(id => id is not null)
      ?? state.PositionId;
    var pending = legs
      .Where(leg => leg.BrokerOrderId is not null && leg.BrokerPositionId is null)
      .Select(leg => leg.BrokerOrderId!.Value)
      .ToArray();
    return state with
    {
      SchemaVersion = TradePlanRuntimeStateSchema.Current,
      Legs = legs,
      TotalFilledVolume = filled,
      RemainingVolume = remaining,
      EntryFillPrice = weighted ?? state.EntryFillPrice,
      GroupWeightedFillPrice = weighted ?? state.GroupWeightedFillPrice,
      PositionId = positionId,
      PendingOrderIds = pending.Length > 0 ? pending : state.PendingOrderIds,
      // Preserve Submitting while a mid-ladder submit is still in progress so
      // EvaluatePendingEntryPlansAsync keeps finishing remaining legs.
      Stage = state.Stage is TradePlanRuntimeStage.Submitting
        ? TradePlanRuntimeStage.Submitting
        : DeriveRuntimeStage(legs),
      GroupStage = state.GroupStage == TradePlanGroupStages.RecoveryRequired
        ? state.GroupStage
        : state.Stage is TradePlanRuntimeStage.Submitting
          ? TradePlanGroupStages.Submitting
          : DeriveGroupStage(legs),
    };
  }

  private static TradePlanRuntimeStage DeriveRuntimeStage(
    IReadOnlyList<TradePlanLegRuntimeState> legs
  )
  {
    if (legs.Count == 0)
    {
      return TradePlanRuntimeStage.Submitted;
    }
    var open = legs.Count(leg =>
      leg.BrokerPositionId is not null
      && leg.RemainingVolume > 0
      && leg.Stage is not TradePlanLegStages.Closed
    );
    var pending = legs.Count(leg =>
      leg.BrokerPositionId is null
      && (
        leg.BrokerOrderId is not null
        || leg.Stage is TradePlanLegStages.Pending or TradePlanLegStages.Submitted
      )
    );
    if (open > 0 && pending > 0)
    {
      return TradePlanRuntimeStage.PartiallyOpen;
    }
    if (open > 0)
    {
      return TradePlanRuntimeStage.FullyOpen;
    }
    if (pending > 0)
    {
      return TradePlanRuntimeStage.Submitted;
    }
    if (legs.All(leg => leg.Stage == TradePlanLegStages.Closed))
    {
      return TradePlanRuntimeStage.Closed;
    }
    // No leg open or pending and every remaining leg is a terminal
    // non-fill (cancelled/expired/rejected, none ever reached a broker
    // position) — there is genuinely nothing left to submit, wait for, or
    // manage. Reuse Closed rather than adding a new enum value; the
    // GroupStage string below still distinguishes "never filled, fully
    // cancelled" from a real fill that later closed.
    if (legs.All(leg =>
      leg.Stage is TradePlanLegStages.Cancelled
        or TradePlanLegStages.Expired
        or TradePlanLegStages.Rejected
        or TradePlanLegStages.Closed
    ))
    {
      return TradePlanRuntimeStage.Closed;
    }
    return TradePlanRuntimeStage.Submitted;
  }

  private static string DeriveGroupStage(IReadOnlyList<TradePlanLegRuntimeState> legs)
  {
    var stage = DeriveRuntimeStage(legs);
    if (
      stage == TradePlanRuntimeStage.Closed
      && legs.Count > 0
      && legs.All(leg => leg.FilledVolume == 0)
      && legs.Any(leg => leg.Stage == TradePlanLegStages.Cancelled)
    )
    {
      // Never opened at all (no leg ever filled) and at least one leg was
      // cancelled - distinct from Closed, which implies a real fill that
      // was later managed/closed with realized pips.
      return TradePlanGroupStages.Cancelled;
    }
    return stage switch
    {
      TradePlanRuntimeStage.PartiallyOpen => TradePlanGroupStages.PartiallyOpen,
      TradePlanRuntimeStage.FullyOpen or TradePlanRuntimeStage.Open
        => TradePlanGroupStages.FullyOpen,
      TradePlanRuntimeStage.Submitted => TradePlanGroupStages.Submitted,
      TradePlanRuntimeStage.Closed => TradePlanGroupStages.Closed,
      _ => TradePlanGroupStages.Submitted,
    };
  }

  private sealed record DeclaredLeg(
    string LegId,
    decimal Price,
    decimal Ratio,
    long Volume,
    decimal Lots,
    string? OrderType = null
  );

  // ZL-1: a LADDER leg other than the first must be a real resting order. That
  // is every leg declared LIMIT (market_with_limit_scale L2+, the planner's
  // risk leg) and every undeclared leg of a limit_ladder after L1, which would
  // otherwise be fired as a MARKET order the moment its price is at or through
  // the quote - a deeper DCA leg filled at the current price next to L1. A
  // single_limit entry is one deliberate order and keeps its own semantics;
  // L1 of a limit_ladder keeps marketable detection (it may be the chase at
  // the quote).
  private static bool IsGuardedLimitLeg(
    TradePlan plan,
    DeclaredLeg declared,
    int index
  )
  {
    if (
      plan.Entry.Type
        is not (TradePlanContract.EntryTypeLimitLadder
          or TradePlanContract.EntryTypeMarketWithLimitScale)
    )
    {
      return false;
    }
    if (
      string.Equals(
        declared.OrderType,
        TradePlanContract.OrderTypeLimit,
        StringComparison.OrdinalIgnoreCase
      )
    )
    {
      return true;
    }
    return index > 0
      && plan.Entry.Type == TradePlanContract.EntryTypeLimitLadder
      && string.IsNullOrWhiteSpace(declared.OrderType);
  }

  /// <summary>
  /// Owner 30 Nov 2026: the entry legs of a ladder that declares its leg spacing (the XAU non-scalp ladder) are always placed: never skipped by the resting
  /// guard. The planner's risk leg is not an entry leg and keeps the guard.
  /// </summary>
  private static bool IsFullVolumeLadderLeg(TradePlan plan, DeclaredLeg declared) =>
    plan.Entry.MinLegSpacing is decimal spacing
    && spacing > 0m
    && plan.Entry.Type
      is TradePlanContract.EntryTypeLimitLadder
        or TradePlanContract.EntryTypeMarketWithLimitScale
    && !IsReactionRiskLeg(declared.LegId);

  /// <summary>
  /// Owner 30 Nov 2026: when L1 of a full-volume ladder entered at market, the later entry legs keep their declared distance from L1's REAL fill (on a
  /// live XAU ladder one and two steps toward the stop), not from the planned L1 price: a market fill a few cents off the plan otherwise left L2 under the
  /// minimum spacing from L1 and the guard dropped it with its volume (production 30 Nov: L1 filled 3663.98, L2 3663.00 skipped). The stop never moves,
  /// and a re-anchored price at or beyond it keeps the declared price.
  /// </summary>
  private static DeclaredLeg ReanchorOnMarketFill(
    TradePlan plan,
    DeclaredLeg declared,
    int index,
    IReadOnlyList<DeclaredLeg> declaredLegs,
    IReadOnlyList<TradePlanLegRuntimeState> runtimeLegs,
    TradeDirection direction,
    decimal absoluteStop,
    SymbolInfo symbol,
    Action<string> log
  )
  {
    if (index <= 0 || !IsFullVolumeLadderLeg(plan, declared) || declaredLegs.Count == 0)
    {
      return declared;
    }
    // L1 already has a fill when the later legs are submitted only when it entered at market (a declared market L1, or a limit L1 the live price was
    // already through). A resting L1 has none yet and the declared prices stand.
    var first = runtimeLegs.FirstOrDefault(leg => leg.LegId == declaredLegs[0].LegId);
    if (first?.FillPrice is not decimal fill || fill <= 0m)
    {
      return declared;
    }
    // Shift the later entry legs by L1's slippage: their declared distances from L1 (one and two steps on a live XAU ladder) are kept from the real fill.
    var buy = direction == TradeDirection.Buy;
    // RC-1: when L1 itself filled beyond the declared execution ceiling (broker slippage the pre-submission gate cannot see), the later legs keep their declared prices: shifting
    // them with a fill that is already past the ceiling would only invert or bunch the ladder.
    if (
      plan.Entry.MaxStopDistance is decimal fillCeiling
      && (buy ? fill - absoluteStop : absoluteStop - fill) > fillCeiling
    )
    {
      return declared;
    }
    var price = decimal.Round(
      declared.Price + (fill - declaredLegs[0].Price),
      symbol.Digits,
      MidpointRounding.AwayFromZero
    );
    if (buy ? price <= absoluteStop : price >= absoluteStop)
    {
      return declared;
    }
    // RC-1: re-anchoring never carries a later leg past the declared execution ceiling (L1 filled worse than planned); the declared price then stands.
    if (
      plan.Entry.MaxStopDistance is decimal ceiling
      && (buy ? price - absoluteStop : absoluteStop - price) > ceiling
    )
    {
      return declared;
    }
    if (price != declared.Price)
    {
      log(
        $"v8 ladder leg re-anchored id={plan.PlanId} leg={declared.LegId} "
        + $"planned={declared.Price.ToString(CultureInfo.InvariantCulture)} "
        + $"l1_fill={fill.ToString(CultureInfo.InvariantCulture)} price={price.ToString(CultureInfo.InvariantCulture)}"
      );
    }
    return declared with { Price = price };
  }

  private static bool ResolveLegUsesMarket(
    DeclaredLeg declared,
    TradeDirection direction,
    SpotPrice quote
  )
  {
    return TradePlanContract.LegUsesMarketOrder(
      declared.OrderType,
      declared.Price,
      direction == TradeDirection.Buy,
      quote.Bid,
      quote.Ask
    );
  }

  // Owner 2026-09-16: reaction-family "trade-off" risk leg - resting
  // deliberately close to the stop: if price nearly invalidates the setup
  // before reversing, this leg still catches a much deeper (better) fill than
  // L1/L2 ever would; if price keeps going instead, the small fixed size caps
  // the extra loss. Owner 2026-10-08: the PLANNER declares it (entry.risk_leg:
  // price and lots, see algo-bot app/autotrade/risk_leg.py) and the card prints
  // it; this runtime only places the declared leg under the fixed id below.
  private const string ReactionRiskLegId = "RISK";

  /// <summary>
  /// True for the leg <see cref="ReactionRiskLegId"/> the plan declares - used
  /// wherever a group's realized/loss pips must exclude this leg's own
  /// contribution unless a genuine TP was actually archived, mirroring
  /// AutoTradeEngine's IsManualRiskLeg/includeRiskLeg for Manual Algo.
  /// </summary>
  public static bool IsReactionRiskLeg(string legId) =>
    string.Equals(legId, ReactionRiskLegId, StringComparison.Ordinal);

  private static IReadOnlyList<DeclaredLeg> BuildDeclaredLegs(
    TradePlan plan,
    TradePlanVolumePlan volumePlan,
    SymbolInfo symbol
  )
  {
    if (plan.Entry.Type == TradePlanContract.EntryTypeSingleLimit)
    {
      return
      [
        new DeclaredLeg(
          "L1",
          plan.Entry.OrderPrice!.Value,
          1m,
          volumePlan.TotalVolume,
          volumePlan.TotalVolume / (decimal)symbol.LotSize,
          TradePlanContract.OrderTypeLimit
        ),
      ];
    }
    var planLegs = plan.Entry.Legs ?? [];
    // market_with_limit_scale defaults: L1 market, L2+ limit when omitted.
    return planLegs
      .Select((leg, index) => (leg, index))
      .Zip(
        volumePlan.Slices,
        (pair, slice) =>
        {
          var (leg, index) = pair;
          var orderType = leg.OrderType;
          if (
            string.IsNullOrWhiteSpace(orderType)
            && plan.Entry.Type == TradePlanContract.EntryTypeMarketWithLimitScale
          )
          {
            orderType = index == 0
              ? TradePlanContract.OrderTypeMarket
              : TradePlanContract.OrderTypeLimit;
          }
          return new DeclaredLeg(
            string.IsNullOrWhiteSpace(leg.LegId) ? slice.TargetId : leg.LegId,
            leg.Price,
            leg.VolumeRatio,
            slice.Volume,
            slice.Volume / (decimal)symbol.LotSize,
            orderType
          );
        }
      )
      .Select((leg, index) =>
        string.IsNullOrWhiteSpace(leg.LegId)
          ? leg with { LegId = $"L{index + 1}" }
          : leg
      )
      .ToArray();
  }

  private static void EnsurePlannedLegs(
    List<TradePlanLegRuntimeState> runtimeLegs,
    IReadOnlyList<DeclaredLeg> declared,
    TradePlan plan
  )
  {
    foreach (var item in declared)
    {
      var existingIndex = runtimeLegs.FindIndex(leg => leg.LegId == item.LegId);
      if (existingIndex >= 0)
      {
        var existing = runtimeLegs[existingIndex];
        // A rejected pre-fix submission can leave a planned leg with the old
        // overlong broker identity. Migrate only before any broker object is
        // owned; live legacy orders retain their old exact identity.
        if (
          existing.BrokerOrderId is null
          && existing.BrokerPositionId is null
          && !string.Equals(
            existing.ClientOrderId,
            TradePlanOwnership.FormatClientOrderId(plan.PlanId, item.LegId),
            StringComparison.Ordinal
          )
        )
        {
          runtimeLegs[existingIndex] = existing with
          {
            ClientOrderId = TradePlanOwnership.FormatClientOrderId(
              plan.PlanId, item.LegId
            ),
          };
        }
        continue;
      }
      runtimeLegs.Add(new TradePlanLegRuntimeState(
        LegId: item.LegId,
        IntendedPrice: item.Price,
        DeclaredRatio: item.Ratio,
        IntendedVolume: item.Volume,
        IntendedLots: item.Lots,
        ClientOrderId: TradePlanOwnership.FormatClientOrderId(
          plan.PlanId, item.LegId
        ),
        Stage: TradePlanLegStages.Planned
      ));
    }
  }

  private static void UpsertLeg(
    List<TradePlanLegRuntimeState> legs,
    TradePlanLegRuntimeState updated
  )
  {
    var idx = legs.FindIndex(leg => leg.LegId == updated.LegId);
    if (idx < 0)
    {
      legs.Add(updated);
    }
    else
    {
      legs[idx] = updated with { Revision = legs[idx].Revision + 1 };
    }
  }

  private static int IndexOfTarget(TradePlan plan, string targetId)
  {
    for (var index = 0; index < plan.Targets.Count; index++)
    {
      if (plan.Targets[index].TargetId == targetId)
      {
        return index;
      }
    }
    return -1;
  }

  /// <summary>
  /// Highest take-profit actually booked before this close. NextTargetIndex
  /// also advances for touched targets whose partial was too small to book,
  /// so it must never be used as the archive source.
  /// </summary>
  private static string? HighestBookedTargetId(
    TradePlan plan,
    TradePlanRuntimeState state
  )
  {
    if (state.HighestBookedTargetIndex < 0 || plan.Targets.Count == 0)
    {
      return null;
    }
    var index = Math.Min(
      state.HighestBookedTargetIndex,
      plan.Targets.Count - 1
    );
    return plan.Targets[index].TargetId;
  }

  /// <summary>
  /// The single most favourable fill in the group (lowest for BUY, highest
  /// for SELL), RISK leg included. Same rule as Manual Algo's
  /// GroupDeepestEntryPrice(includeRiskLeg: true) for a take-profit event:
  /// the owner reads the whole zone as one trade, so a target is measured
  /// from the best price any leg got, not from a volume-weighted blend.
  /// </summary>
  private static decimal? GroupBestFillPrice(
    TradePlan plan,
    TradePlanRuntimeState state
  )
  {
    var fills = (state.Legs ?? [])
      .Where(leg => leg.FillPrice is > 0 && leg.FilledVolume > 0)
      .Select(leg => leg.FillPrice!.Value)
      .ToArray();
    if (fills.Length == 0)
    {
      return null;
    }
    return string.Equals(
      plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase
    )
      ? fills.Min()
      : fills.Max();
  }

  /// <summary>
  /// The pips of risk realized R is divided by: from the group's fill to the ORIGINAL
  /// stop (never the trailed or break-even stop). The RISK leg is never part of it -
  /// it rests deliberately close to the stop, so counting it would shrink the
  /// denominator and inflate R (Manual Algo's GroupDeepestEntryPrice excludes it
  /// for the same reason; trade_ops._achieved_rr). It still counts in the pips of an
  /// archived target, which is measured from the deepest fill including it.
  /// <list type="bullet">
  /// <item>A target was archived: the deepest NON-RISK fill.</item>
  /// <item>A full stop with no target: the weighted NON-RISK fill (the basis
  /// <see cref="SignedExitPips"/> measures the loss from), so a clean stop-out reads -1R.</item>
  /// </list>
  /// </summary>
  internal static decimal? GroupRiskPips(
    TradePlan plan, TradePlanRuntimeState? state, decimal pipSize, bool targetArchived
  )
  {
    if (state is null || plan.Stop.Price <= 0m || pipSize <= 0m)
    {
      return null;
    }
    var legs = (state.Legs ?? []).Where(leg => !IsReactionRiskLeg(leg.LegId)).ToArray();
    decimal? fill;
    if (targetArchived)
    {
      var fills = legs
        .Where(leg => leg.FillPrice is > 0 && leg.FilledVolume > 0)
        .Select(leg => leg.FillPrice!.Value)
        .ToArray();
      fill = fills.Length == 0
        ? state.EntryFillPrice
        : string.Equals(plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase)
          ? fills.Min()
          : fills.Max();
    }
    else
    {
      fill = TradePlanJson.WeightedFillPrice(legs) ?? state.EntryFillPrice;
    }
    if (fill is not decimal fillPrice || fillPrice <= 0m)
    {
      return null;
    }
    var risk = Math.Abs(fillPrice - plan.Stop.Price) / pipSize;
    return risk > 0m ? decimal.Round(risk, 1, MidpointRounding.AwayFromZero) : null;
  }

  /// <summary>
  /// The legs a broker-absent close must value: the legs that vanished, with the volume
  /// they still held when they vanished. The close handler zeroes a vanished leg's
  /// RemainingVolume before it finalizes, and VolumeWeightedPips skips legs without
  /// remaining volume, so valuing the zeroed legs dropped the stop-out loss and every
  /// full stop was reported as 0.0 pips (auto_trade_results.realized_pips).
  /// </summary>
  internal static List<TradePlanLegRuntimeState> LegsAsTheyHeldVolumeAtClose(
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    IReadOnlyList<(
      TradePlanLegRuntimeState Leg,
      PositionCloseReason Reason,
      decimal? ExitPrice
    )> reasons
  ) => legs
    .Select(leg => reasons
      .Where(item => item.Leg.LegId == leg.LegId)
      .Select(item => item.Leg)
      .FirstOrDefault() ?? leg)
    .ToList();

  /// <summary>
  /// The group's volume-weighted realized pips: the pips every target close already
  /// booked (BookedPipVolume) plus each leg's still-open volume closed at its exit
  /// price, over the whole filled volume. This is the trade's actual result in pips;
  /// ArchivedTargetPips is only the highest target reached, which overstates a
  /// trade whose remaining volume then stops out below it. Null when there is no
  /// filled volume or a leg that still held volume has no known exit price.
  /// </summary>
  internal static decimal? VolumeWeightedPips(
    TradePlan plan,
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    decimal bookedPipVolume,
    decimal pipSize,
    Func<TradePlanLegRuntimeState, decimal?> exitPriceFor
  )
  {
    var filled = legs.Sum(leg => leg.FilledVolume);
    if (filled <= 0 || pipSize <= 0m)
    {
      return null;
    }
    var buy = string.Equals(plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase);
    var pipVolume = bookedPipVolume;
    foreach (var leg in legs)
    {
      if (leg.RemainingVolume <= 0)
      {
        continue;
      }
      if (leg.FillPrice is not decimal fill || exitPriceFor(leg) is not decimal exit)
      {
        return null;
      }
      pipVolume += (buy ? exit - fill : fill - exit) / pipSize * leg.RemainingVolume;
    }
    return decimal.Round(pipVolume / filled, 2, MidpointRounding.AwayFromZero);
  }

  /// <summary>
  /// The initial risk of the whole filled group in pips, weighted like <see cref="VolumeWeightedPips"/>:
  /// every leg's filled volume times the distance from ITS OWN fill to the ORIGINAL plan stop, over the
  /// filled volume. Legs that entered at different prices (a zone ladder, the reaction risk leg that rests
  /// near the stop) carry different risk, and a net result measured over the whole filled volume has to be
  /// normalised by the same weighting, or a small leg with a small stop distance makes a full stop read as
  /// less than one R. Net R = VolumeWeightedPips / VolumeWeightedRiskPips. Null without a filled leg, a fill
  /// price or a stop beyond the fill.
  /// </summary>
  internal static decimal? VolumeWeightedRiskPips(
    TradePlan plan,
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    decimal pipSize
  )
  {
    var filled = legs.Sum(leg => leg.FilledVolume);
    if (filled <= 0 || pipSize <= 0m || plan.Stop.Price <= 0m)
    {
      return null;
    }
    var buy = string.Equals(plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase);
    var riskVolume = 0m;
    foreach (var leg in legs)
    {
      if (leg.FilledVolume <= 0)
      {
        continue;
      }
      if (leg.FillPrice is not decimal fill || fill <= 0m)
      {
        return null;
      }
      var distance = buy ? fill - plan.Stop.Price : plan.Stop.Price - fill;
      if (distance <= 0m)
      {
        return null; // the original stop is not beyond this fill: there was no initial risk to measure against
      }
      riskVolume += distance / pipSize * leg.FilledVolume;
    }
    return decimal.Round(riskVolume / filled, 2, MidpointRounding.AwayFromZero);
  }

  private int? ArchivedTargetPips(
    TradePlan plan,
    TradePlanRuntimeState state,
    string targetId,
    decimal? actualExitPrice = null
  )
  {
    var referenceFill = GroupBestFillPrice(plan, state)
      ?? state.GroupWeightedFillPrice
      ?? state.EntryFillPrice;
    var pipSize = PipSizeFor(plan.Symbol);
    if (
      pipSize <= 0
      || referenceFill is not decimal fillPrice
      || fillPrice <= 0
    )
    {
      return null;
    }
    var index = IndexOfTarget(plan, targetId);
    if (index < 0)
    {
      return null;
    }
    // Prefer the real close execution price over the planned target price --
    // slippage/spread mean they rarely match exactly, and the Telegram line
    // this feeds always shows the real fill price right next to this figure
    // (e.g. "TP1 · Fill: 154.362 · Achieved: +Npips"). Computing the pips
    // from a different price than the one displayed made the two numbers
    // visibly inconsistent (live 2026-09-07: Fill showed 154.362 but
    // Achieved was computed from the 154.357 target, off by 0.5 pip).
    // Falls back to the planned target price only when no real exit price
    // is available (e.g. FinalizeBrokerAbsentCloseAsync, where deal history
    // itself is the thing that's missing).
    var exitPrice = actualExitPrice ?? plan.Targets[index].Price;
    // Report realized direction vs fill — never abs() a losing chase-through
    // TP as "+1 pip achieved".
    var buy = string.Equals(
      plan.Analysis.Direction,
      "BUY",
      StringComparison.OrdinalIgnoreCase
    );
    var raw = buy
      ? (exitPrice - fillPrice) / pipSize
      : (fillPrice - exitPrice) / pipSize;
    if (raw <= 0)
    {
      return null;
    }
    return decimal.ToInt32(decimal.Round(
      raw,
      0,
      MidpointRounding.AwayFromZero
    ));
  }

  private int? SignedExitPips(
    TradePlan plan,
    TradePlanRuntimeState state,
    decimal exitPrice
  )
  {
    // Owner-directed 2026-09-16 (matching the Manual Algo risk-leg decision
    // in AutoTradeEngine.cs): this is only ever reached when no TP was
    // archived (see the sole call site's `highestTp is null` guard), so the
    // risk leg's own real fill must NOT drag the loss-pips reference toward
    // its own deliberately-deeper price - it only counts when archived as
    // part of a genuine TP win, which takes the other code path entirely.
    var referenceLegs = (state.Legs ?? [])
      .Where(leg => !IsReactionRiskLeg(leg.LegId))
      .ToArray();
    var weightedFill = TradePlanJson.WeightedFillPrice(referenceLegs) ?? state.EntryFillPrice;
    var pipSize = PipSizeFor(plan.Symbol);
    if (
      pipSize <= 0
      || weightedFill is not decimal fillPrice
      || fillPrice <= 0
    )
    {
      return null;
    }
    var buy = string.Equals(
      plan.Analysis.Direction,
      "BUY",
      StringComparison.OrdinalIgnoreCase
    );
    var raw = buy
      ? (exitPrice - fillPrice) / pipSize
      : (fillPrice - exitPrice) / pipSize;
    return decimal.ToInt32(decimal.Round(
      raw,
      0,
      MidpointRounding.AwayFromZero
    ));
  }
}

internal static class TradePlanStreamKeys
{
  public static string PlanKey(string planId) => $"execution:plan:{planId}";
}
