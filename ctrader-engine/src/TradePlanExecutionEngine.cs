namespace ApexVoid.CTraderFeed;

public enum TradePlanEntryAction
{
  Wait,
  SubmitMarket,
  SubmitLimit,
  SubmitLadder,
}

public sealed record TradePlanEntryDecision(
  TradePlanEntryAction Action,
  string? RejectReason = null
)
{
  public bool ShouldSubmit =>
    RejectReason is null && Action != TradePlanEntryAction.Wait;
}

// TargetId holds a TP target_id for... actually never a TP target_id in
// practice (see CalculateVolume) - it holds an entry LegId for
// limit_ladder entries, the only case Slices is ever populated/consumed
// (TradePlanRuntime.SubmitEntryAsync zips it against plan.Entry.Legs).
// TP-target close volume is computed live from RemainingVolume at each
// target hit (see TradePlanRuntime.ManageOpenPositionsAsync) and never
// reads Slices - so Slices must never be sized off plan.Targets.
public sealed record TradePlanVolumeSlice(string TargetId, long Volume);

public sealed record TradePlanVolumePlan(
  long TotalVolume,
  IReadOnlyList<TradePlanVolumeSlice> Slices
);

public sealed record TradePlanBreakEvenResult(
  decimal DesiredStop,
  decimal NewStop,
  bool Improved
);

/// <summary>
/// Pure decision logic for the TradePlan execution path. Every method here is a
/// mechanical function of a TradePlan's own already-declared values plus
/// live broker-observed inputs (quote, spread, fill price, account
/// balance, tick size) - none of them classify regime, select a strategy,
/// resolve an execution route, or compute a structural stop. See
/// docs/execution.md. The dependency boundary (this file
/// never calls StructureStopPlanner, ResolveExecutionRoute,
/// BuildOpposingZoneContext, StructuralStopIdentityMatches, or
/// PlansMatchWithinTolerance) is enforced by
/// TradePlanExecutionEngineDependencyTests.cs.
///
/// This is not yet wired into AutoTradeEngine.RunSessionAsync - broker
/// order submission, fill reconciliation, and restart recovery for TradePlan
/// plans are a later phase. This class only decides *what* to do; a caller
/// still has to actually call ICTraderTradeClient.
/// </summary>
public static class TradePlanExecutionEngine
{
  /// <summary>Why a resting limit leg was not submitted (persisted on the leg as "skipped:&lt;reason&gt;").</summary>
  public const string LegSkippedMarketable = "limit_leg_marketable";
  public const string LegSkippedCollision = "leg_price_collides_with_sibling";

  /// <summary>
  /// ZL-1: the last check before a LIMIT leg of a ladder reaches the broker. A
  /// limit is a resting order or it is nothing: a BUY limit at or above the live
  /// ask (a SELL limit at or below the bid) fills at once at the current price,
  /// the same price as the leg before it - exactly what a DCA ladder exists to
  /// avoid. So, judged on the leg's own declared price, the live quote and the
  /// legs already owned (submitted pending, or filled at their real price):
  ///   - not meaningfully off the market (at least max(spread, one tick) beyond
  ///     the executable side) -> skipped, the price moved through it;
  ///   - within the declared minimum spacing (or on the same tick when none was
  ///     declared) of a sibling -> skipped.
  /// A skipped leg is never resubmitted at another price and its size is never
  /// moved to another leg: the plan declared those prices and that risk. Returns
  /// null when the leg may be submitted.
  /// </summary>
  public static string? GuardRestingLeg(
    bool buy,
    decimal legPrice,
    decimal bid,
    decimal ask,
    decimal tickSize,
    decimal? minLegSpacing,
    IEnumerable<decimal> siblingPrices
  )
  {
    var spread = Math.Max(0m, ask - bid);
    var buffer = Math.Max(spread, tickSize > 0m ? tickSize : 0m);
    var resting = buy ? legPrice <= ask - buffer : legPrice >= bid + buffer;
    if (!resting)
    {
      return LegSkippedMarketable;
    }
    var floor = minLegSpacing is decimal spacing && spacing > 0m
      ? spacing
      : (tickSize > 0m ? tickSize : 0m);
    foreach (var sibling in siblingPrices)
    {
      var gap = Math.Abs(legPrice - sibling);
      var collides = floor > 0m ? gap < floor : gap == 0m;
      if (collides)
      {
        return LegSkippedCollision;
      }
    }
    return null;
  }

