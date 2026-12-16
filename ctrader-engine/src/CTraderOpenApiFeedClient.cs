using System.Reactive.Linq;
using System.Threading.Channels;
using Google.Protobuf;
using OpenAPI.Net;

namespace ApexVoid.CTraderFeed;

public sealed partial class CTraderOpenApiFeedClient : ICTraderFeedClient, ICTraderTradeClient
{
  private readonly FeedOptions options;
  private readonly Channel<IMessage> _responses = Channel.CreateUnbounded<IMessage>();
  private readonly Channel<RawTrendbar> _liveTrendbars = Channel.CreateUnbounded<RawTrendbar>();
  private readonly Channel<SpotPrice> _liveSpots = Channel.CreateUnbounded<SpotPrice>();
  private readonly SemaphoreSlim _requestLock = new(1, 1);
  private readonly SingleFlightOperation _refreshSingleFlight = new();
  private readonly List<IDisposable> _subscriptions = [];
  private readonly RefreshTokenState _tokens;
  private readonly AccessTokenRequestGate _authenticatedRequests;
  private readonly TokenEventNotifier _tokenEvents;
  private readonly Func<DateTimeOffset> _clock;
  private readonly object _spotSubscriptionLock = new();
  private int _refreshFailureCount;
  private OpenClient? _client;
  private TaskCompletionSource<bool>? _spotSubscriptionReady;
  private long _spotSubscriptionAccountId;
  private long _spotSubscriptionSymbolId;
  private readonly Dictionary<long, SymbolInfo> _spotSymbols = new();
  private IReadOnlyList<TradingAccountGrant> _accountGrants = [];

  public event Action? Heartbeat;
  public TokenLifecycleStatus TokenStatus => _tokens.Status;

  public CTraderOpenApiFeedClient(
    FeedOptions options,
    IRefreshTokenStore refreshTokenStore,
    Func<string, string, CancellationToken, Task>? notify = null,
    Func<DateTimeOffset>? clock = null,
    TokenEventNotifier? tokenEvents = null
  )
  {
    this.options = options;
    _clock = clock ?? (() => DateTimeOffset.UtcNow);
    _tokenEvents = tokenEvents ?? new TokenEventNotifier(notify, _clock);
    _tokens = new RefreshTokenState(
      options,
      refreshTokenStore,
      notify: notify,
      notifications: _tokenEvents
    );
    _authenticatedRequests = new AccessTokenRequestGate(
      _requestLock,
      () => _tokens.AccessToken
    );
  }

  public async Task ConnectAndAuthorizeAsync(CancellationToken cancellationToken)
  {
    await _tokens.SeedAsync(cancellationToken);
    _client = new OpenClient(
      options.Host,
      options.Port,
      TimeSpan.FromSeconds(10),
      useWebSocket: false
    );
    _subscriptions.Add(_client.Subscribe(OnMessage, OnError));

    await _client.Connect();
    await SendAndWaitAsync<ProtoOAApplicationAuthRes>(
      new ProtoOAApplicationAuthReq
      {
        ClientId = options.ClientId,
        ClientSecret = options.ClientSecret,
      },
      _ => true,
      cancellationToken
    );
    await AccountAuthorizationFlow.RunAsync(
      GetGrantedAccountsAsync,
      accounts =>
      {
        _accountGrants = ToAccountGrants(accounts);
        RequireConfiguredAccount(accounts);
      },
      RefreshTokenAsync,
      AuthorizeAccountAsync,
      Log,
      cancellationToken
    );
  }

  /// <summary>Set by a one-off tool that shares the live token: a rejected token fails instead of rotating it.</summary>
  internal bool TokenRefreshDisabled { get; init; }

  public Task RefreshTokenAsync(CancellationToken cancellationToken) =>
    TokenRefreshDisabled
      ? throw new InvalidOperationException("token refresh is disabled for this client")
      : _refreshSingleFlight.RunAsync(RefreshTokenCoreAsync, cancellationToken);

  public Task<TradingAccountSnapshot> GetFeedAccountAsync(
    CancellationToken cancellationToken
  ) => GetTradingAccountAsync(cancellationToken);

  private async Task RefreshTokenCoreAsync(CancellationToken cancellationToken)
  {
    if (string.IsNullOrWhiteSpace(_tokens.RefreshToken))
    {
      return;
    }

    await _requestLock.WaitAsync(cancellationToken);
    try
    {
      try
      {
        var response = await SendAndWaitLockedAsync<ProtoOARefreshTokenRes>(
          new ProtoOARefreshTokenReq { RefreshToken = _tokens.RefreshToken },
          _ => true,
          cancellationToken
        );
        var now = _clock();
        var expiry = TokenExpiry.ResolveExpiry(response.ExpiresIn, now);
        var days = (expiry.ExpiresAt - now).TotalDays;
        Log(
          $"token refreshed: rawExpiresIn={response.ExpiresIn} "
          + $"-> interpreted={expiry.Interpretation} "
          + $"expiresAt={expiry.ExpiresAt:O} ({days:F1} days)"
        );
        if (expiry.Warning)
        {
          Warn(
            $"token expiry rawExpiresIn={response.ExpiresIn}: {expiry.WarningMessage}"
          );
        }
        await _tokens.ApplyAsync(response, expiry, cancellationToken);
        var accounts = await SendAndWaitLockedAsync<
          ProtoOAGetAccountListByAccessTokenRes
        >(
          new ProtoOAGetAccountListByAccessTokenReq
          {
            AccessToken = _tokens.AccessToken,
          },
          _ => true,
          cancellationToken
        );
        _accountGrants = ToAccountGrants(accounts);
        RequireConfiguredAccount(accounts);
        await SendAndWaitLockedAsync<ProtoOAAccountAuthRes>(
          new ProtoOAAccountAuthReq
          {
            CtidTraderAccountId = options.AccountId,
            AccessToken = _tokens.AccessToken,
          },
          item => item.CtidTraderAccountId == options.AccountId,
          cancellationToken
        );
        Interlocked.Exchange(ref _refreshFailureCount, 0);
        Log($"refreshed token and re-authorized account {options.AccountId}");
        await _tokenEvents.NotifyAsync(
          "refresh-succeeded",
          "cTrader token refresh succeeded: "
          + $"expiresAt={expiry.ExpiresAt:O} rawExpiresIn={response.ExpiresIn} "
          + $"interpretation={expiry.Interpretation}",
          cancellationToken
        );
      }
      catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
      {
        throw;
      }
      catch (Exception exception)
      {
        var attempt = Interlocked.Increment(ref _refreshFailureCount);
        var now = _clock();
        var expiresAt = _tokens.ExpiresAt;
        var expiryText = expiresAt is null ? "unknown" : $"{expiresAt:O}";
        var days = expiresAt is null
          ? "unknown"
          : $"{(expiresAt.Value - now).TotalDays:F1}";
        var safeError = TokenRedaction.Redact(
          exception.Message,
          _tokens.AccessToken,
          _tokens.RefreshToken
        );
        await _tokenEvents.NotifyAsync(
          "refresh-failed",
          "cTrader token refresh failed: "
          + $"attempt={attempt} error={safeError} expiresAt={expiryText} "
          + $"daysRemaining={days}",
          cancellationToken
        );
        throw;
      }
    }
    finally
    {
      _requestLock.Release();
    }
  }

