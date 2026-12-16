namespace ApexVoid.CTraderFeed;

public sealed partial class CTraderOpenApiFeedClient
{
  /// <summary>PR-PAR1c, <see cref="DealExport"/> only: the broker's deal rows of one window as sent, unprojected. Read-only.</summary>
  internal Task<ProtoOADealListRes> ListDealsForExportAsync(long fromTimestampMs, long toTimestampMs, CancellationToken cancellationToken) =>
    SendAndWaitAsync<ProtoOADealListRes>(
      new ProtoOADealListReq { CtidTraderAccountId = options.AccountId, FromTimestamp = fromTimestampMs, ToTimestamp = toTimestampMs, MaxRows = 5000 },
      res => res.CtidTraderAccountId == options.AccountId,
      cancellationToken,
      TimeSpan.FromSeconds(30)
    );

  /// <summary>PR-PAR1c, <see cref="DealExport"/> only: every order of one window as sent, unfilled and cancelled ones included. Read-only.</summary>
  internal Task<ProtoOAOrderListRes> ListOrdersForExportAsync(long fromTimestampMs, long toTimestampMs, CancellationToken cancellationToken) =>
    SendAndWaitAsync<ProtoOAOrderListRes>(
      new ProtoOAOrderListReq { CtidTraderAccountId = options.AccountId, FromTimestamp = fromTimestampMs, ToTimestamp = toTimestampMs },
      res => res.CtidTraderAccountId == options.AccountId,
      cancellationToken,
      TimeSpan.FromSeconds(30)
    );
}
