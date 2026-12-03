# -*- coding: utf-8 -*-
"""Клиент Dzengi REST API."""

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional  # noqa: UP035
from urllib.parse import quote, unquote, urlencode

import requests

DEFAULT_BASE_URL = "https://api-adapter.dzengi.com"
DEMO_BASE_URL = "https://demo-api-adapter.dzengi.com"


class DzengiAPIError(RuntimeError):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class DzengiClient:
    def __init__(self, base_url=None, api_key=None, api_secret=None, timeout=20):
        self.base_url = (base_url or os.getenv("DZENGI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or os.getenv("DZENGI_API_KEY", "")
        self.api_secret = api_secret or os.getenv("DZENGI_API_SECRET", "")
        self.timeout = timeout
        self.time_offset_ms = 0
        self.session = requests.Session()

    @staticmethod
    def now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        """Return the raw symbol; URL encoding happens once in the signed query."""
        return unquote(symbol.strip())

    def _sign(self, query: str) -> str:
        if not self.api_secret:
            raise ValueError("DZENGI_API_SECRET не задан")
        return hmac.new(
            self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None, signed: bool = False) -> Any:
        params = dict(params or {})
        if "symbol" in params:
            params["symbol"] = self.normalize_symbol(params["symbol"])

        request_params = [
            (key, str(value).lower() if isinstance(value, bool) else value)
            for key, value in params.items()
            if value is not None
        ]
        headers = {}

        if signed:
            if not self.api_key:
                raise ValueError("DZENGI_API_KEY не задан")
            request_params.extend([
                ("timestamp", self.now_ms() + self.time_offset_ms),
                ("recvWindow", 5000),
            ])
            base_query = urlencode(request_params, quote_via=quote, safe="~")
            request_params.append(("signature", self._sign(base_query)))
            headers["X-MBX-APIKEY"] = self.api_key

        url = f"{self.base_url}{path}"
        if request_params:
            url = f"{url}?{urlencode(request_params, quote_via=quote, safe='~')}"

        response = self.session.request(method, url, headers=headers, timeout=self.timeout)
        if response.status_code >= 400:
            raise DzengiAPIError(
                response.status_code,
                f"Dzengi API error {response.status_code}: {response.text[:500]}",
            )

        try:
            return response.json()
        except ValueError:
            return response.text

    def server_time(self) -> int:
        data = self._request("GET", "/api/v1/time")
        if isinstance(data, dict):
            payload = data.get("payload") or {}
            return int(data.get("serverTime") or payload.get("serverTime"))
        raise RuntimeError(f"Неожиданный ответ /time: {data}")

    def sync_server_time(self) -> int:
        server_time = self.server_time()
        self.time_offset_ms = server_time - self.now_ms()
        return server_time

    def exchange_info(self, signed=False) -> Any:
        return self._request("GET", "/api/v1/exchangeInfo", signed=signed)

    def klines(self, symbol, interval="1h", limit=300, start_time=None, end_time=None):
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time
        data = self._request("GET", "/api/v1/klines", params=params)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("payload", data.get("data", []))
        return []

    def order_book(self, symbol, limit=100) -> dict:
        data = self._request("GET", "/api/v1/depth", params={"symbol": symbol, "limit": limit})
        if isinstance(data, dict):
            return data.get("payload", data)
        return {"bids": [], "asks": []}

    def ticker_24h(self, symbol) -> dict:
        data = self._request("GET", "/api/v1/ticker/24hr", params={"symbol": symbol})
        if isinstance(data, dict):
            return data.get("payload", data)
        if isinstance(data, list) and data:
            return data[0]
        return {}

    def account(self) -> Any:
        return self._request("GET", "/api/v1/account", signed=True)

    def trading_limits(self, symbol) -> Any:
        return self._request("GET", "/api/v1/tradingLimits", {"symbol": symbol})

    def leverage_settings(self, symbol) -> Any:
        return self._request("GET", "/api/v1/leverageSettings", {"symbol": symbol}, signed=True)

    def trading_fees(self, symbol) -> Any:
        return self._request("GET", "/api/v1/tradingFees", {"symbol": symbol}, signed=True)

    def open_orders(self, symbol) -> Any:
        return self._request("GET", "/api/v1/openOrders", {"symbol": symbol}, signed=True)

    def fetch_order(self, symbol, order_id) -> Any:
        return self._request(
            "GET", "/api/v1/fetchOrder", {"symbol": symbol, "orderId": order_id}, signed=True
        )

    def cancel_order(self, symbol, order_id) -> Any:
        return self._request(
            "DELETE", "/api/v1/order", {"symbol": symbol, "orderId": order_id}, signed=True
        )

    def trading_positions(self) -> Any:
        return self._request("GET", "/api/v1/tradingPositions", signed=True)

    def trading_positions_history(self, symbol=None, start_time=None, end_time=None, limit=1000) -> Any:
        params = {"symbol": symbol, "from": start_time, "to": end_time, "limit": limit}
        return self._request("GET", "/api/v1/tradingPositionsHistory", params, signed=True)

    def create_order(
        self,
        *,
        symbol,
        account_id,
        quantity,
        leverage,
        stop_loss,
        take_profit,
    ) -> Any:
        params = {
            "symbol": symbol,
            "accountId": account_id,
            "type": "MARKET",
            "side": "SELL",
            "quantity": quantity,
            "leverage": leverage,
            "stopLoss": stop_loss,
            "takeProfit": take_profit,
            "guaranteedStopLoss": False,
            "trailingStopLoss": False,
            "newOrderRespType": "RESULT",
        }
        return self._request("POST", "/api/v1/order", params, signed=True)

    def close_trading_position(self, position_id) -> Any:
        return self._request(
            "POST", "/api/v1/closeTradingPosition", {"positionId": position_id}, signed=True
        )
