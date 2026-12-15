using System.Text.Json;
using Xunit;

namespace ApexVoid.CTraderFeed.Tests;

// PR-PAR1: the bar export runs beside the live executor, so it must never refresh or rewrite the shared token.
public class BarExportTests
{
  private static readonly FeedOptions Options = new(
    "client", "secret", "access", "refresh", 1, "localhost", 1, "XAUUSD", "XAU", ["M5"], 1, "localhost", 1,
    "bars", 1, "/tmp/hb", "/tmp/hb2", "token", "/tmp/token", TimeSpan.FromSeconds(1), TimeSpan.FromDays(5),
    TimeSpan.FromHours(1)
  );

  private sealed class Store(string? value) : IRefreshTokenStore
  {
    public int Writes;
    public Task<string?> GetAsync(CancellationToken ct) => Task.FromResult(value);
    public Task SetAsync(string token, CancellationToken ct) { Writes++; return Task.CompletedTask; }
    public Task DeleteAsync(CancellationToken ct) { Writes++; return Task.CompletedTask; }
  }

  [Fact]
  public async Task AReadOnlyStoreNeverWritesEvenWhenTheSeedChanged()
  {
    var persisted = $$"""{"Seed":"{{new string('a', 64)}}","Current":"old"}""";
    foreach (var value in new[] { persisted, null, "not a document" })
    {
      var inner = new Store(value);
      var state = new RefreshTokenState(Options, new ReadOnlyRefreshTokenStore(inner), log: _ => { });
      await Assert.ThrowsAsync<InvalidOperationException>(() => state.SeedAsync(CancellationToken.None));
      Assert.Equal(0, inner.Writes);
    }
  }

  [Fact]
  public async Task AnExportClientRefusesToRefreshTheToken()
  {
    await using var client = new CTraderOpenApiFeedClient(Options, new Store(null)) { TokenRefreshDisabled = true };
    await Assert.ThrowsAsync<InvalidOperationException>(() => client.RefreshTokenAsync(CancellationToken.None));
  }

  [Fact]
  public void ArgumentsAreParsedAndToIsNeverInTheFuture()
  {
    var now = new DateTimeOffset(2026, 9, 26, 12, 0, 0, TimeSpan.Zero);
    var request = BarExport.Parse(
      ["--export-bars", "--symbol", "xau", "--series", "m5=2026-09-14,H1=2026-07-01", "--to", "2026-09-27", "--out", "/tmp/a.json"],
      now
    );
    Assert.Equal("XAU", request.Symbol);
    Assert.Equal(now, request.To);
    Assert.Equal(["M5", "H1"], request.Series.Select(item => item.Timeframe));
    Assert.Equal(new DateTimeOffset(2026, 9, 14, 0, 0, 0, TimeSpan.Zero), request.Series[0].From);
    Assert.Throws<ArgumentException>(() => BarExport.Parse(["--export-bars", "--symbol", "XAU"], now));
    Assert.Throws<ArgumentException>(() => BarExport.Parse(
      ["--symbol", "XAU", "--series", "M5=2026-09-28", "--to", "2026-09-27", "--out", "x"], now
    ));
  }

  [Fact]
  public async Task EveryRequestHasItsOwnTimeoutAndEveryTimeframeItsOwnBudget()
  {
    Assert.Equal(TimeSpan.FromSeconds(30), BarExport.RequestTimeout);
    Assert.Equal(TimeSpan.FromMinutes(10), BarExport.TimeframeBudget);
    Assert.Equal(7, await BarExport.WithTimeout(_ => Task.FromResult(7), TimeSpan.FromSeconds(5), CancellationToken.None));
    await Assert.ThrowsAnyAsync<OperationCanceledException>(
      () => BarExport.WithTimeout(
        async token => { await Task.Delay(Timeout.Infinite, token); return 0; },
        TimeSpan.FromMilliseconds(50),
        CancellationToken.None
      )
    );
    using var outer = new CancellationTokenSource();
    outer.Cancel();
    await Assert.ThrowsAnyAsync<OperationCanceledException>(
      () => BarExport.WithTimeout(
        async token => { await Task.Delay(Timeout.Infinite, token); return 0; },
        TimeSpan.FromSeconds(30),
        outer.Token
      )
    );
  }

  [Fact]
  public void TheCaptureIsTheReplayFormat()
  {
    var request = new BarExport.Request("XAU", [("M5", DateTimeOffset.UnixEpoch)], DateTimeOffset.UnixEpoch, "x");
    using var stream = new MemoryStream();
    BarExport.WriteCapture(
      stream, "XAU", request,
      [("M5", new[] { new OhlcBar(300, 3700.10m, 3701.25m, 3699.00m, 3700.50m, 42) })],
      DateTimeOffset.UnixEpoch
    );
    using var document = JsonDocument.Parse(stream.ToArray());
    var root = document.RootElement;
    Assert.Equal(1, root.GetProperty("version").GetInt32());
    Assert.Equal("XAU", root.GetProperty("symbol").GetString());
    Assert.Equal(
      "t,open,high,low,close,volume",
      string.Join(',', root.GetProperty("columns").EnumerateArray().Select(item => item.GetString()))
    );
    var bar = root.GetProperty("timeframes").GetProperty("M5")[0].EnumerateArray().Select(item => item.GetDecimal());
    Assert.Equal([300m, 3700.10m, 3701.25m, 3699.00m, 3700.50m, 42m], bar);
  }
}
