"""Fail-closed local execution of confirmed bearish signals."""

import json
import math
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN
from urllib.parse import unquote

from dzengi_client import DEFAULT_BASE_URL, DEMO_BASE_URL, DzengiAPIError
import storage
from storage import reserve_execution_order, update_execution_order


LIVE_CONFIRMATION = "I_ACCEPT_LIVE_TRADING_RISK"


def _payload(response):
    if isinstance(response, list):
        return response
    if not isinstance(response, dict):
        raise RuntimeError(f"Unexpected Dzengi response: {response!r}")
    if response.get("status") not in (None, "OK"):
        raise RuntimeError(
            f"Dzengi rejected request: {response.get('status')} "
            f"{response.get('msg') or response.get('message') or ''}"
        )
    return response.get("payload", response)


def _records(response, key=None):
    payload = _payload(response)
    if isinstance(payload, dict) and key:
        payload = payload.get(key)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and not key:
        return [payload]
    raise RuntimeError(f"Unexpected Dzengi response payload: {payload!r}")


def _symbol(value):
    return unquote(str(value)).strip().upper()


def _same_instrument(left, right):
    return _symbol(left).removesuffix("_LEVERAGE") == _symbol(right).removesuffix("_LEVERAGE")


def _decimal(value, name):
    try:
        result = Decimal(str(value))
    except Exception as error:
        raise ValueError(f"Invalid {name}: {value!r}") from error
    if not result.is_finite():
        raise ValueError(f"Invalid {name}: {value!r}")
    return result


def _floor_step(value, step):
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _ceil_step(value, step):
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def size_short_order(
    *,
    entry_price,
    stop_loss,
    take_profit,
    risk_budget_usd,
    min_volume,
    max_volume,
    min_step,
    tick_size,
    spread,
    fee_pct,
):
    entry = _decimal(entry_price, "entry price")
    stop = _decimal(stop_loss, "stop loss")
    target = _decimal(take_profit, "take profit")
    budget = _decimal(risk_budget_usd, "risk budget")
    volume_min = _decimal(min_volume, "minimum volume")
    volume_max = _decimal(max_volume, "maximum volume")
    step = _decimal(min_step, "volume step")
    tick = _decimal(tick_size, "tick size")
    current_spread = _decimal(spread, "spread")
    fee = _decimal(fee_pct, "trading fee")

    if min(entry, stop, target, budget, volume_min, volume_max, step, tick) <= 0:
        raise ValueError("Prices, risk, minimum volume, and increments must be positive")
    if stop <= entry or target >= entry or current_spread < 0 or fee < 0:
        raise ValueError("Invalid short entry/stop/target levels or trading costs")
    if volume_max < volume_min:
        raise ValueError("Maximum volume is below minimum volume")

    rounded_stop = _ceil_step(stop, tick)
    rounded_target = _floor_step(target, tick)
    risk_per_unit = (
        rounded_stop - entry + current_spread
        + (entry + rounded_stop) * fee / Decimal(100)
    )
    if risk_per_unit <= 0:
        raise ValueError("Calculated risk per unit is not positive")

    quantity = _floor_step(budget / risk_per_unit, step)
    quantity = min(quantity, _floor_step(volume_max, step))
    estimated_risk = quantity * risk_per_unit
    if quantity < volume_min:
        raise ValueError(
            f"Minimum volume would exceed per-trade risk budget "
            f"({volume_min * risk_per_unit:.4f} > {budget:.2f} USD)"
        )
    if estimated_risk > budget:
        raise ValueError("Rounded order exceeds per-trade risk budget")

    return {
        "quantity": quantity,
        "entry_price": entry,
        "stop_loss": rounded_stop,
        "take_profit": rounded_target,
        "estimated_risk_usd": estimated_risk,
    }


def _single_resource(response, name):
    items = _records(response)
    if len(items) != 1 or not isinstance(items[0], dict):
        raise RuntimeError(f"Expected one {name} resource, received {items!r}")
    return items[0]


