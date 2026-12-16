using System.Globalization;
using System.Text.Json;

namespace ApexVoid.CTraderFeed;

/// <summary>
/// PR-PAR1c: <c>--export-deals</c> writes the account's deals and orders over a date range to one JSON file and exits.
/// <code>
/// ctrader-feed --export-deals --from 2026-08-25 --to 2026-12-16 --out /tmp/par1/deals.json
/// </code>
/// Same read-only session as <see cref="BarExport"/>: the persisted access token is used as it is, nothing is published and only <c>--out</c> is written. No book,
/// stream or queue is touched, and no settlement is booked. Each record keeps the broker's own integers (money with its <c>moneyDigits</c>, volume in cents of a
/// unit) plus the account the response was for, so the reader can check both. The file holds account data: keep it out of the repository.
/// </summary>
internal static class DealExport
{
  public const string Flag = "--export-deals";

  /// <summary>Spacing between requests: the live executor shares the broker's rate limit.</summary>
  private static readonly TimeSpan Pace = TimeSpan.FromMilliseconds(350);

  public sealed record DealRow(long AccountId, ProtoOADeal Deal);

  public sealed record OrderRow(long AccountId, ProtoOAOrder Order);

  public static async Task<int> RunAsync(string[] args)
  {
    string Value(string name)
    {
      var index = Array.FindIndex(args, arg => string.Equals(arg, name, StringComparison.OrdinalIgnoreCase));
      return index >= 0 && index + 1 < args.Length ? args[index + 1] : throw new ArgumentException($"{Flag} requires {name}");
    }
    DateTimeOffset Instant(string value) => DateTimeOffset.Parse(
      value, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal);

    var from = Instant(Value("--from"));
    var to = Instant(Value("--to"));
    if (to > DateTimeOffset.UtcNow)
    {
      to = DateTimeOffset.UtcNow;
    }
    var path = Value("--out");
    var runtime = NativeRuntimeFactory.Load(Environment.GetEnvironmentVariable(ConfigurationV3.RootFileEnv) ?? "/config/apexvoid.yml");
    var options = runtime.Feed;
    await using var redis = await StackExchangeRedisSeriesCommands.ConnectAsync(options.RedisUrl);
    var tokens = new TieredRefreshTokenStore(
      new ReadOnlyRefreshTokenStore(new RedisRefreshTokenStore(redis, options.RefreshTokenKey)),
      new ReadOnlyRefreshTokenStore(new FileRefreshTokenStore(options.RefreshTokenFile)));
    await using var client = new CTraderOpenApiFeedClient(options, tokens) { TokenRefreshDisabled = true };
    using var timeout = new CancellationTokenSource(TimeSpan.FromMinutes(15));
    await client.ConnectAndAuthorizeAsync(timeout.Token);

    var deals = new List<DealRow>();
    var orders = new List<OrderRow>();
    var truncated = 0;
    // One day per request; a week of orders before the range too, for positions closed inside it but opened earlier.
    for (var day = from.AddDays(-7); day < to; day = day.AddDays(1))
    {
      var start = day.ToUnixTimeMilliseconds();
      var end = Math.Min(day.AddDays(1).ToUnixTimeMilliseconds(), to.ToUnixTimeMilliseconds());
      await Task.Delay(Pace, timeout.Token);
      var orderPage = await client.ListOrdersForExportAsync(start, end, timeout.Token);
      orders.AddRange(orderPage.Order.Select(order => new OrderRow(orderPage.CtidTraderAccountId, order)));
      truncated += orderPage.HasMore ? 1 : 0;
      if (day < from)
      {
        continue;
      }
      await Task.Delay(Pace, timeout.Token);
      var dealPage = await client.ListDealsForExportAsync(start, end, timeout.Token);
      deals.AddRange(dealPage.Deal.Select(deal => new DealRow(dealPage.CtidTraderAccountId, deal)));
      truncated += dealPage.HasMore ? 1 : 0;
    }

    if (truncated > 0)
    {
      Console.Error.WriteLine($"export_deals incomplete: {truncated} day windows were truncated by the broker");
      return 1;
    }
    await using (var file = File.Create(path))
    {
      Write(file, from, to, deals, orders);
    }
    Console.WriteLine($"export_deals deals={deals.Count} orders={orders.Count} wrote {path}");
    return 0;
  }

