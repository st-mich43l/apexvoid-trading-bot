using System.Globalization;
using System.Text.Json;

namespace ApexVoid.CTraderFeed;

/// <summary>
/// PR-PAR1: <c>--export-bars</c> writes historical trendbars to one <c>cmd/replay -capture</c> JSON file and exits.
/// It is built to run next to the live executor, so it only reads: the persisted access token is used as it is (never
/// refreshed, never written back), no event is published, no spot or trendbar subscription is opened, and the only
/// thing written is the <c>--out</c> file.
///
/// <code>
/// ctrader-feed --export-bars --symbol XAU --series M1=2026-09-14,M5=2026-08-31,H1=2026-07-01 --to 2026-09-27 --out /tmp/par1/xau.json
/// </code>
///
/// Run it while the market is closed (a weekend): it signs a second session into the live trading account, and a fortnight of M1 is
/// several hundred requests. Every request has its own <see cref="RequestTimeout"/>; every timeframe has its own
/// <see cref="TimeframeBudget"/> (a fortnight of M1 does not fit the minutes that a few weeks of H1 do).
/// </summary>
internal static class BarExport
{
  public const string Flag = "--export-bars";

  /// <summary>Upper bound on the requests one timeframe may spend; the walk stops earlier when it reaches its start.</summary>
  private const int MaxRequestsPerTimeframe = 400;

  /// <summary>One request to the broker: a stalled one fails the export instead of eating the timeframe's budget.</summary>
  internal static readonly TimeSpan RequestTimeout = TimeSpan.FromSeconds(30);

  /// <summary>The walk of one timeframe, whatever the others took (the old single 5-minute budget was shared by all of them).</summary>
  internal static readonly TimeSpan TimeframeBudget = TimeSpan.FromMinutes(10);

  /// <summary>Connecting, authorising and resolving the symbol.</summary>
  internal static readonly TimeSpan ConnectTimeout = TimeSpan.FromMinutes(1);

  /// <summary>Runs <paramref name="call"/> under <paramref name="limit"/>, also stopping with <paramref name="outer"/>.</summary>
  internal static async Task<T> WithTimeout<T>(
    Func<CancellationToken, Task<T>> call,
    TimeSpan limit,
    CancellationToken outer
  )
  {
    using var linked = CancellationTokenSource.CreateLinkedTokenSource(outer);
    linked.CancelAfter(limit);
    return await call(linked.Token);
  }

  internal sealed record Request(
    string Symbol,
    IReadOnlyList<(string Timeframe, DateTimeOffset From)> Series,
    DateTimeOffset To,
    string Out
  );

  public static async Task<int> RunAsync(string[] args)
  {
    var request = Parse(args, DateTimeOffset.UtcNow);
    var configPath = Environment.GetEnvironmentVariable(ConfigurationV3.RootFileEnv)
      ?? "/config/apexvoid.yml";
    var runtime = NativeRuntimeFactory.Load(configPath);
    var options = runtime.Feed;
    var instrument = runtime.Instruments.Get(request.Symbol);

    await using var redis = await StackExchangeRedisSeriesCommands.ConnectAsync(options.RedisUrl);
    var tokens = new TieredRefreshTokenStore(
      new ReadOnlyRefreshTokenStore(new RedisRefreshTokenStore(redis, options.RefreshTokenKey)),
      new ReadOnlyRefreshTokenStore(new FileRefreshTokenStore(options.RefreshTokenFile))
    );
    await using var client = new CTraderOpenApiFeedClient(options, tokens)
    {
      TokenRefreshDisabled = true,
    };
    using var connecting = new CancellationTokenSource(ConnectTimeout);
    await client.ConnectAndAuthorizeAsync(connecting.Token);
    var symbol = await client.ResolveSymbolAsync(
      instrument.Feed.CTraderSymbol,
      instrument.Feed.RedisSymbol,
      connecting.Token
    );

    var pager = new TrendbarBackfill(
      backfillBars: 1,
      barsWindowMax: 1,
      maxRequestsPerTimeframe: MaxRequestsPerTimeframe,
      sink: null!, // CollectAsync only reads; the pager never writes a bar here.
      clock: () => DateTimeOffset.UtcNow,
      delay: Task.Delay,
      log: Console.WriteLine,
      warn: Console.Error.WriteLine
    );
    var series = new List<(string Timeframe, IReadOnlyList<OhlcBar> Bars)>();
    foreach (var (timeframe, from) in request.Series)
    {
      using var budget = new CancellationTokenSource(TimeframeBudget);
      var collected = await pager.CollectAsync(
        (start, end, count, token) =>
          WithTimeout(
            requestToken => client.GetTrendbarsAsync(symbol, timeframe, start, end, count, requestToken),
            RequestTimeout,
            token
          ),
        timeframe,
        request.To,
        int.MaxValue,
        from.ToUnixTimeSeconds(),
        budget.Token
      );
      if (collected.Stop != BackfillStop.GapFilled || collected.Bars.Count == 0)
      {
        Console.Error.WriteLine(
          $"export_bars incomplete timeframe={timeframe} stop={collected.Stop} bars={collected.Bars.Count}"
        );
        return 1;
      }
      Console.WriteLine(
        $"export_bars {symbol.RedisSymbol} {timeframe} bars={collected.Bars.Count} "
        + $"requests={collected.Requests} first={Stamp(collected.Bars[0].Timestamp)} "
        + $"last={Stamp(collected.Bars[^1].Timestamp)}"
      );
      series.Add((timeframe, collected.Bars));
    }

    var directory = Path.GetDirectoryName(Path.GetFullPath(request.Out));
    Directory.CreateDirectory(directory!);
    await using (var file = File.Create(request.Out))
    {
      WriteCapture(file, symbol.RedisSymbol, request, series, DateTimeOffset.UtcNow);
    }
    Console.WriteLine($"export_bars wrote {request.Out}");
    return 0;
  }

