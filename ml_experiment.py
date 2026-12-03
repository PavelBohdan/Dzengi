"""Chronological, non-overlapping ML experiment for bullish outcomes."""

import argparse
import json
from contextlib import closing

import numpy as np
import pandas as pd

import storage

FEATURE_COLUMNS = [
    "bearish_score",
    "bullish_score",
    "f_trend",
    "f_momentum",
    "f_volume",
    "f_structure",
    "f_orderbook",
    "f_volatility",
    "f_bull_trend",
    "f_bull_momentum",
    "f_bull_volume",
    "f_bull_structure",
    "f_bull_orderbook",
    "f_bull_volatility",
    "rsi",
    "atr_ratio",
    "volume_ratio",
    "book_imbalance",
    "change_24h",
]


def build_dataset(horizon_bars=16, min_edge_pct=0.0):
    if horizon_bars < 1:
        raise ValueError("horizon_bars must be positive")

    storage.init_db()
    with closing(storage.connect()) as conn:
        snapshots = pd.read_sql_query(
            "SELECT * FROM analysis_snapshots "
            "WHERE candle_time IS NOT NULL AND price IS NOT NULL "
            "ORDER BY symbol, interval, candle_time, created_at",
            conn,
        )
        klines = pd.read_sql_query(
            "SELECT symbol, interval, open_time, open, close FROM klines "
            "ORDER BY symbol, interval, open_time",
            conn,
        )

    if snapshots.empty or klines.empty:
        return pd.DataFrame(columns=[
            "symbol", "interval", "candle_time", "label_end_time", "label",
            *FEATURE_COLUMNS,
        ])

    snapshots = snapshots.drop_duplicates(
        ["symbol", "interval", "candle_time"], keep="last"
    )
    grouped_candles = {
        key: frame.reset_index(drop=True)
        for key, frame in klines.groupby(["symbol", "interval"], sort=False)
    }

    samples = []
    for (symbol, interval), snapshot_group in snapshots.groupby(
        ["symbol", "interval"], sort=False
    ):
        candles = grouped_candles.get((symbol, interval))
        if candles is None:
            continue
        indices = {
            int(open_time): index
            for index, open_time in enumerate(candles["open_time"])
        }
        last_used_index = -1
        for _, snapshot in snapshot_group.sort_values("candle_time").iterrows():
            candle_index = indices.get(int(snapshot["candle_time"]))
            if candle_index is None or candle_index <= last_used_index:
                continue
            exit_index = candle_index + horizon_bars
            if exit_index >= len(candles):
                continue

            entry = float(candles.iloc[candle_index + 1]["open"])
            exit_price = float(candles.iloc[exit_index]["close"])
            if entry <= 0:
                continue
            future_return_pct = (exit_price / entry - 1) * 100
            sample = {
                "symbol": symbol,
                "interval": interval,
                "candle_time": int(snapshot["candle_time"]),
                "label_end_time": int(candles.iloc[exit_index]["open_time"]),
                "label": int(future_return_pct > min_edge_pct),
            }
            sample.update({
                column: (
                    float(snapshot[column])
                    if column in snapshot and pd.notna(snapshot[column])
                    else 0.0
                )
                for column in FEATURE_COLUMNS
            })
            samples.append(sample)
            last_used_index = exit_index

    return pd.DataFrame(samples)


def fit_logistic_regression(features, labels, learning_rate=0.1, l2=0.01, iterations=2000):
    features = np.asarray(features, dtype=float)
    labels = np.asarray(labels, dtype=float)
    if features.ndim != 2 or len(features) != len(labels) or len(labels) < 2:
        raise ValueError("Training data must contain at least two aligned rows")
    if len(np.unique(labels)) < 2:
        raise ValueError("Training data must contain both outcome classes")

    means = features.mean(axis=0)
    scales = features.std(axis=0)
    scales[scales == 0] = 1.0
    normalized = (features - means) / scales
    weights = np.zeros(normalized.shape[1], dtype=float)
    bias = 0.0

    for _ in range(iterations):
        logits = np.clip(normalized @ weights + bias, -30, 30)
        probabilities = 1 / (1 + np.exp(-logits))
        errors = probabilities - labels
        weights -= learning_rate * (
            normalized.T @ errors / len(labels) + l2 * weights
        )
        bias -= learning_rate * errors.mean()

    return means, scales, weights, bias


def predict_probabilities(model, features):
    means, scales, weights, bias = model
    normalized = (np.asarray(features, dtype=float) - means) / scales
    logits = np.clip(normalized @ weights + bias, -30, 30)
    return 1 / (1 + np.exp(-logits))


def walk_forward_report(dataset, min_train_samples=100, min_test_samples=30):
    if dataset.empty:
        return {"status": "insufficient_data", "samples": 0}

    dataset = dataset.sort_values(["candle_time", "symbol"]).reset_index(drop=True)
    split_index = int(len(dataset) * 0.8)
    if split_index == 0 or split_index == len(dataset):
        return {"status": "insufficient_data", "samples": len(dataset)}
    split_time = int(dataset.iloc[split_index]["candle_time"])
    train = dataset[dataset["label_end_time"] < split_time]
    test = dataset[dataset["candle_time"] >= split_time]

    if len(train) < min_train_samples or len(test) < min_test_samples:
        return {
            "status": "insufficient_data",
            "samples": len(dataset),
            "train_samples": len(train),
            "test_samples": len(test),
            "required_train_samples": min_train_samples,
            "required_test_samples": min_test_samples,
        }
    if train["label"].nunique() < 2:
        return {
            "status": "insufficient_classes",
            "samples": len(dataset),
            "train_samples": len(train),
            "test_samples": len(test),
        }

    model = fit_logistic_regression(
        train[FEATURE_COLUMNS].to_numpy(),
        train["label"].to_numpy(),
    )
    probabilities = predict_probabilities(model, test[FEATURE_COLUMNS].to_numpy())
    labels = test["label"].to_numpy(dtype=float)
    baseline_probability = float(train["label"].mean())
    clipped = np.clip(probabilities, 1e-12, 1 - 1e-12)
    baseline_clipped = np.clip(baseline_probability, 1e-12, 1 - 1e-12)

    return {
        "status": "evaluated",
        "samples": len(dataset),
        "train_samples": len(train),
        "test_samples": len(test),
        "positive_rate_pct": round(float(labels.mean()) * 100, 2),
        "accuracy_pct": round(float(((probabilities >= 0.5) == labels).mean()) * 100, 2),
        "brier_score": round(float(np.mean((probabilities - labels) ** 2)), 5),
        "baseline_brier_score": round(float(np.mean((baseline_probability - labels) ** 2)), 5),
        "log_loss": round(
            float(-np.mean(labels * np.log(clipped) + (1 - labels) * np.log(1 - clipped))),
            5,
        ),
        "baseline_log_loss": round(
            float(-np.mean(
                labels * np.log(baseline_clipped)
                + (1 - labels) * np.log(1 - baseline_clipped)
            )),
            5,
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--horizon-bars", type=int, default=16)
    parser.add_argument("--min-edge-pct", type=float, default=0.0)
    parser.add_argument("--min-train-samples", type=int, default=100)
    parser.add_argument("--min-test-samples", type=int, default=30)
    args = parser.parse_args()

    dataset = build_dataset(args.horizon_bars, args.min_edge_pct)
    report = walk_forward_report(
        dataset,
        min_train_samples=args.min_train_samples,
        min_test_samples=args.min_test_samples,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