  public async Task<SymbolInfo> ResolveSymbolAsync(CancellationToken cancellationToken) =>
    await ResolveSymbolAsync(options.CTraderSymbol, options.RedisSymbol, cancellationToken);

  public async Task<SymbolInfo> ResolveSymbolAsync(
    string cTraderSymbol,
    string redisSymbol,
    CancellationToken cancellationToken
  )
  {
    var symbolList = await SendAndWaitAsync<ProtoOASymbolsListRes>(
      new ProtoOASymbolsListReq { CtidTraderAccountId = options.AccountId },
      response => response.CtidTraderAccountId == options.AccountId,
      cancellationToken
    );
    var expected = NormalizeSymbol(cTraderSymbol);
    var light = symbolList.Symbol.FirstOrDefault(
      symbol => NormalizeSymbol(symbol.SymbolName) == expected
    ) ?? throw new InvalidOperationException(
      $"Symbol {cTraderSymbol} was not found on account {options.AccountId}"
    );

    var byIdReq = new ProtoOASymbolByIdReq
    {
      CtidTraderAccountId = options.AccountId,
    };
    byIdReq.SymbolId.Add(light.SymbolId);
    var full = await SendAndWaitAsync<ProtoOASymbolByIdRes>(
      byIdReq,
      response => response.CtidTraderAccountId == options.AccountId,
      cancellationToken
    );
    var fullSymbol = full.Symbol.FirstOrDefault(symbol => symbol.SymbolId == light.SymbolId)
      ?? throw new InvalidOperationException($"Symbol {light.SymbolId} details missing");

    return new SymbolInfo(
      redisSymbol,
      cTraderSymbol,
      light.SymbolId,
      fullSymbol.Digits,
      fullSymbol.PipPosition,
      fullSymbol.MinVolume,
      fullSymbol.StepVolume,
      fullSymbol.MaxVolume,
      fullSymbol.LotSize
    );
  }

  public async Task<TradingAccountSnapshot> GetTradingAccountAsync(
    CancellationToken cancellationToken
  )
  {
    var accounts = await GetGrantedAccountsAsync(cancellationToken);
    _accountGrants = ToAccountGrants(accounts);
    var account = RequireConfiguredAccount(accounts);
    var response = await SendAndWaitAsync<ProtoOATraderRes>(
      new ProtoOATraderReq { CtidTraderAccountId = options.AccountId },
      item => item.CtidTraderAccountId == options.AccountId,
      cancellationToken
    );
    var trader = response.Trader
      ?? throw new InvalidOperationException("cTrader account profile is missing");
    return ToAccountSnapshot(account, accounts.PermissionScope, trader);
  }

  public async Task<IReadOnlyList<TradingAccountGrant>> GetAccountGrantsAsync(
    CancellationToken cancellationToken
  )
  {
    if (_accountGrants.Count > 0)
    {
      return _accountGrants;
    }
    var accounts = await GetGrantedAccountsAsync(cancellationToken);
    _accountGrants = ToAccountGrants(accounts);
    return _accountGrants;
  }

  public async Task<IReadOnlyList<TradingAccountSnapshot>> GetGrantedDemoAccountsAsync(
    CancellationToken cancellationToken
  )
  {
    var accounts = await GetGrantedAccountsAsync(cancellationToken);
    var snapshots = new List<TradingAccountSnapshot>();
    foreach (var account in accounts.CtidTraderAccount.Where(item => !item.IsLive))
    {
      var accountId = checked((long)account.CtidTraderAccountId);
      if (accountId != options.AccountId)
      {
        await AuthorizeAccountAsync(accountId, cancellationToken);
      }
      var response = await SendAndWaitAsync<ProtoOATraderRes>(
        new ProtoOATraderReq { CtidTraderAccountId = accountId },
        item => item.CtidTraderAccountId == accountId,
        cancellationToken
      );
      var trader = response.Trader
        ?? throw new InvalidOperationException(
          $"cTrader account profile is missing for {accountId}"
        );
      snapshots.Add(ToAccountSnapshot(account, accounts.PermissionScope, trader));
    }
    return snapshots;
  }

  private static TradingAccountSnapshot ToAccountSnapshot(
    ProtoOACtidTraderAccount account,
    ProtoOAClientPermissionScope permissionScope,
    ProtoOATrader trader
  )
  {
    var divisor = 1m;
    for (var index = 0; index < trader.MoneyDigits; index++)
    {
      divisor *= 10m;
    }
    var balance = trader.Balance / divisor;
    // OpenAPI.Net 1.4.4's ProtoOATrader has no Equity / UnrealizedNetProfit
    // field (Equity exists only on ProtoOADepositWithdraw history rows).
    // Temporary fallback: Equity = Balance marked as balance_proxy so
    // EquityResolver refuses to size against Balance while exposure exists.
    // Fake/test clients must set Equity independently (non-proxy source).
    // ProtoOAPosition also has no NetProfit; TradingPosition.NetProfit stays
    // null on the live path until a broker equity/PnL source is wired.
    var equity = balance;
    return new TradingAccountSnapshot(
      checked((long)account.CtidTraderAccountId),
      account.IsLive,
      permissionScope.ToString(),
      trader.AccessRights.ToString(),
      trader.AccountType.ToString(),
      trader.BrokerName,
      balance,
      equity,
      DateTimeOffset.UtcNow.ToUnixTimeSeconds(),
      EquitySource: EquityResolver.SourceBalanceProxy
    );
  }

  private static IReadOnlyList<TradingAccountGrant> ToAccountGrants(
    ProtoOAGetAccountListByAccessTokenRes accounts
  ) => accounts.CtidTraderAccount
    .Select(item => new TradingAccountGrant(
      checked((long)item.CtidTraderAccountId),
      item.IsLive
    ))
    .ToArray();

  public async Task<IReadOnlyList<TradingPosition>> ReconcilePositionsAsync(
    CancellationToken cancellationToken
  ) => (await ReconcileAccountAsync(cancellationToken)).Positions;

  public async Task<IReadOnlyList<TradingPendingOrder>> ReconcilePendingOrdersAsync(
    CancellationToken cancellationToken
  ) => (await ReconcileAccountAsync(cancellationToken)).PendingOrders;

  public Task<TradingReconcileSnapshot> ReconcileAccountAsync(
    CancellationToken cancellationToken
  ) => WithAccountAuthorizationRetryAsync(
    async () =>
    {
      var response = await SendAndWaitAsync<ProtoOAReconcileRes>(
        new ProtoOAReconcileReq { CtidTraderAccountId = options.AccountId },
        item => item.CtidTraderAccountId == options.AccountId,
        cancellationToken
      );
      var positions = response.Position
        .Where(position => position.TradeData is not null)
        .Select(ToTradingPosition)
        .ToArray();
      var pendingOrders = response.Order
      .Where(order => (
        order.TradeData is not null
        && order.OrderType == ProtoOAOrderType.Limit
        && order.HasLimitPrice
      ))
      .Select(ToTradingPendingOrder)
      .ToArray();
      return new TradingReconcileSnapshot(positions, pendingOrders);
    },
    cancellationToken
  );