def _account_id(client):
    account = _payload(client.account())
    if account.get("canTrade") is False:
        raise RuntimeError("Dzengi account is not permitted to trade")

    balances = account.get("balances")
    if not isinstance(balances, list):
        raise RuntimeError("Account response does not contain balances")
    candidates = [
        balance for balance in balances
        if (balance.get("asset") or balance.get("currency")) == "USD"
        and balance.get("collateralCurrency") in (True, "USD")
        and float(balance.get("free") or 0) > 0
    ]
    defaults = [balance for balance in candidates if balance.get("default") is True]
    if len(defaults) == 1:
        selected = defaults[0]
    elif len(candidates) == 1:
        selected = candidates[0]
    else:
        raise RuntimeError("USD collateral account is missing or ambiguous")
    account_id = selected.get("accountId") or account.get("accountId")
    if not account_id:
        raise RuntimeError("No funded USD collateral account was found")
    return str(account_id)


def _limits(client, symbol):
    payload = _payload(client.trading_limits(symbol))
    if isinstance(payload, dict):
        items = payload.get("limits") or payload.get("symbols") or [payload]
    else:
        items = payload
    matches = [
        item for item in items
        if isinstance(item, dict)
        and (not item.get("symbol") or _same_instrument(item["symbol"], symbol))
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Could not uniquely resolve trading limits for {symbol}")
    return matches[0]


def _fee_pct(client, symbol):
    payload = _payload(client.trading_fees(symbol))
    if isinstance(payload, dict):
        items = payload.get("fees") or [payload]
    else:
        items = payload
    matches = [
        item for item in items
        if isinstance(item, dict)
        and (not item.get("symbol") or _same_instrument(item["symbol"], symbol))
    ]
    if len(matches) != 1 or matches[0].get("fee") is None:
        raise RuntimeError(f"Could not resolve trading fee for {symbol}")
    return matches[0]["fee"]


def _leverage(client, symbol):
    settings = _payload(client.leverage_settings(symbol))
    values = settings.get("values") if isinstance(settings, dict) else None
    valid = set()
    for value in values or []:
        parsed = _decimal(value, "leverage")
        if parsed > 0 and parsed == parsed.to_integral_value():
            valid.add(int(parsed))
    if not valid:
        raise RuntimeError(f"No supported leverage values returned for {symbol}")
    return min(valid)


def _check_no_open_trade(client, symbol):
    positions = _records(client.trading_positions(), "positions")
    for position in positions:
        if not isinstance(position, dict) or not position.get("symbol"):
            raise RuntimeError("Position response is missing its symbol")
        if not _same_instrument(position.get("symbol"), symbol):
            continue
        if float(position.get("openQuantity") or 0) > 0:
            raise RuntimeError(f"An active account position already exists for {symbol}")

    orders = _records(client.open_orders(symbol), "orders")
    terminal = {"FILLED", "CANCELED", "CANCELLED", "REJECTED", "EXPIRED"}
    for order in orders:
        if not isinstance(order, dict) or not order.get("symbol"):
            raise RuntimeError("Open-order response is missing its symbol")
        if _same_instrument(order.get("symbol"), symbol) and str(
            order.get("status", "")
        ).upper() not in terminal:
            raise RuntimeError(f"An open account order already exists for {symbol}")


def _book(client, symbol):
    book = _payload(client.order_book(symbol, limit=5))
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    if not bids or not asks:
        raise RuntimeError(f"Order book is empty for {symbol}")
    bid = _decimal(bids[0][0], "best bid")
    ask = _decimal(asks[0][0], "best ask")
    if bid <= 0 or ask < bid:
        raise RuntimeError(f"Invalid best bid/ask for {symbol}")
    return bid, ask, ask - bid


def _validate_mode(client, settings):
    if not settings.get("leverage_order_semantics_confirmed"):
        raise RuntimeError(
            "Leverage account, quantity, and protection semantics must be verified in demo"
        )
    mode = settings.get("trading_mode", "disabled")
    if mode == "demo":
        if client.base_url != DEMO_BASE_URL:
            raise RuntimeError("Demo trading requires the official demo API base URL")
    elif mode == "live":
        if client.base_url != DEFAULT_BASE_URL:
            raise RuntimeError("Live trading requires the official production API base URL")
        if (
            not settings.get("allow_live_trading")
            or settings.get("live_trading_confirmation") != LIVE_CONFIRMATION
        ):
            raise RuntimeError("Live trading requires two explicit confirmation flags")
    else:
        raise RuntimeError(f"Unsupported trading mode: {mode}")


def execute_signal(client, position, signal, settings):
    if not settings.get("auto_trading_enabled"):
        return {"status": "disabled", "reason": "AUTO_TRADING_ENABLED is false"}
    _validate_mode(client, settings)

    symbol = position["symbol"]
    if not symbol.upper().endswith("_LEVERAGE"):
        raise RuntimeError("Automatic execution is restricted to leverage symbols")
    if "/" not in unquote(symbol):
        raise RuntimeError("Expected a base/quote symbol")
    base_quote = unquote(symbol).removesuffix("_LEVERAGE").split("/", 1)
    if len(base_quote) != 2 or base_quote[1].upper() != "USD":
        raise RuntimeError("Risk sizing is only implemented for USD-quoted instruments")
    if settings.get("entry_order_type") != "MARKET":
        raise RuntimeError("Only MARKET entry orders are currently supported")
    score = _decimal(signal.get("bearish_score"), "bearish score")
    threshold = _decimal(settings["alert_threshold"], "alert threshold")
    if not signal.get("confirmed") or score < threshold:
        return {"status": "skipped", "reason": "signal is not confirmed or below threshold"}

    signal_id = position["position_id"]
    risk_budget = float(settings["max_risk_per_trade_usd"])
    daily_limit = float(settings["max_daily_risk_usd"])
    if risk_budget <= 0 or daily_limit <= 0 or risk_budget > daily_limit:
        raise ValueError("Risk budgets must be positive and per-trade risk cannot exceed daily risk")

    _check_no_open_trade(client, symbol)
    bid, ask, spread = _book(client, symbol)
    mid = (bid + ask) / 2
    signal_price = _decimal(position["entry_price"], "signal price")
    if signal_price <= 0:
        raise ValueError("Signal price must be positive")
    deviation_pct = abs(mid - signal_price) / signal_price * Decimal(100)
    max_deviation_pct = _decimal(
        settings.get("max_order_deviation_pct", settings["max_spread_pct"]),
        "maximum price deviation",
    )
    spread_pct = spread / mid * Decimal(100)
    if spread_pct > _decimal(settings["max_spread_pct"], "maximum spread"):
        raise RuntimeError(f"Live spread {spread_pct:.4f}% exceeds configured limit")
    if deviation_pct > max_deviation_pct:
        raise RuntimeError(f"Price moved {deviation_pct:.4f}% since signal")

    limits = _limits(client, symbol)
    required_limits = ("minVolume", "maxVolume", "minStep", "tickSize")
    if any(limits.get(key) is None for key in required_limits):
        raise RuntimeError(f"Incomplete trading limits for {symbol}: {limits!r}")
    fee = _fee_pct(client, symbol)
    leverage = _leverage(client, symbol)
    account_id = _account_id(client)

    sized = size_short_order(
        entry_price=bid,
        stop_loss=position["invalidation_level"],
        take_profit=position["target_1"],
        risk_budget_usd=risk_budget,
        min_volume=limits["minVolume"],
        max_volume=limits["maxVolume"],
        min_step=limits["minStep"],
        tick_size=limits["tickSize"],
        spread=spread,
        fee_pct=fee,
    )

    risk_day = datetime.now().astimezone().date().isoformat()
    now = datetime.now().astimezone().isoformat()
    order = {
        "signal_id": signal_id,
        "risk_day": risk_day,
        "created_at": now,
        "updated_at": now,
        "symbol": symbol,
        "environment": settings["trading_mode"],
        "order_type": "MARKET",
        "side": "SELL",
        "quantity": float(sized["quantity"]),
        "estimated_risk_usd": float(sized["estimated_risk_usd"]),
        "entry_price": float(sized["entry_price"]),
        "stop_loss": float(sized["stop_loss"]),
        "take_profit": float(sized["take_profit"]),
        "leverage": leverage,
        "status": "submitting",
    }
    reserved, reason = reserve_execution_order(order, daily_limit)
    if not reserved:
        return {"status": "blocked", "reason": reason}

    try:
        response = client.create_order(
            symbol=symbol,
            account_id=account_id,
            quantity=format(sized["quantity"], "f"),
            leverage=leverage,
            stop_loss=format(sized["stop_loss"], "f"),
            take_profit=format(sized["take_profit"], "f"),
        )
        payload = _single_resource(response, "order")
        order_id = payload.get("orderId")
        if not order_id:
            raise RuntimeError(f"Order response omitted orderId: {response!r}")
        api_status = str(payload.get("status") or "UNKNOWN").upper()
        db_status = (
            "rejected" if api_status in {"REJECTED", "CANCELED", "CANCELLED", "EXPIRED"}
            else "filled" if api_status == "FILLED"
            else "accepted"
        )
        update_execution_order(
            signal_id,
            updated_at=datetime.now().astimezone().isoformat(),
            order_id=str(order_id),
            position_id=payload.get("positionId"),
            status=db_status,
            response_json=json.dumps(response, ensure_ascii=False, default=str),
            error=None,
        )
        return {
            "status": db_status,
            "order_id": str(order_id),
            "quantity": order["quantity"],
            "estimated_risk_usd": order["estimated_risk_usd"],
            "leverage": leverage,
        }
    except DzengiAPIError as error:
        status = "rejected" if error.status_code in {400, 401, 403} else "unknown"
        update_execution_order(
            signal_id,
            updated_at=datetime.now().astimezone().isoformat(),
            status=status,
            error=str(error),
        )
        raise
    except Exception as error:
        update_execution_order(
            signal_id,
            updated_at=datetime.now().astimezone().isoformat(),
            status="unknown",
            error=str(error),
        )
        raise


def _created_time_ms(value):
    timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        timestamp = timestamp.astimezone()
    return int(timestamp.timestamp() * 1000)


def _history_values(records):
    valid = [record for record in records if isinstance(record, dict)]
    if not valid:
        return None, None, None, None, None

    quantities = [
        abs(_finite_float(record["quantity"], "closed quantity"))
        for record in valid
        if record.get("quantity") is not None
    ]
    priced = [
        (
            _finite_float(record["price"], "close price"),
            abs(_finite_float(record.get("quantity") or 0, "closed quantity")),
        )
        for record in valid
        if record.get("price") is not None
    ]
    close_quantity = sum(quantities) if quantities else None
    if priced:
        weight = sum(quantity for _, quantity in priced)
        close_price = (
            sum(price * quantity for price, quantity in priced) / weight
            if weight
            else sum(price for price, _ in priced) / len(priced)
        )
    else:
        close_price = None

    pnl_values = [
        _finite_float(record.get("rplConverted", record.get("rpl")), "realized PnL")
        for record in valid
        if record.get("rplConverted") is not None or record.get("rpl") is not None
    ]
    fee_values = [
        _finite_float(record["fee"], "trading fee")
        for record in valid
        if record.get("fee") is not None
    ]
    timestamped = [
        record for record in valid if record.get("execTimestamp") is not None
    ]
    last_event = max(timestamped, key=lambda record: int(record["execTimestamp"])) if timestamped else None
    closed_at = (
        datetime.fromtimestamp(int(last_event["execTimestamp"]) / 1000, timezone.utc).isoformat()
        if last_event
        else None
    )
    exchange_status = last_event.get("status") if last_event else None
    return (
        close_quantity,
        close_price,
        sum(pnl_values) if pnl_values else None,
        sum(fee_values) if fee_values else None,
        (closed_at, exchange_status),
    )


def _finite_float(value, name):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"Invalid {name}: {value!r}")
    return result