  public static TradePlan? DegradeScalpLadderForMinVolume(
    TradePlan plan,
    long totalVolume,
    SymbolInfo symbol
  )
  {
    if (
      plan.Analysis.StrategyFamily != "scalp"
      || plan.Sizing.Mode != "risk"
      || plan.Targets.Count != 2
      || totalVolume <= 0
      || symbol.MinVolume <= 0
      || symbol.StepVolume <= 0
    )
    {
      return null;
    }
    // The 1R/2R scalp book is an equal two-exit ladder. Both halves must
    // be broker-minimum, step-aligned volumes; otherwise TP1 would silently
    // collapse and leave a malformed runner. Keep the final target only.
    var requiresDegrade = totalVolume < checked(2 * symbol.MinVolume)
      || totalVolume % checked(2 * symbol.StepVolume) != 0;
    if (!requiresDegrade)
    {
      return null;
    }
    var finalTarget = plan.Targets[^1] with { CloseRatio = 1m };
    return plan with
    {
      Targets = [finalTarget],
      Management = plan.Management with
      {
        BeAfterTargetId = null,
        TrailAfterTargetId = null,
        TrailToTargetId = null,
      },
    };
  }

  /// <summary>
  /// RC-1: the execution risk ceiling (<c>entry.max_stop_distance</c>) as a gate on an order that fills at the market. A plan that declares it guarantees every PLANNED price is
  /// within it (the contract refuses the plan otherwise); this judges the LIVE executable price (the ask for a BUY, the bid for a SELL) at the moment of submission, so a
  /// quote that has run past the ceiling waits instead of filling past it. The stop is never moved and the price never accepted: a plan planned exactly at the ceiling permits no
  /// adverse movement at all. null ceiling = not declared (an older plan, FX, scalps): no judgement. Broker slippage between this check and the fill can still exceed it.
  /// </summary>
  public const string RiskCeilingExceededAtSubmission = "risk_cap_exceeded_at_submission";

  public static bool ExceedsRiskCeiling(TradePlan plan, bool buy, decimal executablePrice) =>
    plan.Entry.MaxStopDistance is decimal ceiling
    && (buy ? executablePrice - plan.Stop.Price : plan.Stop.Price - executablePrice) > ceiling;

  private static TradePlanEntryDecision? RiskCeilingGuard(TradePlan plan, decimal bid, decimal ask)
  {
    if (plan.Entry.MaxStopDistance is null)
    {
      return null;
    }
    var buy = string.Equals(plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase);
    var live = buy ? ask : bid;
    var fillsAtMarket = plan.Entry.Type switch
    {
      TradePlanContract.EntryTypeMarket or TradePlanContract.EntryTypeMarketWatch => true,
      TradePlanContract.EntryTypeLimitLadder or TradePlanContract.EntryTypeMarketWithLimitScale =>
        (plan.Entry.Legs ?? Array.Empty<TradePlanEntryLeg>()).Any(leg =>
          TradePlanContract.LegUsesMarketOrder(leg.OrderType, leg.Price, buy, bid, ask)
        ),
      _ => false,
    };
    return fillsAtMarket && ExceedsRiskCeiling(plan, buy, live)
      ? new TradePlanEntryDecision(TradePlanEntryAction.Wait, RiskCeilingExceededAtSubmission)
      : null;
  }

  public static TradePlanEntryDecision EvaluateEntry(
    TradePlan plan,
    decimal bid,
    decimal ask,
    decimal spreadTicks,
    long nowUnixSeconds,
    decimal tickSize = 0m
  )
  {
    if (nowUnixSeconds >= plan.Entry.ExpiresAt)
    {
      return new TradePlanEntryDecision(TradePlanEntryAction.Wait, "plan_expired");
    }
    if (RiskCeilingGuard(plan, bid, ask) is { } ceilingDecision)
    {
      return ceilingDecision;
    }
    return plan.Entry.Type switch
    {
      TradePlanContract.EntryTypeMarketWatch =>
        EvaluateMarketWatch(plan, bid, ask, spreadTicks),
      TradePlanContract.EntryTypeMarket =>
        EvaluateMarket(plan, bid, ask, spreadTicks, tickSize),
      TradePlanContract.EntryTypeSingleLimit =>
        EvaluateSingleLimit(plan, bid, ask),
      TradePlanContract.EntryTypeLimitLadder =>
        EvaluateLadder(plan, bid, ask, tickSize),
      TradePlanContract.EntryTypeMarketWithLimitScale =>
        EvaluateLadder(plan, bid, ask, tickSize),
      _ => new TradePlanEntryDecision(TradePlanEntryAction.Wait, "unknown_entry_type"),
    };
  }

