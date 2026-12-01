# -*- coding: utf-8 -*-
"""Клиент Dzengi REST API."""

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional  # noqa: UP035

import requests

DEFAULT_BASE_URL = "https://api-adapter.dzengi.com"


class DzengiClient:
    def __init__(self, base_url=None, api_key=None, api_secret=None, timeout=20):
        self.base_url = (base_url or os.getenv("DZENGI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or os.getenv("DZENGI_API_KEY", "")
        self.api_secret = api_secret or os.getenv("DZENGI_API_SECRET", "")
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        """BTC/USD_LEVERAGE -> BTC%2FUSD_LEVERAGE (уже закодированное не трогаем)."""
        return symbol.strip().replace("/", "%2F")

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

        query = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
        headers = {}

        if signed:
            if not self.api_key:
                raise ValueError("DZENGI_API_KEY не задан")
            base_query = f"timestamp={self.now_ms()}&recvWindow=5000"
            if query:
                base_query = f"{query}&{base_query}"
            query = f"{base_query}&signature={self._sign(base_query)}"
            headers["X-MBX-APIKEY"] = self.api_key

        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"

        response = self.session.request(method, url, headers=headers, timeout=self.timeout)
        if response.status_code >= 400:
            raise RuntimeError(f"Dzengi API error {response.status_code}: {response.text[:500]}")

        try:
            return response.json()
        except ValueError:
            return response.text

    def server_time(self) -> int:
        data = self._request("GET", "/api/v1/time")
        if isinstance(data, dict):
            return int(data.get("serverTime") or data.get("payload", {}).get("serverTime"))
        raise RuntimeError(f"Неожиданный ответ /time: {data}")

    def exchange_info(self) -> Any:
        return self._request("GET", "/api/v1/exchangeInfo")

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