  public async Task<TradeExecution> PlaceMarketOrderAsync(
    MarketOrderRequest order,
    CancellationToken cancellationToken
  )
  {
    var request = new ProtoOANewOrderReq
    {
      CtidTraderAccountId = options.AccountId,
      SymbolId = order.SymbolId,
      OrderType = ProtoOAOrderType.Market,
      TradeSide = order.Direction == TradeDirection.Buy
        ? ProtoOATradeSide.Buy
        : ProtoOATradeSide.Sell,
      Volume = order.Volume,
      RelativeStopLoss = order.RelativeStopLoss,
      Label = order.Label,
      Comment = order.Comment,
      ClientOrderId = order.ClientOrderId,
    };
    var response = await SendAndWaitAsync<ProtoOAExecutionEvent>(
      request,
      item => (
        MarketOrderMatches(item, order)
        && IsTerminalExecution(item.ExecutionType)
      ),
      cancellationToken
    );
    return ToTradeExecution(response);
  }

  public async Task<long> PlaceLimitOrderAsync(
    LimitOrderRequest order,
    CancellationToken cancellationToken
  )
  {
    var request = new ProtoOANewOrderReq
    {
      CtidTraderAccountId = options.AccountId,
      SymbolId = order.SymbolId,
      OrderType = ProtoOAOrderType.Limit,
      TradeSide = order.Direction == TradeDirection.Buy
        ? ProtoOATradeSide.Buy
        : ProtoOATradeSide.Sell,
      Volume = order.Volume,
      LimitPrice = decimal.ToDouble(order.LimitPrice),
      RelativeStopLoss = order.RelativeStopLoss,
      Label = order.Label,
      Comment = order.Comment,
      ClientOrderId = order.ClientOrderId,
    };
    var response = await SendAndWaitAsync<ProtoOAExecutionEvent>(
      request,
      item => (
        LimitOrderMatches(item, order)
        && item.ExecutionType is ProtoOAExecutionType.OrderAccepted
          or ProtoOAExecutionType.OrderFilled
          or ProtoOAExecutionType.OrderRejected
      ),
      cancellationToken
    );
    ThrowIfRejected(response);
    var orderId = response.Order?.OrderId ?? response.Deal?.OrderId ?? 0;
    if (orderId <= 0)
    {
      throw new InvalidOperationException(
        "cTrader limit-order response did not return an order ID"
      );
    }
    return orderId;
  }

  public async Task CancelPendingOrderAsync(
    long orderId,
    CancellationToken cancellationToken
  )
  {
    var response = await SendAndWaitAsync<ProtoOAExecutionEvent>(
      new ProtoOACancelOrderReq
      {
        CtidTraderAccountId = options.AccountId,
        OrderId = orderId,
      },
      item => (
        item.Order?.OrderId == orderId
        && item.ExecutionType is ProtoOAExecutionType.OrderCancelled
          or ProtoOAExecutionType.OrderRejected
      ),
      cancellationToken
    );
    ThrowIfRejected(response);
  }

  public async Task AmendPositionStopLossAsync(
    long positionId,
    decimal stopLoss,
    CancellationToken cancellationToken
  )
  {
    var response = await SendAndWaitAsync<ProtoOAExecutionEvent>(
      new ProtoOAAmendPositionSLTPReq
      {
        CtidTraderAccountId = options.AccountId,
        PositionId = positionId,
        StopLoss = decimal.ToDouble(stopLoss),
      },
      item => (
        ExecutionPositionId(item) == positionId
        && item.ExecutionType is ProtoOAExecutionType.OrderReplaced
          or ProtoOAExecutionType.OrderRejected
      ),
      cancellationToken
    );
    ThrowIfRejected(response);
  }

  public async Task<TradeExecution> ClosePositionAsync(
    long positionId,
    long volume,
    CancellationToken cancellationToken
  )
  {
    var response = await SendAndWaitAsync<ProtoOAExecutionEvent>(
      new ProtoOAClosePositionReq
      {
        CtidTraderAccountId = options.AccountId,
        PositionId = positionId,
        Volume = volume,
      },
      item => (
        ExecutionPositionId(item) == positionId
        && IsTerminalExecution(item.ExecutionType)
      ),
      cancellationToken
    );
    return ToTradeExecution(response);
  }

  // Looks up the deal that closed positionId, then the order behind that
  // deal, to classify whether a broker-attached SL/TP order triggered the
  // close or a plain market/limit/stop order did (almost certainly the
  // owner closing manually on the platform, since this executor's own
  // ClosePositionAsync never reaches this fallback classification path -
  // see AutoTradeEngine.ReconcileAsync). Also returns the closing deal's real
  // ExecutionPrice when found, so the caller can report the true fill
  // instead of the last-known-stop fallback estimate. Best-effort: any
  // lookup failure (no deals found, order not found in the bracket window,
  // request timeout) returns Unknown/no-price rather than throwing, matching
  // this whole reconcile path's existing "we cannot always tell" philosophy.
  public async Task<PositionCloseLookup> DeterminePositionCloseReasonAsync(
    long positionId,
    long openedAtTimestamp,
    long approximateCloseTimestamp,
    CancellationToken cancellationToken
  )
  {
    try
    {
      var dealsResponse = await FetchDealsByPositionIdAsync(
        positionId,
        openedAtTimestamp,
        approximateCloseTimestamp,
        cancellationToken
      );
      var closingDeal = dealsResponse.Deal
        .Where(deal => deal.PositionId == positionId && deal.ClosePositionDetail is not null)
        .OrderByDescending(deal => deal.ExecutionTimestamp)
        .FirstOrDefault();
      if (closingDeal is null)
      {
        Log(
          $"position_close_reason_unknown position_id={positionId} "
            + "reason=no_closing_deal_found"
        );
        return new PositionCloseLookup(PositionCloseReason.Unknown);
      }
      var executionPrice = Convert.ToDecimal(closingDeal.ExecutionPrice);
      var bracketStart = Math.Max(0L, closingDeal.ExecutionTimestamp - 5_000);
      var bracketEnd = Math.Min(
        MaxUnixMs,
        closingDeal.ExecutionTimestamp + 5_000
      );
      if (bracketEnd <= bracketStart)
      {
        bracketEnd = Math.Min(MaxUnixMs, bracketStart + 10_000);
      }
      // Never ask OrderList for a future ToTimestamp — same INCORRECT_BOUNDARIES
      // trap as DealList when reconcile runs immediately after a BE/SL fill.
      var nowMs = _clock().ToUnixTimeMilliseconds();
      bracketEnd = Math.Min(bracketEnd, Math.Max(bracketStart + 1_000L, nowMs));
      if (bracketEnd <= bracketStart)
      {
        bracketStart = Math.Max(0L, bracketEnd - 10_000L);
      }
      var ordersResponse = await SendAndWaitAsync<ProtoOAOrderListRes>(
        new ProtoOAOrderListReq
        {
          CtidTraderAccountId = options.AccountId,
          FromTimestamp = bracketStart,
          ToTimestamp = bracketEnd,
        },
        res => res.CtidTraderAccountId == options.AccountId,
        cancellationToken
      );
      // Prefer an exact OrderId match (the deal's own backing order); if the
      // historical order list doesn't surface that exact id (broker OMS
      // quirks around auto-generated SL/TP execution orders), fall back to
      // the most recent order in the bracket window still tagged with this
      // position - PositionId/OrderType survive even when OrderId doesn't
      // line up, and are the next-strongest correlation available.
      var closingOrder = ordersResponse.Order
        .FirstOrDefault(order => order.OrderId == closingDeal.OrderId)
        ?? ordersResponse.Order
          .Where(order => order.HasPositionId && order.PositionId == positionId)
          .OrderByDescending(order => order.UtcLastUpdateTimestamp)
          .FirstOrDefault();
      if (closingOrder is null)
      {
        Log(
          $"position_close_reason_unknown position_id={positionId} "
            + $"reason=closing_order_not_found order_id={closingDeal.OrderId} "
            + $"bracket={bracketStart}-{bracketEnd}"
        );
        return new PositionCloseLookup(PositionCloseReason.Unknown, executionPrice);
      }
      // Broker-attached SL/TP orders use StopLossTakeProfit. Margin/equity
      // stop-outs often arrive as Market orders with IsStopOut=true — treat
      // both as protective closes so TradePlan group tracking does not stall in
      // recovery_required for ordinary stop hits.
      var isProtective =
        closingOrder.OrderType == ProtoOAOrderType.StopLossTakeProfit
        || (closingOrder.HasIsStopOut && closingOrder.IsStopOut);
      var reason = isProtective
        ? PositionCloseReason.StopLossOrTakeProfit
        : PositionCloseReason.ManualOrExternalOrder;
      return new PositionCloseLookup(reason, executionPrice);
    }
    catch (Exception exception) when (exception is not OperationCanceledException)
    {
      Log(
        $"position_close_reason_lookup_failed position_id={positionId}: "
          + exception.Message
      );
      return new PositionCloseLookup(PositionCloseReason.Unknown);
    }
  }