def sync_execution_trades(client):
    """Reconcile only bot-submitted orders with the account's active/closed positions."""
    if client.base_url == DEMO_BASE_URL:
        environment = "demo"
    elif client.base_url == DEFAULT_BASE_URL:
        environment = "live"
    else:
        return 0

    pending = storage.get_execution_orders(
        statuses=("submitting", "unknown", "accepted", "filled", "active", "reconcile"),
        environment=environment,
    )
    tracked = [order for order in pending if order.get("order_id") or order.get("position_id")]
    if not tracked:
        return 0

    positions = _records(client.trading_positions(), "positions")
    positions_by_order = {
        str(position["orderId"]): position
        for position in positions
        if isinstance(position, dict) and position.get("orderId") is not None
    }
    positions_by_id = {
        str(position["id"]): position
        for position in positions
        if isinstance(position, dict) and position.get("id") is not None
    }
    now = datetime.now(timezone.utc).isoformat()
    updated = 0
    active_ids = set()

    for order in tracked:
        exchange_position = None
        if order.get("position_id"):
            exchange_position = positions_by_id.get(str(order["position_id"]))
        if exchange_position is None and order.get("order_id"):
            exchange_position = positions_by_order.get(str(order["order_id"]))
        if exchange_position is None:
            continue

        quantity = exchange_position.get("openQuantity")
        if quantity is None:
            raise RuntimeError("Active position response is missing openQuantity")
        if _finite_float(quantity, "open position quantity") <= 0:
            continue
        position_id = exchange_position.get("id") or order.get("position_id")
        if position_id is None:
            raise RuntimeError("Active position response is missing position id")
        active_ids.add(str(position_id))
        order["position_id"] = str(position_id)
        updates = {
            "updated_at": now,
            "last_synced_at": now,
            "position_id": str(position_id),
            "status": "active",
            "stop_loss": (
                exchange_position["stopLoss"]
                if exchange_position.get("stopLoss") is not None
                else order.get("stop_loss")
            ),
            "take_profit": (
                exchange_position["takeProfit"]
                if exchange_position.get("takeProfit") is not None
                else order.get("take_profit")
            ),
            "executed_quantity": abs(_finite_float(quantity, "open position quantity")),
            "actual_entry_price": exchange_position.get("openPrice"),
            "exchange_status": exchange_position.get("state"),
            "error": None,
        }
        storage.update_execution_order(order["signal_id"], **updates)
        updated += 1

    history_by_symbol = {}
    with_position_ids = [order for order in tracked if order.get("position_id")]
    for symbol in sorted({order["symbol"] for order in with_position_ids}):
        symbol_orders = [order for order in with_position_ids if order["symbol"] == symbol]
        start_time = min(_created_time_ms(order["created_at"]) for order in symbol_orders)
        history = _records(
            client.trading_positions_history(
                symbol=symbol,
                start_time=start_time,
                limit=1000,
            ),
            "history",
        )
        for record in history:
            if not isinstance(record, dict) or record.get("positionId") is None:
                continue
            history_by_symbol.setdefault((symbol, str(record["positionId"])), []).append(record)

    for order in tracked:
        position_id = order.get("position_id")
        if not position_id or str(position_id) in active_ids:
            continue
        closes = history_by_symbol.get((order["symbol"], str(position_id)))
        if not closes:
            if order["status"] == "active":
                storage.update_execution_order(
                    order["signal_id"],
                    updated_at=now,
                    last_synced_at=now,
                    status="reconcile",
                    exchange_status="POSITION_NOT_FOUND",
                )
                updated += 1
            continue
        quantity, close_price, realized_pnl, fees, close_details = _history_values(closes)
        closed_at, exchange_status = close_details
        storage.update_execution_order(
            order["signal_id"],
            updated_at=now,
            last_synced_at=now,
            status="closed",
            executed_quantity=quantity,
            close_price=close_price,
            realized_pnl_usd=realized_pnl,
            fees_usd=fees,
            closed_at=closed_at,
            exchange_status=exchange_status,
            error=None,
        )
        updated += 1

    return updated
