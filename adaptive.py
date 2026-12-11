"""D｜Adaptive learning
三模型回測、Inverse MSE 加權、評估與目標規劃。
"""

import math
from datetime import date, timedelta

import data_processing as dp
import prediction_models as pm

MODELS = list(pm.MODELS)
METHODS = {"equal": "平均分配", "inverse_mse": "誤差倒數加權"}
HORIZON = 14
WINDOW = 21
MIN_BACKTESTS = 7
MIN_COVERAGE = 0.7
# 1. 歷史回測（已知期間內的攝取與運動，屬條件式回溯預測）
def backtest(rows, body, horizon=HORIZON):
    if horizon < 1: raise ValueError("回測天數至少 1 天")
    by_date = {r["date"]: r for r in rows}
    records = []
    today = date.today().isoformat()
    for r in sorted(rows, key=lambda r: r["date"]):
        start = date.fromisoformat(r["date"])
        target = (start + timedelta(days=horizon)).isoformat()
        end = by_date.get(target)
        if target > today or r["weight_smooth"] is None or not end or end["weight_smooth"] is None:
            continue
        days = [by_date.get((start + timedelta(days=i)).isoformat(), {}) for i in range(horizon)]
        known = [d["intake_corrected"] for d in days
                 if d.get("usable") and d.get("intake_corrected") is not None]
        if len(known) < horizon * MIN_COVERAGE:
            continue
        avg = sum(known) / len(known)
        intakes = [d["intake_corrected"]
                   if d.get("usable") and d.get("intake_corrected") is not None
                   else avg for d in days]
        exercises = [d.get("exercise_kcal") or 0 for d in days]
        preds = {m: pm.MODELS[m](r["weight_smooth"], intakes, exercises, body)[-1] for m in MODELS}
        actual = end["weight_smooth"]
        records.append({"origin": r["date"], "target": target,
                        "w0": r["weight_smooth"], "actual": actual,
                        "preds": preds, "errors": {m: preds[m] - actual for m in MODELS}})
    return records
# 2. Inverse MSE 權重：只使用目標日已到的回測
def weights_at(records, day, method="inverse_mse"):
    if method not in METHODS: raise ValueError(f"不支援的加權方法：{method}")
    known = [r for r in records if r["target"] <= day][-WINDOW:]
    if method == "equal" or len(known) < MIN_BACKTESTS:
        return {m: 1 / len(MODELS) for m in MODELS}
    mse = {m: sum(r["errors"][m] ** 2 for r in known) / len(known) for m in MODELS}
    inverse = {m: 1 / max(mse[m], 0.0001) for m in MODELS}
    total = sum(inverse.values())
    return {m: inverse[m] / total for m in MODELS}

def current_weights(um, username, method="inverse_mse", horizon=HORIZON):
    rows = dp.build_dataset(um, username)
    records = backtest(rows, pm.body_of(um, username), horizon)
    n = min(WINDOW, len(records))
    used = n if method == "inverse_mse" and n >= MIN_BACKTESTS else 0
    return weights_at(records, date.today().isoformat(), method), {
        "method": "inverse_mse" if used else "equal", "based_on": used,
        "horizon": horizon, "bias": 0.0
    }

def combine(preds, weights):
    return sum(preds[m] * weights[m] for m in MODELS)

# 3. 未來體重預測（保留原 app 的回傳欄位）
def weighted_forecast(um, username, days=84, method="inverse_mse", intake=None, exercise=None):
    fc = pm.forecast(um, username, days=days, intake=intake, exercise=exercise)
    weights, info = current_weights(um, username, method)
    fc["weighted"] = [sum(fc[m][i] * weights[m] for m in MODELS) for i in range(days + 1)]
    fc["weights"], fc["weights_info"] = weights, info
    return fc

# 4. 準確度評估：單一模型、平均分配、Inverse MSE
def _metrics(errors):
    n = len(errors)
    if not n: return {"n": 0, "mae": None, "rmse": None, "bias": None}
    return {"n": n, "mae": sum(abs(e) for e in errors) / n,
            "rmse": math.sqrt(sum(e ** 2 for e in errors) / n),
            "bias": sum(errors) / n}

def evaluate(um, username, horizon=HORIZON, warmup=MIN_BACKTESTS):
    records = backtest(dp.build_dataset(um, username), pm.body_of(um, username), horizon)
    history = []
    for r in records:
        # 評估起始日，只能用當時已揭曉的歷史誤差
        n = sum(x["target"] <= r["origin"] for x in records)
        weights = {k: weights_at(records, r["origin"], k) for k in METHODS}
        history.append({**r, "weights": weights,
                        "combined": {k: combine(r["preds"], w) for k, w in weights.items()},
                        "warmed_up": n >= max(warmup, MIN_BACKTESTS)})
    ev = [h for h in history if h["warmed_up"]]
    res = {"horizon": horizon, "records": len(records), "evaluated": len(ev), "history": history,
           "models": {m: _metrics([h["preds"][m] - h["actual"] for h in ev]) for m in MODELS},
           "methods": {k: _metrics([h["combined"][k] - h["actual"] for h in ev]) for k in METHODS}}
    return res

# 5. 目標規劃：二分法
def _solve(f, target, lo=0.0, hi=9000.0):
    if not f(lo) - 1e-8 <= target <= f(hi) + 1e-8:
        raise ValueError("請調整目標體重或延長期限")
    for _ in range(20):
        mid = (lo + hi) / 2
        if f(mid) < target: lo = mid
        else: hi = mid
    return (lo + hi) / 2

def plan_for_goal(um, username, target_kg, days, exercise=0):
    if days <= 0 or target_kg <= 0 or exercise < 0:
        raise ValueError("輸入數值不合理")
    rows = dp.build_dataset(um, username)
    body = pm.body_of(um, username)
    w0 = next((r["weight_smooth"] for r in reversed(rows)
               if r["weight_smooth"] is not None), um.latest_weight(username))
    if body.age < 18 or (target_kg < w0 and target_kg / (body.height_cm / 100)**2 < 18.5):
        raise ValueError("不適用的年齡或目標體重")
    weights, _ = current_weights(um, username)

    def end_weight(ei):
        runs = pm.predict_all(w0, [ei]*days, [exercise]*days, body)
        return sum(runs[m][-1]*weights[m] for m in MODELS)

    intake = _solve(end_weight, target_kg, lo=1500 if body.sex == "男" else 1200)
    return {"intake": intake, "weekly": (target_kg-w0)/days*7}