  async Task<ProtoOADealListByPositionIdRes> FetchDealsByPositionIdAsync(
    long positionId,
    long openedAtTimestamp,
    long approximateCloseTimestamp,
    CancellationToken cancellationToken
  )
  {
    // Prefer a clamped From/To window. Unbounded ProtoOADealListByPositionIdReq
    // (no timestamps) hangs until RequestTimeout on some brokers — BE/SL
    // reconcile then spends 30s and never classifies the protective close.
    // Windowed queries must keep ToTimestamp <= now (see BuildDealListWindow)
    // to avoid INCORRECT_BOUNDARIES when approximateClose≈now.
    //
    // This lookup is purely diagnostic (best-effort close reason + exit
    // price for a position the broker has already closed) and every request
    // shares one global in-flight slot with live order management
    // (SendAndWaitAsync's _requestLock). At the full RequestTimeout (30s),
    // a genuine broker stall on the windowed attempt followed by the same
    // stall on the unbounded fallback held that lock — and therefore
    // blocked stop-loss trailing / order submission for every other open
    // position — for a full 60s after every SL/BE close (seen live:
    // position_close_deal_list_windowed_failed immediately followed by
    // position_close_reason_lookup_failed, both after 30s). Use a much
    // shorter timeout here so a slow/unresponsive broker fails this
    // best-effort lookup fast instead of stalling the whole client.
    var (fromTimestamp, toTimestamp) = BuildDealListWindow(
      openedAtTimestamp,
      approximateCloseTimestamp,
      _clock().ToUnixTimeMilliseconds()
    );
    try
    {
      return await SendAndWaitAsync<ProtoOADealListByPositionIdRes>(
        new ProtoOADealListByPositionIdReq
        {
          CtidTraderAccountId = options.AccountId,
          PositionId = positionId,
          FromTimestamp = fromTimestamp,
          ToTimestamp = toTimestamp,
        },
        res => res.CtidTraderAccountId == options.AccountId,
        cancellationToken,
        DealListLookupTimeout
      );
    }
    catch (Exception exception) when (
      exception is not OperationCanceledException
      && IsIncorrectBoundaries(exception)
    )
    {
      Log(
        $"position_close_deal_list_windowed_failed position_id={positionId} "
          + $"window={fromTimestamp}-{toTimestamp}: {exception.Message}"
      );
      // Only a rejected time window needs the unbounded fallback. Retrying a
      // timeout with another request would monopolize the single broker
      // request channel and make live quotes stale; AutoTradeEngine schedules
      // the next best-effort lookup separately.
    }

    // Last resort: position-scoped query without a time window. Some brokers
    // accept this even when a window is rejected; others time out — keep it
    // behind the windowed attempt so BE classification is not delayed.
    return await SendAndWaitAsync<ProtoOADealListByPositionIdRes>(
      new ProtoOADealListByPositionIdReq
      {
        CtidTraderAccountId = options.AccountId,
        PositionId = positionId,
      },
      res => res.CtidTraderAccountId == options.AccountId,
      cancellationToken,
      DealListLookupTimeout
    );
  }

  // Every historical order in the window, for AutoTradeEngine to correlate
  // against its own ClientOrderIds convention - see
  // AutoTradeEngine.ReconcileOrphanedGroupPlansAsync. One unbounded scan
  // (not per-leg) since the caller already knows every ClientOrderId it is
  // looking for and can match them all against a single response.
  public async Task<IReadOnlyList<HistoricalOrderMatch>> FindHistoricalOrdersAsync(
    long fromTimestampMs,
    long toTimestampMs,
    CancellationToken cancellationToken
  )
  {
    var (fromTimestamp, toTimestamp) = BuildDealListWindow(
      fromTimestampMs, toTimestampMs, _clock().ToUnixTimeMilliseconds()
    );
    try
    {
      var response = await SendAndWaitAsync<ProtoOAOrderListRes>(
        new ProtoOAOrderListReq
        {
          CtidTraderAccountId = options.AccountId,
          FromTimestamp = fromTimestamp,
          ToTimestamp = toTimestamp,
        },
        res => res.CtidTraderAccountId == options.AccountId,
        cancellationToken,
        DealListLookupTimeout
      );
      return response.Order
        .Where(order => order.HasClientOrderId && !string.IsNullOrEmpty(order.ClientOrderId))
        .Select(order => new HistoricalOrderMatch(
          order.ClientOrderId,
          order.HasOrderStatus && order.OrderStatus == ProtoOAOrderStatus.OrderStatusFilled,
          order.HasPositionId ? order.PositionId : null,
          order.TradeData.SymbolId,
          order.HasExecutedVolume ? order.ExecutedVolume : 0
        ))
        .ToArray();
    }
    catch (Exception exception) when (exception is not OperationCanceledException)
    {
      Log(
        $"historical_orders_lookup_failed window={fromTimestamp}-{toTimestamp}: "
          + exception.Message
      );
      return [];
    }
  }