  /// <summary>
  /// TL-LIVE-2: a one-price limit that declares a proximity is never chased. The
  /// limit is price-protected (a BUY limit at the line fills at the line or
  /// better), but once the executable quote has moved beyond the line against
  /// the trade by more than the declared proximity, price has left the line:
  /// the order is not submitted (and the plan expires with its projection).
  /// Without a declared proximity the entry is submitted as before.
  /// </summary>
  private static TradePlanEntryDecision EvaluateSingleLimit(
    TradePlan plan,
    decimal bid,
    decimal ask
  )
  {
    if (plan.Entry.Proximity is decimal proximity && plan.Entry.OrderPrice is decimal price)
    {
      var buy = string.Equals(plan.Analysis.Direction, "BUY", StringComparison.OrdinalIgnoreCase);
      var beyond = buy ? ask < price - proximity : bid > price + proximity;
      if (beyond)
      {
        return new TradePlanEntryDecision(
          TradePlanEntryAction.Wait,
          "entry_beyond_projected_line"
        );
      }
    }
    return new TradePlanEntryDecision(TradePlanEntryAction.SubmitLimit);
  }

  /// <summary>
  /// Owner-reported 2026-09-10 (real XAU BUY, Key Level): market_with_limit_
  /// scale's L1 leg is declared at the live quote when the plan is BUILT
  /// (Python trade_plan_builder.py, "L1 reference price is the live quote"),
  /// then submitted as an outright market order whenever TradePlanRuntime
  /// gets around to it - with no gap check between those two moments. A
  /// fast M5 break during that gap let the fill land at 4398.39 against a
  /// published zone topping out at 4397.65. EvaluateMarket already caps
  /// this exact failure mode for EntryTypeMarket (the 2026-08-24 HFS SELL
  /// fix below) via MaxSlippageTicks; limit_ladder/market_with_limit_scale
  /// never got the same cap even though Python already stamps
  /// max_slippage_ticks onto both. Apply the same cap here to every leg
  /// that would fire as an immediate market order (explicit order_type, or
  /// a resting limit already marketable) rather than a resting limit,
  /// which needs no cap since it cannot chase.
  /// </summary>
  private static TradePlanEntryDecision EvaluateLadder(
    TradePlan plan,
    decimal bid,
    decimal ask,
    decimal tickSize
  )
  {
    if (
      plan.Entry.Legs is { Count: > 0 } legs
      && plan.Entry.MaxSlippageTicks is int maxSlippage
      && maxSlippage >= 0
      && tickSize > 0m
    )
    {
      var buy = string.Equals(
        plan.Analysis.Direction,
        "BUY",
        StringComparison.OrdinalIgnoreCase
      );
      var maxAway = maxSlippage * tickSize;
      var liveQuote = buy ? ask : bid;
      foreach (var leg in legs)
      {
        var usesMarket = TradePlanContract.LegUsesMarketOrder(
          leg.OrderType, leg.Price, buy, bid, ask
        );
        if (!usesMarket)
        {
          continue;
        }
        if (
          (buy && liveQuote > leg.Price + maxAway)
          || (!buy && liveQuote < leg.Price - maxAway)
        )
        {
          return new TradePlanEntryDecision(
            TradePlanEntryAction.Wait,
            "slippage_exceeds_declared_limit"
          );
        }
      }
    }
    return new TradePlanEntryDecision(TradePlanEntryAction.SubmitLadder);
  }

