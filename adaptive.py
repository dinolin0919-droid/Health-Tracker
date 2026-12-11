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
    for _ in range(40):
        mid = (lo + hi) / 2
        if f(mid) < target: lo = mid
        else: hi = mid
    return (lo + hi) / 2

def plan_for_goal(um, username, target_kg, days, exercise=0.0):
    if days < 7:
        raise ValueError("期限至少要 1 週")
    if target_kg <= 0 or exercise < 0:
        raise ValueError("輸入數值不合理")

    rows = dp.build_dataset(um, username)
    body = pm.body_of(um, username)
    w0 = next((r["weight_smooth"] for r in reversed(rows)
               if r["weight_smooth"] is not None), um.latest_weight(username))
    if body.age < 18:
        raise ValueError("未滿 18 歲不適用這個體重規劃模型")
    if target_kg < w0 and target_kg / (body.height_cm / 100)**2 < 18.5:
        raise ValueError("目標體重過低（BMI < 18.5），不提供這個減重計畫")
    weekly = (target_kg - w0) / days * 7
    if weekly < -w0 * 0.01:                     # 每週減重超過體重 1%：拒絕，並建議要幾週
        safe_weeks = math.ceil((w0 - target_kg) / (w0 * 0.01))
        safe_end = date.today() + timedelta(days=safe_weeks * 7)
        raise ValueError(f"預計每週減重超過起始體重的 1%。建議把期限拉長到 {safe_weeks} 週以上"
                         f"（{safe_end:%m/%d} 之後），或調整目標。")
    weights, info = current_weights(um, username)

    def series(ei, ex=exercise):                # 每天吃 ei、運動 ex，三模型加權後的體重變化
        runs = pm.predict_all(w0, [ei]*days, [ex]*days, body)
        return [sum(runs[m][i]*weights[m] for m in MODELS) for i in range(days + 1)]

    def end_weight(ei):
        return series(ei)[-1]

    floor = 1500 if body.sex == "男" else 1200  # 攝取下限，專題的防呆，不是臨床建議
    intake = _solve(end_weight, target_kg, lo=floor)
    maintenance = _solve(end_weight, w0)
    k = next((r["intake_factor"] for r in reversed(rows) if r["intake_factor"]), None)
    avg_ei, avg_ex = pm.recent_averages(rows)  # 最近 14 天的吃法，用來畫「照現在的吃法」

    warnings, safe_days = [], None
    if intake < body.rmr(w0):
        warnings.append("建議攝取低於靜止代謝，請注意營養是否足夠。")
    if weekly > 0.5:
        warnings.append("每週預計增重超過 0.5 kg，建議放慢速度。")
        safe_days = math.ceil((target_kg - w0) / 0.5 * 7)

    start = date.today()
    return {"w0": w0, "target": target_kg, "days": days, "exercise": exercise, "intake": intake,
            "maintenance": maintenance, "deficit": maintenance-intake,
            "factor": k, "recorded": intake/k if k else intake,
            "weekly": weekly, "warnings": warnings, "safe_days": safe_days, "floor": floor,
            "plan_series": series(intake), "current_intake": avg_ei, "current_exercise": avg_ex,
            "current_series": series(avg_ei, avg_ex) if avg_ei is not None else None,
            "weights": weights, "weights_info": info,
            "start": start.isoformat(), "end": (start+timedelta(days=days)).isoformat(),
            "dates": [(start + timedelta(days=i)).isoformat() for i in range(days + 1)]}