  // Thin projection over the same windowed+fallback deal fetch
  // DeterminePositionCloseReasonAsync already uses, keeping every closing
  // deal's own entry/exit price instead of collapsing to one reason+price.
  public async Task<IReadOnlyList<ClosingDeal>> GetClosingDealsAsync(
    long positionId,
    long fromTimestampMs,
    long toTimestampMs,
    CancellationToken cancellationToken
  )
  {
    try
    {
      var dealsResponse = await FetchDealsByPositionIdAsync(
        positionId, fromTimestampMs, toTimestampMs, cancellationToken
      );
      return ToClosingDeals(dealsResponse.Deal.Where(deal => deal.PositionId == positionId).ToArray());
    }
    catch (Exception exception) when (exception is not OperationCanceledException)
    {
      Log($"closing_deals_lookup_failed position_id={positionId}: {exception.Message}");
      return [];
    }
  }

  // Every closing deal of one position's deal list, with the broker's money. cTrader charges commission on both sides, so the opening deals' commission is
  // apportioned to each close by the share of the volume it closed. Money is in account currency: the integer fields are scaled by moneyDigits.
  internal static IReadOnlyList<ClosingDeal> ToClosingDeals(IReadOnlyList<ProtoOADeal> deals)
  {
    var openings = deals.Where(deal => deal.ClosePositionDetail is null).ToArray();
    var openedVolume = openings.Sum(deal => deal.HasFilledVolume ? deal.FilledVolume : 0);
    var openingCost = openings.Sum(deal => Math.Abs(Money(deal.Commission, deal.HasMoneyDigits ? deal.MoneyDigits : 2)));
    var result = new List<ClosingDeal>();
    foreach (var deal in deals.Where(item => item.ClosePositionDetail is not null).OrderBy(item => item.ExecutionTimestamp))
    {
      var detail = deal.ClosePositionDetail;
      var digits = detail.HasMoneyDigits ? detail.MoneyDigits : deal.HasMoneyDigits ? deal.MoneyDigits : 2;
      var closed = detail.HasClosedVolume ? detail.ClosedVolume : deal.HasFilledVolume ? deal.FilledVolume : 0;
      var openShare = openedVolume > 0 ? openingCost * Math.Min(1m, (decimal)closed / openedVolume) : 0m;
      result.Add(new ClosingDeal(
        Convert.ToDecimal(detail.EntryPrice),
        Convert.ToDecimal(deal.ExecutionPrice),
        closed,
        deal.ExecutionTimestamp,
        DealId: deal.DealId,
        GrossProfit: Money(detail.GrossProfit, digits),
        // A cost, always negative, whatever sign the broker reports: close side plus this close's share of the open side.
        Commission: -(Math.Abs(Money(deal.Commission, deal.HasMoneyDigits ? deal.MoneyDigits : digits)) + decimal.Round(openShare, 4)),
        Swap: Money(detail.Swap, digits),
        BalanceAfter: detail.HasBalance ? Money(detail.Balance, digits) : null
      ));
    }
    return result;
  }

  private static decimal Money(long value, uint moneyDigits)
  {
    var scale = 1m;
    for (var i = 0; i < Math.Min(moneyDigits, 12u); i++)
    {
      scale *= 10m;
    }
    return value / scale;
  }

  // True while some request holds (or is queued on) the single in-flight broker slot: a settlement lookup then waits for its next turn.
  public bool HasQueuedRequests => _requestLock.CurrentCount == 0;

  public async Task<IReadOnlyList<PositionDealHistory>> GetDealHistoryAsync(long fromTimestampMs, long toTimestampMs, CancellationToken cancellationToken)
  {
    var deals = new List<ProtoOADeal>();
    // One day per request keeps each answer small enough for the 2 s lookup timeout: the shared request slot is never held longer.
    var day = (long)TimeSpan.FromDays(1).TotalMilliseconds;
    var now = _clock().ToUnixTimeMilliseconds();
    var end = Math.Min(toTimestampMs, now);
    for (var from = fromTimestampMs; from < end; from += day)
    {
      var to = Math.Min(from + day, end);
      var response = await SendAndWaitAsync<ProtoOADealListRes>(
        new ProtoOADealListReq { CtidTraderAccountId = options.AccountId, FromTimestamp = from, ToTimestamp = to, MaxRows = 5000 },
        res => res.CtidTraderAccountId == options.AccountId,
        cancellationToken,
        DealListLookupTimeout
      );
      if (response.HasMore)
      {
        Log($"deal_history_truncated window={from}-{to} rows={response.Deal.Count}");
      }
      deals.AddRange(response.Deal);
    }
    return deals
      .GroupBy(deal => deal.PositionId)
      .Select(group =>
      {
        var ordered = group.OrderBy(deal => deal.ExecutionTimestamp).ToArray();
        var opening = ordered.FirstOrDefault(deal => deal.ClosePositionDetail is null);
        var closing = ToClosingDeals(ordered);
        // A position opened before the window has no opening deal in it: its side is the opposite of the closing deal's.
        var side = (opening ?? ordered[0]).TradeSide == ProtoOATradeSide.Buy ? TradeDirection.Buy : TradeDirection.Sell;
        if (opening is null)
        {
          side = side == TradeDirection.Buy ? TradeDirection.Sell : TradeDirection.Buy;
        }
        return new PositionDealHistory(
          group.Key,
          ordered[0].SymbolId,
          side,
          opening?.OrderId ?? 0,
          opening?.ExecutionTimestamp ?? ordered[0].ExecutionTimestamp,
          ordered.Where(deal => deal.ClosePositionDetail is null).Sum(deal => deal.HasFilledVolume ? deal.FilledVolume : 0),
          closing
        );
      })
      .Where(item => item.Closing.Count > 0)
      .ToArray();
  }

  // Kept well under options.RequestTimeout (default 30s) — see the
  // FetchDealsByPositionIdAsync comment above for why this specific lookup
  // must not hold the shared request lock as long as a live order call.
  // Live 2026-09-14: at 500ms this lookup was timing out 100% of the time
  // in production (every manual/algo close logged "Timed out after 0s" -
  // that's 500ms rounding down in the N0 log format), forcing every close
  // through the full CloseHistoryRetrySeconds/CloseHistoryMaxWaitSeconds
  // fallback wait (~60-70s) before Telegram ever got notified. 2s gives the
  // broker's real round-trip time a fair chance while staying an order of
  // magnitude under the 30s that caused the original blocking incident.
  internal static readonly TimeSpan DealListLookupTimeout = TimeSpan.FromMilliseconds(2000);

  internal static bool IsIncorrectBoundaries(Exception exception)
  {
    var text = exception.Message ?? string.Empty;
    return text.Contains("INCORRECT_BOUNDARIES", StringComparison.OrdinalIgnoreCase)
      || text.Contains("Incorrect period boundaries", StringComparison.OrdinalIgnoreCase);
  }

  internal static bool IsRetryableDealListFailure(Exception exception) =>
    exception is TimeoutException
    || IsIncorrectBoundaries(exception);

  // cTrader rejects DealList/OrderList windows with INCORRECT_BOUNDARIES when
  // from/to are inverted, negative, past the 2038 cap, in the future, or (for
  // several list APIs) wider than one week. Keep every close-reason lookup
  // inside that box.
  internal const long MaxUnixMs = 2_147_483_646_000L;
  internal static readonly long MaxDealListWindowMs =
    (long)TimeSpan.FromDays(7).TotalMilliseconds - 60_000L;