  private static TradePlanEntryDecision EvaluateMarket(
    TradePlan plan,
    decimal bid,
    decimal ask,
    decimal spreadTicks,
    decimal tickSize
  )
  {
    if (plan.Entry.MaxSpreadTicks is int maxSpread && spreadTicks > maxSpread)
    {
      return new TradePlanEntryDecision(
        TradePlanEntryAction.Wait,
        "spread_exceeds_declared_limit"
      );
    }
    var buy = string.Equals(
      plan.Analysis.Direction,
      "BUY",
      StringComparison.OrdinalIgnoreCase
    );
    var entryQuote = buy ? ask : bid;

    // Never market-chase into/through the first take-profit. A fill already
    // past TP1 makes HasReachedTarget fire on the next poll and books a
    // "TP1 achieved" close that is often a loss vs fill.
    // Checked before slippage so the live 2026-08-24 failure mode reports
    // the more specific reason when both would apply.
    if (
      plan.Targets is { Count: > 0 }
      && HasReachedExitTarget(
        plan.Analysis.Direction,
        entryQuote,
        plan.Targets[0].Price
      )
    )
    {
      return new TradePlanEntryDecision(
        TradePlanEntryAction.Wait,
        "chase_through_target"
      );
    }

    // Live 2026-08-24 HFS SELL: stamped max_slippage_ticks=10 but never
    // enforced, so market chased 1+ points past order_price through TP1 and
    // booked a fake take-profit on a losing print. Cap adverse drift from
    // the admitted order_price when both are present.
    if (
      plan.Entry.OrderPrice is decimal orderPrice
      && plan.Entry.MaxSlippageTicks is int maxSlippage
      && maxSlippage >= 0
      && tickSize > 0m
    )
    {
      var maxAway = maxSlippage * tickSize;
      if (buy && entryQuote > orderPrice + maxAway)
      {
        return new TradePlanEntryDecision(
          TradePlanEntryAction.Wait,
          "slippage_exceeds_declared_limit"
        );
      }
      if (!buy && entryQuote < orderPrice - maxAway)
      {
        return new TradePlanEntryDecision(
          TradePlanEntryAction.Wait,
          "slippage_exceeds_declared_limit"
        );
      }
    }

    return new TradePlanEntryDecision(TradePlanEntryAction.SubmitMarket);
  }

  private static TradePlanEntryDecision EvaluateMarketWatch(
    TradePlan plan,
    decimal bid,
    decimal ask,
    decimal spreadTicks
  )
  {
    if (plan.Entry.ZoneLow is null || plan.Entry.ZoneHigh is null)
    {
      return new TradePlanEntryDecision(
        TradePlanEntryAction.Wait,
        "market_watch_missing_zone"
      );
    }
    // A zone can be narrower than the live spread (23:42 incident: a
    // 0.40-wide BUY zone, price genuinely traded inside it on the bid side
    // for a full minute, but the ask-only check below never saw it -
    // "outside_zone" for the whole 7-minute window despite a real touch).
    // The zone describes where price reacted, not a single execution side;
    // fire whenever the current tradable range [bid, ask] overlaps the
    // zone at all, not only when the single trade-side quote is strictly
    // contained. A spread wide enough to matter is still caught below by
    // MaxSpreadTicks - this only stops a normal, tight spread from making
    // a real zone touch invisible to the ask/bid-only check.
    if (ask < plan.Entry.ZoneLow.Value || bid > plan.Entry.ZoneHigh.Value)
    {
      return new TradePlanEntryDecision(TradePlanEntryAction.Wait, "outside_zone");
    }
    if (plan.Entry.MaxSpreadTicks is int maxSpread && spreadTicks > maxSpread)
    {
      return new TradePlanEntryDecision(
        TradePlanEntryAction.Wait,
        "spread_exceeds_declared_limit"
      );
    }
    return new TradePlanEntryDecision(TradePlanEntryAction.SubmitMarket);
  }

  /// <summary>
  /// Sizes volume from the plan's sizing contract and the live account
  /// snapshot. When sizing.mode=equity_table, volume comes from
  /// VolumePlanner.LotsForEquity(resolvedEquity) and RiskPercent is ignored.
  /// Plans without a sizing contract are rejected
  /// (sizing_contract_missing). For a limit_ladder entry, Slices
  /// are proportional to each entry LEG's own declared VolumeRatio (or
  /// sizing.leg_ratios when present) via SplitEntryVolume — never to
  /// plan.Targets.CloseRatio.
  /// </summary>
  public static TradePlanVolumePlan CalculateVolume(
    TradePlan plan,
    TradingAccountSnapshot account,
    decimal pipSize,
    decimal pipValuePerLot,
    SymbolInfo symbol
  ) => CalculateVolume(
    plan,
    EquityResolver.Resolve(account, openPositionCount: 0, pendingOrderCount: 0),
    pipSize,
    pipValuePerLot,
    symbol
  );

