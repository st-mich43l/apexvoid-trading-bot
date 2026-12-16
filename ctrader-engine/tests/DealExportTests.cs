using System.Text.Json;
using Xunit;

namespace ApexVoid.CTraderFeed.Tests;

public sealed class DealExportTests
{
  [Fact]
  public void EveryRowCarriesItsAccountAndTheBrokersOwnIntegers()
  {
    var deal = new ProtoOADeal
    {
      DealId = 7, OrderId = 8, PositionId = 9, Volume = 1000, FilledVolume = 1000, SymbolId = 41, CreateTimestamp = 1, ExecutionTimestamp = 2,
      TradeSide = ProtoOATradeSide.Sell, DealStatus = ProtoOADealStatus.Filled, MoneyDigits = 2,
      ClosePositionDetail = new ProtoOAClosePositionDetail { EntryPrice = 4000.5, GrossProfit = 1098, Swap = 0, Commission = -12, Balance = 132015, MoneyDigits = 2 },
    };
    var order = new ProtoOAOrder
    {
      OrderId = 8, TradeData = new ProtoOATradeData { SymbolId = 41, Volume = 1000, TradeSide = ProtoOATradeSide.Buy, OpenTimestamp = 1 },
      OrderType = ProtoOAOrderType.Limit, OrderStatus = ProtoOAOrderStatus.OrderStatusCancelled, LimitPrice = 3999.5, ClientOrderId = "v8:abc:L2",
    };
    using var stream = new MemoryStream();
    DealExport.Write(stream, DateTimeOffset.UnixEpoch, DateTimeOffset.UnixEpoch.AddDays(1), [new DealExport.DealRow(123, deal)], [new DealExport.OrderRow(123, order)]);

    using var json = JsonDocument.Parse(stream.ToArray());
    var written = json.RootElement.GetProperty("deals")[0];
    Assert.Equal(123, written.GetProperty("account_id").GetInt64());
    Assert.Equal(2, written.GetProperty("money_digits").GetInt32());
    Assert.Equal(1098, written.GetProperty("close").GetProperty("gross_profit").GetInt64());
    var resting = json.RootElement.GetProperty("orders")[0];
    Assert.Equal("v8:abc:L2", resting.GetProperty("client_order_id").GetString());
    Assert.Equal("Limit", resting.GetProperty("type").GetString());
    Assert.Equal(3999.5, resting.GetProperty("limit_price").GetDouble());
    Assert.False(resting.TryGetProperty("stop_loss", out _));
  }
}
