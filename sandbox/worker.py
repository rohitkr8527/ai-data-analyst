"""Entrypoint inside the disposable worker image."""
import json
import sys
from decimal import Decimal, localcontext

import pandas as pd


def number(value):
    n = Decimal(str(value))
    if not n.is_finite():
        raise ValueError("Numeric, finite values required.")
    return n


def compare(frame, previous, current, group=None, baseline=None):
    """Compare aligned additive metrics and reconcile both periods to a separate baseline."""
    if previous == current or frame.empty:
        raise ValueError("Supply distinct period columns and at least one observation.")
    if group is None and len(frame) != 1 or group and frame[group].duplicated().any():
        raise ValueError("Supply one row per group or one totals row.")
    if baseline is not None and (group is None or len(baseline) != 1):
        raise ValueError("Use a one-row independent baseline for grouped contributions.")

    with localcontext() as ctx:
        ctx.prec = 80
        rows = []
        before_sum = after_sum = Decimal(0)
        columns = ["Group", "Previous", "Current", "Change", "Change (%)"]
        if baseline is not None:
            before_total = number(baseline.iloc[0][previous])
            after_total = number(baseline.iloc[0][current])
            net = after_total - before_total
            columns.append("Share of net change (%)")
        for record in frame.to_dict("records"):
            before, after = number(record[previous]), number(record[current])
            before_sum += before
            after_sum += after
            delta = after - before
            row = [record[group] if group else "Total", str(before), str(after), str(delta),
                   str(round(100 * delta / abs(before), 2)) if before else None]
            if baseline is not None:
                row.append(str(round(100 * delta / net, 2)) if net else None)
            rows.append(row)
        if baseline is not None:
            rows.sort(key=lambda row: abs(Decimal(row[3])), reverse=True)
            b, a = before_total - before_sum, after_total - after_sum
            rows.append(["Unexplained change", str(b), str(a), str(a - b), None, None])
    return pd.DataFrame(rows, columns=columns)


def period_data(frame, period_column, baseline, comparison):
    if baseline == comparison:
        raise ValueError("Select distinct baseline and comparison periods.")
    labels = frame[period_column].astype(str)
    previous, current = frame[labels == baseline], frame[labels == comparison]
    if previous.empty or current.empty:
        raise ValueError("Both requested periods must be present in the dataset.")
    return previous, current


def compare_periods(frame, period_column, baseline, comparison, metric_column):
    previous, current = period_data(frame, period_column, baseline, comparison)
    before = sum(map(number, previous[metric_column]), Decimal(0))
    after = sum(map(number, current[metric_column]), Decimal(0))
    change = after - before
    percent = str(round(change / abs(before) * 100, 2)) if before else None
    return pd.DataFrame([[baseline, comparison, str(before), str(after), str(change), percent]],
                        columns=["Baseline period", "Comparison period", "Previous", "Current",
                                 "Change", "Change (%)"])


def decompose_revenue(frame, period_column, baseline, comparison, metric_column, product_column, units_column):
    previous, current = period_data(frame, period_column, baseline, comparison)

    def products(rows):
        if rows[product_column].isna().any() or rows[product_column].duplicated().any():
            raise ValueError("Supply one row per product and period with a product identifier.")
        values = {product: (number(units), number(revenue))
                  for product, units, revenue in rows[[product_column, units_column, metric_column]]
                  .itertuples(index=False, name=None)}
        if any(units < 0 for units, _ in values.values()):
            raise ValueError("Revenue decomposition requires nonnegative quantities.")
        return values

    before, after = products(previous), products(current)
    total_before = sum(u for u, _ in before.values())
    total_after = sum(u for u, _ in after.values())
    if not total_before or not total_after:
        raise ValueError("Both periods need positive total units to measure product mix.")
    revenue_before = sum(r for _, r in before.values())
    revenue_after = sum(r for _, r in after.values())
    volume = mix = price = Decimal(0)
    for product, (prior_units, prior_revenue) in before.items():
        current_units, current_revenue = after.get(product, (0, 0))
        if not prior_units or not current_units:
            continue  # Products without prices in both periods contribute to residual.
        prior_price = prior_revenue / prior_units
        at_current_volume = total_after * prior_units / total_before
        volume += (at_current_volume - prior_units) * prior_price
        mix += (current_units - at_current_volume) * prior_price
        price += current_revenue - current_units * prior_price
    change = revenue_after - revenue_before
    residual = change - volume - mix - price
    values = [revenue_before, revenue_after, change, volume, mix, price, residual]

    def fmt(value):
        rounded = round(value, 2)
        return "0" if rounded == 0 else format(rounded.normalize(), "f")

    return pd.DataFrame([[baseline, comparison, *(fmt(v) for v in values)]],
                        columns=["Baseline period", "Comparison period", "Previous", "Current", "Change",
                                 "Volume effect", "Mix effect", "Price effect", "Residual"])


def main():
    request = json.load(sys.stdin)
    frames = {key: pd.DataFrame(**table) for key, table in request["datasets"].items()}
    with localcontext() as context:
        context.prec = 80
        if "calculation" in request:
            calculations = {"Period comparison": compare_periods, "Revenue decomposition": decompose_revenue}
            arguments = request["arguments"]
            frame = frames[arguments.pop("dataset")]
            result = calculations[request["calculation"]](frame, **arguments)
        else:
            scope = {"pd": pd, "datasets": frames, "compare": compare}
            exec(request["code"], scope)
            result = scope["result"]
    if not isinstance(result, pd.DataFrame) or result.shape[0] > 200 or result.shape[1] > 24:
        raise ValueError("Return a DataFrame of at most 200 rows and 24 columns.")
    table = json.loads(result.to_json(orient="split", index=False, double_precision=15))
    print(json.dumps({"columns": table["columns"], "rows": table["data"]}, allow_nan=False))


if __name__ == "__main__":
    main()