  /// <summary>
  /// Sizes from an already-resolved equity figure (arm/submit paths that
  /// know live open/pending exposure must Resolve first).
  /// </summary>
  public static TradePlanVolumePlan CalculateVolume(
    TradePlan plan,
    EquityResolution equity,
    decimal pipSize,
    decimal pipValuePerLot,
    SymbolInfo symbol
  )
  {
    if (equity.Equity <= 0)
    {
      throw new TradePlanContractException(
        "account equity/balance must be positive"
      );
    }
    if (pipSize <= 0 || pipValuePerLot <= 0)
    {
      throw new TradePlanContractException(
        "pip size and pip value must be positive"
      );
    }
    if (plan.Sizing is null)
    {
      throw new TradePlanContractException("sizing_contract_missing");
    }
    var tableLots = VolumePlanner.LotsForEquity(
      equity.Equity,
      VolumePlanner.IsFxInstrument(symbol)
    );
    if (tableLots <= 0)
    {
      throw new TradePlanContractException(
        $"equity {equity.Equity:N2} is below the $200 equity sizing floor"
      );
    }
    var sizedLots = plan.Sizing.Mode switch
    {
      "equity_table" => EquityTableLots(plan, equity.Equity, tableLots),
      // Scalp risk mode intentionally relies only on the plan's declared
      // entry/stop geometry plus broker-observed equity and pip value. It
      // must not recompute a structural stop. Per-trade sizing assumes the
      // scalp lane remains capped at one concurrent position.
      "risk" => RiskLots(plan, equity.Equity, pipSize, pipValuePerLot),
      _ => throw new TradePlanContractException(
        $"unsupported sizing mode '{plan.Sizing.Mode}'"
      ),
    };
    var maxVolumeLots = symbol.LotSize > 0
      ? (decimal)plan.Risk.MaxVolume / symbol.LotSize
      : 0m;
    // MaxVolume is a hard ceiling: never silently Min() the owner table lots
    // down (e.g. 0.11 → smaller). Python publishes a large broker-style
    // max_volume that the table already fits; a tighter ceiling rejects.
    if (maxVolumeLots > 0m && sizedLots > maxVolumeLots)
    {
      throw new TradePlanContractException("equity_table_above_broker_maximum");
    }
    if (
      symbol.MaxVolume > 0
      && symbol.LotSize > 0
      && sizedLots * symbol.LotSize > symbol.MaxVolume
    )
    {
      throw new TradePlanContractException("equity_table_above_broker_maximum");
    }
    var volume = VolumePlanner.VolumeForLots(sizedLots, symbol);
    if (volume <= 0)
    {
      throw new TradePlanContractException(
        $"{plan.Sizing.Mode} sizing produced a non-tradeable volume "
        + $"(table lots={tableLots:0.####}, sized lots={sizedLots:0.####}, "
        + $"plan max_volume lots={maxVolumeLots:0.####})"
      );
    }

    if (
      plan.Entry.Type is not TradePlanContract.EntryTypeLimitLadder
        and not TradePlanContract.EntryTypeMarketWithLimitScale
    )
    {
      // market, market_watch, and single_limit submit the full volume as one
      // order (TotalVolume) - no per-slice split exists to compute.
      return new TradePlanVolumePlan(volume, Array.Empty<TradePlanVolumeSlice>());
    }
    var legs = plan.Entry.Legs ?? Array.Empty<TradePlanEntryLeg>();
    if (legs.Count == 0)
    {
      throw new TradePlanContractException(
        $"{plan.Entry.Type} entry requires at least one leg"
      );
    }
    IReadOnlyList<decimal> ratios =
      plan.Sizing.LegRatios is { Count: > 0 } sizingRatios
        ? sizingRatios
        : legs.Select(leg => leg.VolumeRatio).ToArray();
    if (ratios.Count != legs.Count)
    {
      throw new TradePlanContractException(
        $"sizing.leg_ratios count {ratios.Count} does not match entry legs {legs.Count}"
      );
    }
    var slices = VolumePlanner.SplitEntryVolume(volume, symbol, ratios);
    if (slices.Count == 1 && legs.Count > 1)
    {
      // Split collapsed to a single entry — attach the full volume to the
      // first leg so SubmitEntryAsync still has one slice per submitted order
      // path decision; callers treating Count==1 as single_entry can detect it.
      return new TradePlanVolumePlan(
        volume,
        new[] { new TradePlanVolumeSlice(legs[0].LegId, volume) }
      );
    }
    return new TradePlanVolumePlan(
      volume,
      legs
        .Zip(slices, (leg, sliceVolume) => new TradePlanVolumeSlice(leg.LegId, sliceVolume))
        .ToArray()
    );
  }

