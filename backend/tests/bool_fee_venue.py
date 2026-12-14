"""A LIVE test venue whose order-status responses can carry a boolean fee. The venue itself always holds the truth (client id, venue order id,
filled quantity, price, actual fee, and its cash, which is charged that fee); only the response it sends goes through the real Order model,
as an adapter would parse it. `bool_fee` switches the boolean on and off, to model a one-off bad response or a venue that keeps sending it."""
from dewako.core.types import OrderStatus
from dewako.exchanges.contract import parse_order
from dewako.exchanges.base import ExchangeError, Fill, OrderNotFound
from hardening_helpers import FakeLive

RATE = 0.001


class BoolFeeExchange(FakeLive):
    def __init__(self, mode="ok", price=100.0):
        super().__init__(mode, price)
        self.bool_fee = True
        self.responses = []            # what the venue sent, for the evidence check: (endpoint, client id, fee value)

    def fee_of(self, o):               # the venue's actual cumulative fee for an order
        return round(RATE * o.filled * (o.price or self.price), 12)

    def _order(self, req, status=OrderStatus.FILLED, filled=None):
        o = super()._order(req, status, filled)
        return o.model_copy(update={"exchange_order_id": str(7_000_000 + len(self.store) + 1)})     # numeric, like most venues

    def raw_answer(self, o, fee):
        """What the venue sends: its own JSON, including request details an adapter must never store."""
        return {"orderId": o.exchange_order_id, "clientOrderId": o.client_order_id, "symbol": o.symbol.replace("/", ""),
                "side": o.side.value, "status": o.status.value, "origQty": str(o.quantity), "executedQty": str(o.filled),
                "price": str(o.price), "commission": fee, "commissionAsset": "USDT",
                "request": {"apiKey": "FAKE-KEY-mN4pR8tV2w", "url": "https://venue.test/api/v3/order?symbol=BTCUSDT&timestamp=1&signature=FAKEsigQ2rT6y",
                            "headers": {"X-MBX-APIKEY": "FAKE-KEY-mN4pR8tV2w"}, "listenKey": "FAKE-listen-Hb7Kd3Jw"}}

    def _respond(self, endpoint, o, known=None):
        fee = True if self.bool_fee else self.fee_of(o)
        self.responses.append((endpoint, o.client_order_id, fee))
        raw = self.raw_answer(o, fee)
        # the adapter's parse: Order fields mapped from the venue's JSON (this adapter also passes the request details through, which
        # parse_order must count and never keep); a boolean fee raises InvalidExchangeResponse with allowlisted evidence only
        fields = {"exchange_order_id": raw["orderId"], "client_order_id": raw["clientOrderId"], "symbol": o.symbol, "side": raw["side"],
                  "type": o.type.value, "status": raw["status"], "quantity": raw["origQty"], "filled": raw["executedQty"],
                  "price": raw["price"], "fee": raw["commission"], "request": raw["request"]}
        return parse_order(fields, operation=endpoint, exchange=self.name, known_exchange_order_id=known)

    async def create_order(self, req):
        self.create_calls += 1
        o = self._order(req, OrderStatus.PARTIAL, filled=req.quantity / 2) if self.mode == "partial" else self._order(req)
        self.store[req.client_order_id] = o                               # the venue accepted and (partly) filled it
        return self._respond("create_order", o)

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        if self.get_fails:
            raise ExchangeError("exchange unreachable")
        o = self.store.get(client_order_id)
        if o is None:
            raise OrderNotFound("no such order")
        return self._respond("get_order", o, known=order_id)

    async def get_open_orders(self, symbol=None):
        if self.get_fails:
            raise ExchangeError("exchange unreachable")
        return [self._respond("get_open_orders", o) for o in self.store.values() if o.status in (OrderStatus.OPEN, OrderStatus.PARTIAL)]

    def complete(self, client_order_id):                                  # the rest of a partial order fills on the venue
        o = self.store[client_order_id]
        self.store[client_order_id] = o.model_copy(update={"filled": o.quantity, "status": OrderStatus.FILLED})

    def _net(self):
        qty, usdt = super()._net()
        return qty, usdt - sum(self.fee_of(o) for o in self.store.values())    # the venue charges its fee in USDT

    async def get_fills(self, since=None):
        return [Fill(f"T-{o.client_order_id}", o.client_order_id, o.exchange_order_id, o.symbol, o.side.value, o.filled,
                     o.price or self.price, self.fee_of(o), "USDT") for o in self.store.values() if o.filled > 0]