  internal static Request Parse(string[] args, DateTimeOffset now)
  {
    string Value(string name)
    {
      var index = Array.FindIndex(args, arg => string.Equals(arg, name, StringComparison.OrdinalIgnoreCase));
      return index >= 0 && index + 1 < args.Length
        ? args[index + 1]
        : throw new ArgumentException($"{Flag} requires {name}");
    }

    var to = Instant(Value("--to"));
    if (to > now)
    {
      to = now;
    }
    var series = Value("--series")
      .Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
      .Select(item =>
      {
        var parts = item.Split('=', 2);
        if (parts.Length != 2)
        {
          throw new ArgumentException($"--series wants TF=date, got '{item}'");
        }
        var timeframe = parts[0].ToUpperInvariant();
        _ = TimeframeCodec.ToSeconds(timeframe);
        var from = Instant(parts[1]);
        return from < to
          ? (timeframe, from)
          : throw new ArgumentException($"--series {timeframe} starts at or after --to");
      })
      .ToArray();
    return series.Length > 0
      ? new Request(Value("--symbol").ToUpperInvariant(), series, to, Value("--out"))
      : throw new ArgumentException("--series is empty");
  }

  private static DateTimeOffset Instant(string value) =>
    DateTimeOffset.Parse(
      value,
      CultureInfo.InvariantCulture,
      DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal
    );

  private static string Stamp(long seconds) =>
    DateTimeOffset.FromUnixTimeSeconds(seconds).ToString("yyyy-MM-ddTHH:mm'Z'", CultureInfo.InvariantCulture);

  /// <summary>The capture format read by <c>analysis-engine/internal/replaycapture</c> (version 1).</summary>
  internal static void WriteCapture(
    Stream stream,
    string symbol,
    Request request,
    IReadOnlyList<(string Timeframe, IReadOnlyList<OhlcBar> Bars)> series,
    DateTimeOffset exportedAt
  )
  {
    using var json = new Utf8JsonWriter(stream);
    json.WriteStartObject();
    json.WriteNumber("version", 1);
    json.WriteString("description", $"{symbol} broker trendbars exported for PR-PAR1");
    json.WriteString("symbol", symbol);
    json.WriteStartObject("provenance");
    json.WriteString("source", "cTrader Open API ProtoOAGetTrendbarsReq");
    json.WriteString("exported_at", exportedAt.ToUniversalTime().ToString("O", CultureInfo.InvariantCulture));
    json.WriteString("to", request.To.ToString("O", CultureInfo.InvariantCulture));
    json.WriteEndObject();
    json.WriteStartArray("columns");
    foreach (var column in (string[])["t", "open", "high", "low", "close", "volume"])
    {
      json.WriteStringValue(column);
    }
    json.WriteEndArray();
    json.WriteStartObject("timeframes");
    foreach (var (timeframe, bars) in series)
    {
      json.WriteStartArray(timeframe);
      foreach (var bar in bars)
      {
        json.WriteStartArray();
        json.WriteNumberValue(bar.Timestamp);
        json.WriteNumberValue(bar.Open);
        json.WriteNumberValue(bar.High);
        json.WriteNumberValue(bar.Low);
        json.WriteNumberValue(bar.Close);
        json.WriteNumberValue(bar.Volume);
        json.WriteEndArray();
      }
      json.WriteEndArray();
    }
    json.WriteEndObject();
    json.WriteEndObject();
  }
}

/// <summary>
/// A token store that can be read and never changed. A seed change or a rotation would have to write here, so either
/// one fails the caller instead of disturbing the running executor's token chain.
/// </summary>
internal sealed class ReadOnlyRefreshTokenStore(IRefreshTokenStore inner) : IRefreshTokenStore
{
  public string LastReadTier => inner.LastReadTier;

  public Task<string?> GetAsync(CancellationToken cancellationToken) => inner.GetAsync(cancellationToken);

  public Task SetAsync(string token, CancellationToken cancellationToken) =>
    throw new InvalidOperationException("this token store is read-only");

  public Task DeleteAsync(CancellationToken cancellationToken) =>
    throw new InvalidOperationException("this token store is read-only");
}