  private static decimal EquityTableLots(
    TradePlan plan,
    decimal equity,
    decimal tableLots
  )
  {
    // Preserve the established equity-table lane byte-for-byte for reaction,
    // technique, and manual plans.
    var riskMultiplier = plan.Risk.RiskMultiplier;
    if (riskMultiplier <= 0m)
    {
      riskMultiplier = 1m;
    }
    if (riskMultiplier > 1m && equity < 2_000m)
    {
      riskMultiplier = 1.5m;
    }
    return decimal.Round(
      tableLots * riskMultiplier,
      2,
      MidpointRounding.AwayFromZero
    );
  }

  private static decimal RiskLots(
    TradePlan plan,
    decimal equity,
    decimal pipSize,
    decimal pipValuePerLot
  )
  {
    if (plan.Risk.RiskPercent <= 0m)
    {
      throw new TradePlanContractException("risk_percent_must_be_positive");
    }
    var entries = plan.Entry.EntryPrices();
    if (entries.Count == 0)
    {
      throw new TradePlanContractException("entry has no resolvable prices");
    }
    var worstFill = plan.Analysis.Direction == "BUY"
      ? entries.Max()
      : entries.Min();
    var stopPips = Math.Abs(worstFill - plan.Stop.Price) / pipSize;
    if (stopPips <= 0m)
    {
      throw new TradePlanContractException("risk_sizing_stop_pips_must_be_positive");
    }
    var budget = equity * plan.Risk.RiskPercent / 100m;
    return budget / (stopPips * pipValuePerLot);
  }

  public static bool HasReachedTarget(
    TradePlan plan,
    TradePlanTarget target,
    decimal currentPrice
  ) => HasReachedExitTarget(plan.Analysis.Direction, currentPrice, target.Price);

  /// <summary>
  /// BUY: exit at bid, need bid &gt;= target.
  /// SELL: exit at ask. Whole-number VIP handles (4323.00) get a 0.10 price
  /// cushion (~1 XAU pip) matching algo-bot <c>watcher._tp_hit</c> so ask
  /// sitting a few ticks above the handle still books. A 1.0-price cushion
  /// booked ~10 pips early (2026-08-14 #3 TP1 +22 vs posted +30).
  /// Decimal targets stay exact (<c>ask &lt;= target</c>).
  /// </summary>
  public const decimal SellWholeTpHandleCushion = 0.10m;

  public static bool HasReachedExitTarget(
    string direction,
    decimal exitQuote,
    decimal target
  )
  {
    if (string.Equals(direction, "BUY", StringComparison.OrdinalIgnoreCase))
    {
      return exitQuote >= target;
    }
    if (target == decimal.Truncate(target))
    {
      return exitQuote < target + SellWholeTpHandleCushion;
    }
    return exitQuote <= target;
  }

  /// <summary>
  /// True when the absolute target still sits on the profit side of the
  /// broker fill. SELL needs target &lt; fill; BUY needs target &gt; fill.
  /// Targets already behind the fill (chase-through) must be skipped, not
  /// booked as take-profit.
  /// </summary>
  public static bool TargetIsBeyondFill(
    string direction,
    decimal fillPrice,
    decimal targetPrice
  )
  {
    if (string.Equals(direction, "BUY", StringComparison.OrdinalIgnoreCase))
    {
      return targetPrice > fillPrice;
    }
    return targetPrice < fillPrice;
  }

  /// <summary>
  /// True when the live exit quote would realize a profit vs fill.
  /// </summary>
  public static bool ExitIsFavorableVsFill(
    string direction,
    decimal fillPrice,
    decimal exitQuote
  )
  {
    if (string.Equals(direction, "BUY", StringComparison.OrdinalIgnoreCase))
    {
      return exitQuote > fillPrice;
    }
    return exitQuote < fillPrice;
  }