  // Field by field on purpose: the published binary is native AOT, where protobuf's reflection-based JsonFormatter cannot run.
  internal static void Write(Stream stream, DateTimeOffset from, DateTimeOffset to, IReadOnlyList<DealRow> deals, IReadOnlyList<OrderRow> orders)
  {
    using var json = new Utf8JsonWriter(stream);
    json.WriteStartObject();
    json.WriteNumber("version", 2);
    json.WriteString("from", from.ToUniversalTime().ToString("O", CultureInfo.InvariantCulture));
    json.WriteString("to", to.ToUniversalTime().ToString("O", CultureInfo.InvariantCulture));
    json.WriteStartArray("deals");
    foreach (var (account, deal) in deals)
    {
      json.WriteStartObject();
      json.WriteNumber("account_id", account);
      json.WriteNumber("deal_id", deal.DealId);
      json.WriteNumber("order_id", deal.OrderId);
      json.WriteNumber("position_id", deal.PositionId);
      json.WriteNumber("symbol_id", deal.SymbolId);
      json.WriteString("side", deal.TradeSide == ProtoOATradeSide.Buy ? "BUY" : "SELL");
      json.WriteNumber("filled_volume", deal.FilledVolume);
      json.WriteNumber("executed_ms", deal.ExecutionTimestamp);
      json.WriteNumber("price", deal.ExecutionPrice);
      json.WriteNumber("commission", deal.Commission);
      if (deal.HasMoneyDigits)
      {
        json.WriteNumber("money_digits", deal.MoneyDigits);
      }
      if (deal.ClosePositionDetail is { } close)
      {
        json.WriteStartObject("close");
        json.WriteNumber("entry_price", close.EntryPrice);
        json.WriteNumber("gross_profit", close.GrossProfit);
        json.WriteNumber("swap", close.Swap);
        json.WriteNumber("closed_volume", close.ClosedVolume);
        if (close.HasBalance)
        {
          json.WriteNumber("balance", close.Balance);
        }
        if (close.HasMoneyDigits)
        {
          json.WriteNumber("money_digits", close.MoneyDigits);
        }
        json.WriteEndObject();
      }
      json.WriteEndObject();
    }
    json.WriteEndArray();
    json.WriteStartArray("orders");
    foreach (var (account, order) in orders)
    {
      var trade = order.TradeData;
      json.WriteStartObject();
      json.WriteNumber("account_id", account);
      json.WriteNumber("order_id", order.OrderId);
      json.WriteNumber("position_id", order.PositionId);
      json.WriteNumber("symbol_id", trade.SymbolId);
      json.WriteString("side", trade.TradeSide == ProtoOATradeSide.Buy ? "BUY" : "SELL");
      json.WriteNumber("volume", trade.Volume);
      json.WriteNumber("opened_ms", trade.OpenTimestamp);
      json.WriteString("label", trade.Label);
      json.WriteString("client_order_id", order.ClientOrderId);
      json.WriteString("type", order.OrderType.ToString());
      json.WriteString("status", order.OrderStatus.ToString());
      json.WriteBoolean("closing", order.ClosingOrder);
      json.WriteNumber("executed_volume", order.ExecutedVolume);
      json.WriteNumber("updated_ms", order.UtcLastUpdateTimestamp);
      Optional(json, "execution_price", order.HasExecutionPrice, order.ExecutionPrice);
      Optional(json, "limit_price", order.HasLimitPrice, order.LimitPrice);
      Optional(json, "stop_loss", order.HasStopLoss, order.StopLoss);
      Optional(json, "take_profit", order.HasTakeProfit, order.TakeProfit);
      if (order.HasRelativeStopLoss)
      {
        json.WriteNumber("relative_stop_loss", order.RelativeStopLoss);
      }
      if (order.HasExpirationTimestamp)
      {
        json.WriteNumber("expires_ms", order.ExpirationTimestamp);
      }
      json.WriteEndObject();
    }
    json.WriteEndArray();
    json.WriteEndObject();
  }

  private static void Optional(Utf8JsonWriter json, string name, bool present, double value)
  {
    if (present)
    {
      json.WriteNumber(name, value);
    }
  }
}
