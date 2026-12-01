# -*- coding: utf-8 -*-
"""
Клиент Dzengi REST API.

Важно: Dzengi ожидает символ в URL-encoded формате:
BTC/USD -> BTC%2FUSD
ETH/USD -> ETH%2FUSD

В .env можно указывать обычный формат:
DZENGI_SYMBOLS=BTC/USD,ETH/USD

Клиент сам преобразует его в BTC%2FUSD и ETH%2FUSD.
"""

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional

import requests


class DzengiClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        timeout: int = 20,
    ):
        self.base_url = (
            base_url
            or os.getenv("DZENGI_BASE_URL", "https://api-adapter.dzengi.com")
        ).rstrip("/")

        self.api_key = api_key or os.getenv("DZENGI_API_KEY", "")
        self.api_secret = api_secret or os.getenv("DZENGI_API_SECRET", "")
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        return symbol.strip().replace("/", "%2F")

    def _sign(self, query: str) -> str:
        if not self.api_secret:
            raise ValueError("DZENGI_API_SECRET не задан в .env")

        return hmac.new(
            self.api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        signed: bool = False,
    ) -> Any:
        params = dict(params or {})

        if "symbol" in params:
            params["symbol"] = self.normalize_symbol(params["symbol"])

        query_parts = []
        for key, value in params.items():
            if value is None:
                continue
            query_parts.append(f"{key}={value}")

        query = "&".join(query_parts)
        headers = {}

        if signed:
            if not self.api_key:
                raise ValueError("DZENGI_API_KEY не задан в .env")

            timestamp = self.now_ms()
            recv_window = 5000

            base_query = f"timestamp={timestamp}&recvWindow={recv_window}"
            if query:
                base_query = f"{query}&{base_query}"

            signature = self._sign(base_query)
            query = f"{base_query}&signature={signature}"
            headers["X-MBX-APIKEY"] = self.api_key

        url = f"{self.base_url}{path}"
        if query:
            url = f"{url}?{query}"

        response = self.session.request(
            method=method,
            url=url,
            headers=headers,
            timeout=self.timeout,
        )

        if response.status_code >= 400:
            raise RuntimeError(
                f"Dzengi API error {response.status_code}: {response.text[:500]}"
            )

        try:
            return response.json()
        except ValueError:
            return response.text

    def server_time(self) -> int:
        data = self._request("GET", "/api/v1/time")
        return int(data["serverTime"])

    def exchange_info(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/exchangeInfo")

    def klines(
        self,
        symbol: str,
        interval: str = "1h",
        limit: int = 300,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
    ):
        params = {
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        }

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

    def order_book(self, symbol: str, limit: int = 100) -> Dict[str, Any]:
        data = self._request(
            "GET",
            "/api/v1/depth",
            params={"symbol": symbol, "limit": limit},
        )
        return data.get("payload", {})

    def ticker_24h(self, symbol: str) -> Dict[str, Any]:
        data = self._request(
            "GET",
            "/api/v1/ticker/24hr",
            params={"symbol": symbol},
        )
        return data.get("payload", {})

    def account(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/account", signed=True)