  /// <summary>
  /// buffer_price = be_buffer_ticks * tick_size; BUY desired = fill +
  /// buffer, SELL desired = fill - buffer; never worsens an existing stop
  /// (BUY: max(current, desired), SELL: min(current, desired)). Uses only
  /// the broker-confirmed fill price - never the declared entry zone/order
  /// price - per docs/execution.md.
  /// </summary>
  public static TradePlanBreakEvenResult CalculateBreakEven(
    TradePlan plan,
    decimal brokerConfirmedFillPrice,
    decimal currentStop,
    SymbolInfo symbol
  )
  {
    // Not StopTrailPlanner.ProtectedBreakevenStop - that method computes a
    // conservative *floor* used to verify an existing stop already counts
    // as protected (entry - buffer for BUY), the opposite sign convention
    // from "move the stop past the fill by a buffer" used here. Only
    // RequireTickSize (pure symbol.Digits math) is shared.
    var bufferPrice = plan.Management.BeBufferTicks * StopTrailPlanner.RequireTickSize(symbol);
    var desired = plan.Analysis.Direction == "BUY"
      ? brokerConfirmedFillPrice + bufferPrice
      : brokerConfirmedFillPrice - bufferPrice;
    desired = decimal.Round(desired, symbol.Digits, MidpointRounding.AwayFromZero);
    var newStop = plan.Analysis.Direction == "BUY"
      ? Math.Max(currentStop, desired)
      : Math.Min(currentStop, desired);
    return new TradePlanBreakEvenResult(desired, newStop, newStop != currentStop);
  }

  /// <summary>
  /// Manual Algo ladder TP1 stop (the pre-V8 AutoTradeEngine rule): the whole
  /// group's stop goes to the plan's DEEPEST declared entry (the deep edge of
  /// the zone: highest for SELL, lowest for BUY), whether or not that leg
  /// filled. Every fill is at or better than it, so the group is protected
  /// without closing on the first retrace. It never loosens a held stop. Only
  /// when no declared entry is known does it fall back to the group-economic
  /// breakeven (the booked TP1 profit funds room below the remaining VWAP while
  /// the complete original group still locks the configured buffer), and when
  /// neither improves on the held stop, to the remaining volume's own protected
  /// breakeven (owner-reported 2026-09-21, manual 407; 2026-10-08, manual 9).
  /// </summary>
  public static TradePlanBreakEvenResult CalculateManualGroupBreakEven(
    TradePlan plan,
    IReadOnlyList<TradePlanLegRuntimeState> openLegs,
    long groupInitialVolume,
    decimal bookedPipVolume,
    decimal pipSize,
    decimal currentStop,
    SymbolInfo symbol,
    decimal? plannedDeepestEntry
  )
  {
    var remainingVolume = openLegs.Sum(leg => leg.RemainingVolume);
    if (
      openLegs.Count == 0
      || remainingVolume <= 0
      || groupInitialVolume <= 0
      || pipSize <= 0m
      || openLegs.Any(leg => leg.FillPrice is null)
    )
    {
      return CalculateBreakEven(
        plan,
        openLegs.Where(leg => leg.FillPrice is not null).Select(leg => leg.FillPrice!.Value)
          .DefaultIfEmpty(currentStop).Average(),
        currentStop,
        symbol
      );
    }
    var buy = plan.Analysis.Direction == "BUY";
    var weightedEntry = openLegs.Sum(leg => leg.FillPrice!.Value * leg.RemainingVolume)
      / remainingVolume;
    var tickSize = StopTrailPlanner.RequireTickSize(symbol);
    var bufferPrice = plan.Management.BeBufferTicks * tickSize;
    var bufferPips = bufferPrice / pipSize;
    var unfunded = bufferPips * groupInitialVolume - bookedPipVolume;
    var desired = buy
      ? weightedEntry + unfunded * pipSize / remainingVolume
      : weightedEntry - unfunded * pipSize / remainingVolume;
    if (plannedDeepestEntry is decimal deepest && deepest > 0m)
    {
      desired = deepest;
    }
    desired = buy ? Math.Max(desired, currentStop) : Math.Min(desired, currentStop);
    desired = buy
      ? decimal.Ceiling(desired / tickSize) * tickSize
      : decimal.Floor(desired / tickSize) * tickSize;
    desired = decimal.Round(desired, symbol.Digits, MidpointRounding.AwayFromZero);
    var improves = buy ? desired > currentStop : desired < currentStop;
    if (improves)
    {
      return new TradePlanBreakEvenResult(desired, desired, true);
    }
    return CalculateBreakEven(plan, weightedEntry, currentStop, symbol);
  }

