# -*- coding: utf-8 -*-
"""
Клиент Dzengi REST API.

Использует публичные рыночные данные:
- /api/v1/exchangeInfo
- /api/v1/klines
- /api/v1/depth
- /api/v1/ticker/24hr
- /api/v1/time

Приватные запросы подписываются HMAC-SHA256.
Проверь актуальную схему подписи в Swagger:
https://apitradedoc.dzengi.com/swagger-ui.html#/
"""

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional  # noqa: UP035
from urllib.parse import urlencode

import requests


class DzengiClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        timeout: int = 20,
    ):
        self.base_url = (base_url or os.getenv("DZENGI_BASE_URL", "https://api-adapter.dzengi.com")).rstrip("/")
        self.api_key = api_key or os.getenv("DZENGI_API_KEY", "")
        self.api_secret = api_secret or os.getenv("DZENGI_API_SECRET", "")
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def now_ms() -> int:
        return int(time.time() * 1000)

    def _sign(self, params: Dict[str, Any]) -> str:
        if not self.api_secret:
            raise ValueError("DZENGI_API_SECRET не задан в .env")
        query = urlencode(params, doseq=True)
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

        headers = {}
        if signed:
            if not self.api_key:
                raise ValueError("DZENGI_API_KEY не задан в .env")
            params.setdefault("timestamp", self.now_ms())
            params.setdefault("recvWindow", 5000)
            params["signature"] = self._sign(params)
            headers["X-MBX-APIKEY"] = self.api_key

        url = f"{self.base_url}{path}"
        response = self.session.request(
            method=method,
            url=url,
            params=params,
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
        return int(data["payload"]["serverTime"])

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
        return data.get("payload", [])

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