  internal static long ToUnixMilliseconds(long timestamp)
  {
    if (timestamp <= 0)
    {
      return 0;
    }
    // Values beyond year ~2286 in seconds are almost certainly already ms.
    return timestamp > 10_000_000_000L ? timestamp : timestamp * 1000L;
  }

  internal static (long FromTimestamp, long ToTimestamp) BuildDealListWindow(
    long openedAtTimestamp,
    long approximateCloseTimestamp
  ) => BuildDealListWindow(
    openedAtTimestamp,
    approximateCloseTimestamp,
    DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()
  );

  internal static (long FromTimestamp, long ToTimestamp) BuildDealListWindow(
    long openedAtTimestamp,
    long approximateCloseTimestamp,
    long nowMs
  )
  {
    if (nowMs <= 0)
    {
      nowMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
    }
    nowMs = Math.Min(MaxUnixMs, nowMs);
    var approximateCloseMs = ToUnixMilliseconds(approximateCloseTimestamp);
    if (approximateCloseMs <= 0)
    {
      approximateCloseMs = nowMs;
    }
    // Never request a ToTimestamp in the future — reconcile after BE/SL often
    // uses approximateClose≈now, and close+pad > now is rejected by cTrader.
    var toTimestamp = Math.Min(
      nowMs,
      Math.Min(
        MaxUnixMs,
        approximateCloseMs + (long)TimeSpan.FromMinutes(1).TotalMilliseconds
      )
    );
    var openedAtMs = ToUnixMilliseconds(openedAtTimestamp);
    var defaultLookbackMs = (long)TimeSpan.FromMinutes(15).TotalMilliseconds;
    long fromTimestamp;
    if (openedAtMs > 0 && openedAtMs < toTimestamp)
    {
      // Include the open deal when it still fits inside the week cap.
      fromTimestamp = openedAtMs;
    }
    else
    {
      fromTimestamp = Math.Max(0L, toTimestamp - defaultLookbackMs);
    }
    if (toTimestamp - fromTimestamp > MaxDealListWindowMs)
    {
      fromTimestamp = Math.Max(0L, toTimestamp - MaxDealListWindowMs);
    }
    if (fromTimestamp >= toTimestamp)
    {
      fromTimestamp = Math.Max(0L, toTimestamp - defaultLookbackMs);
    }
    if (fromTimestamp >= toTimestamp)
    {
      fromTimestamp = Math.Max(0L, toTimestamp - 1_000L);
    }
    return (fromTimestamp, toTimestamp);
  }

  public Task<IReadOnlyList<RawTrendbar>> GetTrendbarsAsync(
    SymbolInfo symbol,
    string timeframe,
    DateTimeOffset from,
    DateTimeOffset to,
    CancellationToken cancellationToken
  ) => GetTrendbarsAsync(symbol, timeframe, from, to, 0, cancellationToken);

  public async Task<IReadOnlyList<RawTrendbar>> GetTrendbarsAsync(
    SymbolInfo symbol,
    string timeframe,
    DateTimeOffset from,
    DateTimeOffset to,
    int count,
    CancellationToken cancellationToken
  )
  {
    var request = new ProtoOAGetTrendbarsReq
    {
      CtidTraderAccountId = options.AccountId,
      SymbolId = symbol.SymbolId,
      Period = TimeframeCodec.ToProto(timeframe),
      FromTimestamp = from.ToUnixTimeMilliseconds(),
      ToTimestamp = to.ToUnixTimeMilliseconds(),
    };
    if (count > 0)
    {
      // "Limit number of trend bars in response back from toTimestamp" (Spotware Open API messages reference).
      request.Count = (uint)count;
    }
    var response = await SendAndWaitAsync<ProtoOAGetTrendbarsRes>(
      request,
      res => res.SymbolId == symbol.SymbolId && res.Period == TimeframeCodec.ToProto(timeframe),
      cancellationToken
    );
    return response.Trendbar
      .Select(bar => ToRaw(bar, symbol.SymbolId))
      .OrderBy(bar => bar.UtcTimestampInMinutes)
      .ToArray();
  }

  public async Task SubscribeAsync(
    SymbolInfo symbol,
    IReadOnlyCollection<string> timeframes,
    CancellationToken cancellationToken
  )
  {
    var spotReady = new TaskCompletionSource<bool>(
      TaskCreationOptions.RunContinuationsAsynchronously
    );
    lock (_spotSubscriptionLock)
    {
      _spotSubscriptionReady = spotReady;
      _spotSubscriptionAccountId = options.AccountId;
      _spotSubscriptionSymbolId = symbol.SymbolId;
      _spotSymbols[symbol.SymbolId] = symbol;
    }

    var spotReq = new ProtoOASubscribeSpotsReq
    {
      CtidTraderAccountId = options.AccountId,
      SubscribeToSpotTimestamp = true,
    };
    spotReq.SymbolId.Add(symbol.SymbolId);
    try
    {
      Log($"subscribing spots {symbol.RedisSymbol} symbolId={symbol.SymbolId}");
      await SendAndWaitAsync<ProtoOASubscribeSpotsRes>(
        spotReq,
        response => response.CtidTraderAccountId == options.AccountId,
        cancellationToken
      );
      Log($"spot subscription queued {symbol.RedisSymbol}; waiting for technical spot event");
      await WaitForSpotSubscriptionAsync(spotReady.Task, cancellationToken);
      Log($"spot subscription active {symbol.RedisSymbol}");
    }
    finally
    {
      lock (_spotSubscriptionLock)
      {
        if (ReferenceEquals(_spotSubscriptionReady, spotReady))
        {
          _spotSubscriptionReady = null;
        }
      }
    }

    foreach (var timeframe in timeframes)
    {
      var period = TimeframeCodec.ToProto(timeframe);
      Log(
        $"subscribing live trendbar {symbol.RedisSymbol} {timeframe} symbolId={symbol.SymbolId} period={period}"
      );
      await SendAsync(
        new ProtoOASubscribeLiveTrendbarReq
        {
          CtidTraderAccountId = options.AccountId,
          SymbolId = symbol.SymbolId,
          Period = period,
        },
        cancellationToken
      );
      Log(
        $"live trendbar subscribe sent {symbol.RedisSymbol} {timeframe}; continuing without ack"
      );
    }
  }

  public async IAsyncEnumerable<RawTrendbar> LiveTrendbarsAsync(
    [System.Runtime.CompilerServices.EnumeratorCancellation]
    CancellationToken cancellationToken
  )
  {
    while (await _liveTrendbars.Reader.WaitToReadAsync(cancellationToken))
    {
      while (_liveTrendbars.Reader.TryRead(out var trendbar))
      {
        yield return trendbar;
      }
    }
  }

  public async IAsyncEnumerable<SpotPrice> LiveSpotsAsync(
    [System.Runtime.CompilerServices.EnumeratorCancellation]
    CancellationToken cancellationToken
  )
  {
    while (await _liveSpots.Reader.WaitToReadAsync(cancellationToken))
    {
      while (_liveSpots.Reader.TryRead(out var spot))
      {
        yield return spot;
      }
    }
  }