  /// <summary>
  /// Manual Algo stop after a booked target ordinal (1-based) beyond TP1
  /// (the pre-V8 AutoTradeEngine rule). A multi-leg ladder goes to the actual
  /// shallow entry after TP2, TP1 being reserved for the TP3 trail. Later
  /// targets trail one target behind, except the second-to-last rung, which
  /// trails two behind so the runner keeps room before its final target. The
  /// final target has no trail. Returns null when there is no move to make.
  /// </summary>
  public static (decimal Stop, string Label)? PlanManualTrailStop(
    TradePlan plan,
    int completedOrdinal,
    IReadOnlyList<TradePlanLegRuntimeState> legs,
    SymbolInfo symbol
  )
  {
    var total = plan.Targets.Count;
    if (completedOrdinal < 2 || completedOrdinal >= total)
    {
      return null;
    }
    var buy = plan.Analysis.Direction == "BUY";
    var entryLegs = legs.Where(leg => !TradePlanRuntime.IsReactionRiskLeg(leg.LegId)).ToArray();
    if (completedOrdinal == 2 && entryLegs.Length > 1)
    {
      var filled = entryLegs.Where(leg => leg.FillPrice is not null).ToArray();
      if (filled.Length == 0)
      {
        return null;
      }
      var shallow = entryLegs[0].FillPrice is decimal first
        ? first
        : buy
          ? filled.Max(leg => leg.FillPrice!.Value)
          : filled.Min(leg => leg.FillPrice!.Value);
      return (
        decimal.Round(shallow, symbol.Digits, MidpointRounding.AwayFromZero),
        "shallow entry"
      );
    }
    int? resolved = null;
    if (completedOrdinal == total - 1 && completedOrdinal - 2 >= 1)
    {
      resolved = completedOrdinal - 2;
    }
    else if (completedOrdinal - 1 >= 1)
    {
      resolved = completedOrdinal - 1;
    }
    if (resolved is not int ordinal)
    {
      return null;
    }
    return (
      decimal.Round(plan.Targets[ordinal - 1].Price, symbol.Digits, MidpointRounding.AwayFromZero),
      $"TP{ordinal}"
    );
  }

  /// <summary>
  /// Resolves the target whose absolute price should protect the runner.
  /// Explicit plan management wins; short ladders (≤2 targets, typical
  /// fixed_rr 1R/2R) never apply the legacy trail. Longer ladders keep the
  /// established two-targets-behind behavior based on NextTargetIndex.
  /// </summary>
  public static int ResolveTrailTargetIndex(
    TradePlan plan,
    int nextTargetIndex,
    int highestBookedTargetIndex
  )
  {
    if (
      plan.Management.TrailAfterTargetId is string trailAfterId
      && plan.Management.TrailToTargetId is string trailToId
    )
    {
      var trailAfterIndex = TargetIndex(plan.Targets, trailAfterId);
      var trailToIndex = TargetIndex(plan.Targets, trailToId);
      return trailAfterIndex >= 0
        && trailToIndex >= 0
        && highestBookedTargetIndex >= trailAfterIndex
          ? trailToIndex
          : -1;
    }

    // No explicit trail IDs: fixed_rr 1R/2R (and 1R fallback) stay at BE /
    // structural stop. Legacy next-3 trail is for longer scalp ladders only.
    if (plan.Targets.Count <= 2)
    {
      return -1;
    }

    var legacyTrailToIndex = nextTargetIndex - 3;
    return legacyTrailToIndex >= 0 && legacyTrailToIndex < plan.Targets.Count
      ? legacyTrailToIndex
      : -1;
  }

  private static int TargetIndex(
    IReadOnlyList<TradePlanTarget> targets,
    string targetId
  )
  {
    for (var index = 0; index < targets.Count; index++)
    {
      if (targets[index].TargetId == targetId)
      {
        return index;
      }
    }
    return -1;
  }
}
