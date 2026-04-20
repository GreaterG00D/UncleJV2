import os
from dotenv import load_dotenv
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (
    MarketOrderRequest,
    LimitOrderRequest,
    StopOrderRequest,
    TakeProfitRequest,
    StopLossRequest,
    GetOrdersRequest,
)
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus, OrderType
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

load_dotenv()


class AlpacaClient:
    def __init__(self, paper: bool = True):
        key = os.environ["ALPACA_KEY"]
        secret = os.environ["ALPACA_SECRET"]
        # ALPACA_PAPER env var can override the constructor argument
        env_paper = os.getenv("ALPACA_PAPER", "true").lower()
        self.paper = paper if env_paper == "true" else False

        self.trading = TradingClient(key, secret, paper=self.paper)
        self.data = StockHistoricalDataClient(key, secret)

    # --- Account ---

    def get_account(self):
        return self.trading.get_account()

    # --- Positions ---

    def get_positions(self):
        return self.trading.get_all_positions()

    def close_position(self, symbol: str):
        return self.trading.close_position(symbol)

    def close_all_positions(self, cancel_orders: bool = True):
        return self.trading.close_all_positions(cancel_orders=cancel_orders)

    # --- Orders ---

    def cancel_all_orders(self):
        return self.trading.cancel_orders()

    def replace_stop_order(self, symbol: str, qty: int, new_stop_price: float):
        """
        Cancel any open stop orders for symbol, then submit a new GTC stop sell.
        Used by the market monitor to trail stops on open positions.
        """
        open_orders = self.trading.get_orders(
            GetOrdersRequest(symbols=[symbol], status=QueryOrderStatus.OPEN)
        )
        for order in open_orders:
            if order.order_type in (OrderType.STOP, OrderType.STOP_LIMIT):
                self.trading.cancel_order_by_id(order.id)

        request = StopOrderRequest(
            symbol=symbol,
            qty=qty,
            side=OrderSide.SELL,
            time_in_force=TimeInForce.GTC,
            stop_price=round(new_stop_price, 2),
        )
        return self.trading.submit_order(request)

    def submit_bracket_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        limit_price: float,
        stop_loss_price: float,
        take_profit_price: float,
        time_in_force: str = "day",
    ):
        order_side = OrderSide.BUY if side.lower() == "buy" else OrderSide.SELL
        tif = TimeInForce.DAY if time_in_force == "day" else TimeInForce.GTC

        request = LimitOrderRequest(
            symbol=symbol,
            qty=qty,
            side=order_side,
            time_in_force=tif,
            limit_price=round(limit_price, 2),
            order_class="bracket",
            take_profit=TakeProfitRequest(limit_price=round(take_profit_price, 2)),
            stop_loss=StopLossRequest(stop_price=round(stop_loss_price, 2)),
        )
        return self.trading.submit_order(request)

    # --- Market data ---

    def get_bars(self, symbols: list[str], start, end, timeframe=TimeFrame.Day):
        request = StockBarsRequest(
            symbol_or_symbols=symbols,
            start=start,
            end=end,
            timeframe=timeframe,
            feed=DataFeed.IEX,  # free-tier feed; SIP requires paid subscription
        )
        return self.data.get_stock_bars(request)