  public async ValueTask DisposeAsync()
  {
    foreach (var subscription in _subscriptions)
    {
      subscription.Dispose();
    }
    _subscriptions.Clear();
    if (_client is not null)
    {
      _client.Dispose();
    }
    _responses.Writer.TryComplete();
    _liveTrendbars.Writer.TryComplete();
    _liveSpots.Writer.TryComplete();
    await Task.CompletedTask;
  }

  private void OnMessage(IMessage message)
  {
    if (message is ProtoHeartbeatEvent)
    {
      Heartbeat?.Invoke();
      return;
    }
    if (message is ProtoOASpotEvent spot)
    {
      CompleteSpotSubscription(spot);
      var decoded = ToSpot(spot);
      if (decoded is not null)
      {
        _liveSpots.Writer.TryWrite(decoded);
      }
      foreach (var trendbar in spot.Trendbar)
      {
        _liveTrendbars.Writer.TryWrite(ToRaw(trendbar, spot.SymbolId));
      }
      return;
    }
    _responses.Writer.TryWrite(Translate(message));
  }

  // cTrader.OpenAPI.Net 1.4.4's MessageFactory has no case for these two response types, so the library hands the raw ProtoMessage through. Every
  // deal-by-position and order-history request therefore waited for a typed response that could never arrive and timed out, 100% of the time in
  // production (164 of 164 close lookups and 17,365 order lookups over 7-11 Dec 2026), and every exit was booked from an estimate.
  internal static IMessage Translate(IMessage message)
  {
    if (message is not ProtoMessage raw)
    {
      return message;
    }
    if (raw.PayloadType == (uint)new ProtoOADealListByPositionIdRes().PayloadType)
    {
      return ProtoOADealListByPositionIdRes.Parser.ParseFrom(raw.Payload);
    }
    if (raw.PayloadType == (uint)new ProtoOAOrderListRes().PayloadType)
    {
      return ProtoOAOrderListRes.Parser.ParseFrom(raw.Payload);
    }
    return message;
  }

  private void OnError(Exception exception)
  {
    var wrapped = new InvalidOperationException(
      $"cTrader transport error: {exception.GetType().Name}: {exception.Message}",
      exception
    );
    _responses.Writer.TryComplete(wrapped);
    _liveTrendbars.Writer.TryComplete(wrapped);
    _liveSpots.Writer.TryComplete(wrapped);
    TaskCompletionSource<bool>? spotSubscriptionReady;
    lock (_spotSubscriptionLock)
    {
      spotSubscriptionReady = _spotSubscriptionReady;
      _spotSubscriptionReady = null;
    }
    spotSubscriptionReady?.TrySetException(wrapped);
  }

  private async Task<T> SendAndWaitAsync<T>(
    IMessage request,
    Func<T, bool> predicate,
    CancellationToken cancellationToken,
    TimeSpan? timeoutOverride = null
  )
    where T : class, IMessage
  {
    await _requestLock.WaitAsync(cancellationToken);
    try
    {
      return await SendAndWaitLockedAsync(request, predicate, cancellationToken, timeoutOverride);
    }
    finally
    {
      _requestLock.Release();
    }
  }

  private async Task<T> SendAndWaitLockedAsync<T>(
    IMessage request,
    Func<T, bool> predicate,
    CancellationToken cancellationToken,
    TimeSpan? timeoutOverride = null
  )
    where T : class, IMessage
  {
    var client = _client ?? throw new InvalidOperationException("Client is not connected");
    var effectiveTimeout = timeoutOverride ?? options.RequestTimeout;
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
    timeout.CancelAfter(effectiveTimeout);

    await client.SendMessage(request);
    try
    {
      while (await _responses.Reader.WaitToReadAsync(timeout.Token))
      {
        while (_responses.Reader.TryRead(out var message))
        {
          if (message is ProtoOAErrorRes error)
          {
            throw new InvalidOperationException(
              $"cTrader Open API error while waiting for {typeof(T).Name} after {request.GetType().Name}: {FormatError(error)}"
            );
          }
          if (message is ProtoErrorRes genericError)
          {
            throw new InvalidOperationException(
              $"cTrader transport error while waiting for {typeof(T).Name} after {request.GetType().Name}: {FormatError(genericError)}"
            );
          }
          if (message is ProtoOAOrderErrorEvent orderError)
          {
            var orderErrorMessage =
              $"cTrader order error after {request.GetType().Name}: "
              + $"{orderError.ErrorCode}: {orderError.Description}";
            throw string.Equals(
              orderError.ErrorCode, "ORDER_NOT_FOUND", StringComparison.Ordinal
            )
              ? new CTraderOrderNotFoundException(orderErrorMessage)
              : new InvalidOperationException(orderErrorMessage);
          }
          if (message is T typed && predicate(typed))
          {
            return typed;
          }
        }
      }
    }
    catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
    {
      throw new TimeoutException(
        $"Timed out after {effectiveTimeout.TotalSeconds:N0}s waiting for {typeof(T).Name} after {request.GetType().Name}"
      );
    }
    throw new TimeoutException(
      $"Timed out after {effectiveTimeout.TotalSeconds:N0}s waiting for {typeof(T).Name} after {request.GetType().Name}"
    );
  }

  private async Task<T> WithAccountAuthorizationRetryAsync<T>(
    Func<Task<T>> action,
    CancellationToken cancellationToken
  )
  {
    try
    {
      return await action();
    }
    catch (InvalidOperationException exception) when (
      IsAccountNotAuthorized(exception)
    )
    {
      Log($"account {options.AccountId} lost authorization; re-authorizing once");
      await AuthorizeAccountAsync(cancellationToken);
      return await action();
    }
  }

  private static bool IsAccountNotAuthorized(InvalidOperationException exception) =>
    exception.Message.Contains(
      "Trading account is not authorized",
      StringComparison.OrdinalIgnoreCase
    );

  private Task<ProtoOAAccountAuthRes> AuthorizeAccountAsync(
    CancellationToken cancellationToken
  ) => AuthorizeAccountAsync(options.AccountId, cancellationToken);

  private Task<ProtoOAAccountAuthRes> AuthorizeAccountAsync(
    long accountId,
    CancellationToken cancellationToken
  ) => _authenticatedRequests.RunAsync(
    accessToken => SendAndWaitLockedAsync<ProtoOAAccountAuthRes>(
      new ProtoOAAccountAuthReq
      {
        CtidTraderAccountId = accountId,
        AccessToken = accessToken,
      },
      response => response.CtidTraderAccountId == accountId,
      cancellationToken
    ),
    cancellationToken
  );

  private Task<ProtoOAGetAccountListByAccessTokenRes> GetGrantedAccountsAsync(
    CancellationToken cancellationToken
  ) => _authenticatedRequests.RunAsync(
    accessToken => SendAndWaitLockedAsync<ProtoOAGetAccountListByAccessTokenRes>(
      new ProtoOAGetAccountListByAccessTokenReq
      {
        AccessToken = accessToken,
      },
      _ => true,
      cancellationToken
    ),
    cancellationToken
  );

  private ProtoOACtidTraderAccount RequireConfiguredAccount(
    ProtoOAGetAccountListByAccessTokenRes accounts
  )
  {
    var account = accounts.CtidTraderAccount.FirstOrDefault(
      item => item.CtidTraderAccountId == (ulong)options.AccountId
    );
    if (account is not null)
    {
      return account;
    }
    throw AutoTradeConfigurationException.AccountNotGranted(
      options.AccountId,
      ToAccountGrants(accounts)
    );
  }

  private async Task SendAsync(
    IMessage request,
    CancellationToken cancellationToken
  )
  {
    var client = _client ?? throw new InvalidOperationException("Client is not connected");
    cancellationToken.ThrowIfCancellationRequested();
    await client.SendMessage(request);
  }

  private static RawTrendbar ToRaw(ProtoOATrendbar bar, long symbolId = 0) =>
    new(
      TimeframeCodec.FromProto(bar.Period),
      bar.Low,
      bar.DeltaOpen,
      bar.DeltaHigh,
      bar.DeltaClose,
      bar.Volume,
      bar.UtcTimestampInMinutes,
      bar.HasDeltaClose,
      symbolId
    );

  private SpotPrice? ToSpot(ProtoOASpotEvent spot)
  {
    SymbolInfo? symbol;
    lock (_spotSubscriptionLock)
    {
      _spotSymbols.TryGetValue(spot.SymbolId, out symbol);
    }
    if (symbol is null || spot.Bid <= 0 || spot.Ask <= 0)
    {
      return null;
    }
    return new SpotPrice(
      symbol.RedisSymbol,
      OpenApiPrice.Decode(spot.Bid),
      OpenApiPrice.Decode(spot.Ask),
      spot.Timestamp > 0
        ? spot.Timestamp / 1_000
        : DateTimeOffset.UtcNow.ToUnixTimeSeconds()
    );
  }

  private static string NormalizeSymbol(string symbol) =>
    symbol.Replace("/", "", StringComparison.Ordinal).ToUpperInvariant();

  private void CompleteSpotSubscription(ProtoOASpotEvent spot)
  {
    TaskCompletionSource<bool>? ready = null;
    lock (_spotSubscriptionLock)
    {
      if (
        _spotSubscriptionReady is not null
        && spot.CtidTraderAccountId == _spotSubscriptionAccountId
        && spot.SymbolId == _spotSubscriptionSymbolId
      )
      {
        ready = _spotSubscriptionReady;
      }
    }
    ready?.TrySetResult(true);
  }

  private async Task WaitForSpotSubscriptionAsync(
    Task spotReady,
    CancellationToken cancellationToken
  )
  {
    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
    timeout.CancelAfter(options.RequestTimeout);
    try
    {
      await spotReady.WaitAsync(timeout.Token);
    }
    catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
    {
      throw new TimeoutException(
        $"Timed out after {options.RequestTimeout.TotalSeconds:N0}s waiting for technical ProtoOASpotEvent after ProtoOASubscribeSpotsReq"
      );
    }
  }

  private static string FormatError(ProtoOAErrorRes error) =>
    string.IsNullOrWhiteSpace(error.Description)
      ? error.ErrorCode
      : $"{error.ErrorCode}: {error.Description}";

  private static string FormatError(ProtoErrorRes error) =>
    string.IsNullOrWhiteSpace(error.Description)
      ? error.ErrorCode
      : $"{error.ErrorCode}: {error.Description}";

  private static TradingPosition ToTradingPosition(ProtoOAPosition position)
  {
    var data = position.TradeData;
    return new TradingPosition(
      position.PositionId,
      data.SymbolId,
      data.TradeSide == ProtoOATradeSide.Buy
        ? TradeDirection.Buy
        : TradeDirection.Sell,
      data.Volume,
      Convert.ToDecimal(position.Price),
      position.HasStopLoss ? Convert.ToDecimal(position.StopLoss) : null,
      data.Label,
      data.Comment
    );
  }

  private static TradingPendingOrder ToTradingPendingOrder(ProtoOAOrder order)
  {
    var data = order.TradeData;
    return new TradingPendingOrder(
      order.OrderId,
      data.SymbolId,
      data.TradeSide == ProtoOATradeSide.Buy
        ? TradeDirection.Buy
        : TradeDirection.Sell,
      data.Volume,
      Convert.ToDecimal(order.LimitPrice),
      data.Label,
      data.Comment,
      // The broker echoes the exact deterministic identity we submitted, so
      // recovery can match by direct client-order lookup instead of comment
      // substring scans.
      order.HasClientOrderId ? order.ClientOrderId : "",
      order.HasPositionId ? order.PositionId : null
    );
  }

  private static bool IsTerminalExecution(ProtoOAExecutionType type) =>
    type is ProtoOAExecutionType.OrderFilled
      or ProtoOAExecutionType.OrderRejected;

  private static bool MarketOrderMatches(
    ProtoOAExecutionEvent response,
    MarketOrderRequest order
  ) => response.Order?.ClientOrderId == order.ClientOrderId
    || (
      response.Position?.TradeData?.Label == order.Label
      && response.Position.TradeData.Comment == order.Comment
    );

  private static bool LimitOrderMatches(
    ProtoOAExecutionEvent response,
    LimitOrderRequest order
  ) => response.Order?.ClientOrderId == order.ClientOrderId
    || (
      response.Order?.TradeData?.Label == order.Label
      && response.Order.TradeData.Comment == order.Comment
    );

  private static long ExecutionPositionId(ProtoOAExecutionEvent response) =>
    response.Position?.PositionId
    ?? response.Deal?.PositionId
    ?? response.Order?.PositionId
    ?? 0;

  private static TradeExecution ToTradeExecution(ProtoOAExecutionEvent response)
  {
    ThrowIfRejected(response);
    var positionId = ExecutionPositionId(response);
    if (positionId <= 0)
    {
      throw new InvalidOperationException("cTrader execution did not return a position ID");
    }
    var price = response.Deal?.ExecutionPrice
      ?? response.Order?.ExecutionPrice
      ?? response.Position?.Price
      ?? 0;
    var dealVolume = response.Deal is { } deal
      ? deal.FilledVolume > 0 ? deal.FilledVolume : deal.Volume
      : 0;
    var volume = dealVolume > 0
      ? dealVolume
      : response.Order?.ExecutedVolume ?? 0;
    return new TradeExecution(
      positionId,
      response.Order?.OrderId ?? response.Deal?.OrderId ?? 0,
      Convert.ToDecimal(price),
      volume,
      response.Position?.TradeData?.Volume
    );
  }

  private static void ThrowIfRejected(ProtoOAExecutionEvent response)
  {
    if (response.ExecutionType == ProtoOAExecutionType.OrderRejected)
    {
      throw new InvalidOperationException(
        $"cTrader rejected order operation: {response.ErrorCode}"
      );
    }
  }

  private static void Log(string message) =>
    Console.Error.WriteLine($"ctrader-feed {message}");

  private static void Warn(string message) =>
    Console.Error.WriteLine($"ctrader-feed WARNING {message}");
}
