# B：資料處理精簡版（由其他模組呼叫，無獨立選單）
import csv
import itertools
import os
from datetime import date, timedelta
from statistics import median

from user_management import MEAL_LEVELS, MEAL_NAMES, DailyRecord

FOOD_TABLE = {
    "白飯": (280, "1 碗 200g"), "糙米飯": (260, "1 碗 200g"), "滷肉飯": (400, "小碗"),
    "炒飯": (700, "1 盤"), "炒麵": (650, "1 盤"), "陽春麵": (350, "1 碗"),
    "牛肉麵": (650, "1 碗"), "水餃": (50, "1 顆"), "鍋貼": (60, "1 顆"),
    "吐司": (140, "1 片"), "饅頭": (280, "1 個"), "地瓜": (180, "1 條 200g"),
    "泡麵": (450, "1 包"),
    "雞腿便當": (850, "1 個"), "排骨便當": (900, "1 個"), "鯖魚便當": (750, "1 個"),
    "蛋餅": (250, "1 份"), "飯糰": (450, "1 個"), "御飯糰": (200, "1 個"),
    "燒餅油條": (500, "1 套"), "蔥油餅": (400, "1 片"), "雞排": (650, "1 片"),
    "鹽酥雞": (600, "1 份"), "臭豆腐": (500, "1 份"), "火鍋": (900, "1 套"),
    "雞蛋": (75, "1 顆"), "茶葉蛋": (75, "1 顆"), "雞胸肉": (165, "100g"),
    "鮭魚": (200, "100g"), "豆腐": (90, "100g"), "牛排": (450, "200g"),
    "青菜": (80, "1 份 炒/燙"), "沙拉": (250, "1 份 含醬"), "香蕉": (100, "1 根"),
    "蘋果": (120, "1 顆"), "芭樂": (110, "1 顆"), "堅果": (180, "1 小把 30g"),
    "珍珠奶茶": (650, "700ml 全糖"), "珍珠奶茶半糖": (500, "700ml"), "無糖豆漿": (170, "500ml"),
    "含糖豆漿": (260, "500ml"), "鮮奶": (150, "240ml"), "拿鐵": (200, "中杯"),
    "美式咖啡": (10, "1 杯"), "可樂": (140, "330ml"), "啤酒": (140, "330ml"),
}

EXERCISE_MET = {
    "散步": 3.0, "快走": 4.3, "慢跑": 8.3, "跑步": 9.8, "騎腳踏車": 6.0,
    "飛輪": 8.5, "游泳": 6.0, "重訓": 5.0, "HIIT": 8.0, "有氧舞蹈": 7.3,
    "瑜伽": 2.5, "跳繩": 11.8, "爬樓梯": 8.0, "登山": 6.0, "羽球": 5.5,
    "桌球": 4.0, "籃球": 6.5, "家事": 3.3,
}

MEAL_SHARE = {"早餐": 0.25, "午餐": 0.35, "晚餐": 0.30, "點心": 0.10}
MEAL_MULT = {"沒吃": 0.0, "少": 0.7, "普通": 1.0, "多": 1.35, "大餐": 1.8}
assert set(MEAL_SHARE) == set(MEAL_NAMES) and set(MEAL_MULT) == set(MEAL_LEVELS)

CALIB_WINDOW = 28          # 體重校正用過去幾天
KCAL_PER_KG = 7700

COLUMNS = {
    "date": "日期",
    "weight_kg": "當天量的體重（沒量是 None）",
    "weight_clean": "體重，異常值已移除",
    "weight_smooth": "近 7 天體重平均（減少水分波動），C、D 建議用這個",
    "intake_kcal": "記錄的攝取熱量（食物清單＋快速記錄）",
    "intake_method": "記錄方式：foods（食物清單）/ meals（快速記錄）/ mixed / manual（直接填總數）",
    "intake_factor": "校正係數：用過去 28 天體重算出，記錄的攝取要乘上多少才對得上體重（資料不夠是 None）",
    "intake_corrected": "校正後的攝取 = intake_kcal × intake_factor（沒有係數就等於 intake_kcal），C、D 建議用這個",
    "exercise_kcal": "運動消耗（已扣除靜止時本來的消耗）",
    "steps": "步數（健康 app）",
    "active_kcal": "活動熱量（健康 app）",
    "basal_kcal": "靜態熱量（健康 app）",
    "bmr_formula": "基礎代謝，Mifflin-St Jeor 公式",
    "tdee_formula": "每日總消耗 = BMR × 活動係數 + 運動",
    "tdee_phone": "每日總消耗 = 靜態 + 活動熱量（手機估計，資料完整才有）",
    "balance_kcal": "攝取 − 每日總消耗（公式），負數 = 赤字",
    "flags": "資料問題，用「;」分隔",
    "usable": "能不能給模型用（有攝取熱量、而且沒有嚴重問題）",
}

FLAG_TEXT = {
    "today_partial": "今天還沒過完",
    "phone_incomplete": "手機紀錄不完整（靜態熱量太低）",
    "no_intake": "沒有飲食紀錄",
    "intake_implausible": "攝取熱量不合理（<500 或 >6000）",
    "weight_outlier": "體重跟前後幾天差太多",
    "unknown_food": "有不在熱量表裡的食物",
}
BLOCKING = {"today_partial", "no_intake", "intake_implausible"}   # 有這些就不給模型用

def load_tables(um):
    """內建熱量表＋大家自訂的食物、運動"""
    foods, mets = dict(FOOD_TABLE), dict(EXERCISE_MET)
    foods.update({k: tuple(v) for k, v in (um.storage.get("custom:foods") or {}).items()})
    mets.update({k: float(v) for k, v in (um.storage.get("custom:exercises") or {}).items()})
    return foods, mets

def add_custom_food(um, name, kcal, unit="1 份"):
    name = name.strip()
    if not name or len(name) > 30:
        raise ValueError("名稱要 1～30 個字")
    data = um.storage.get("custom:foods") or {}
    data[name] = [float(kcal), unit]
    um.storage.put("custom:foods", data)

# 飲食與運動熱量計算
def intake_from_foods(foods, table):
    total, unknown = 0.0, []
    for k, servings in foods.items():
        if k in table:
            total += table[k][0] * servings
        else:
            unknown.append(k)
    return total, unknown

def meal_kcal(meals, base_tdee):
    total = 0
    for meal, level in meals.items():
        total += base_tdee * MEAL_SHARE[meal] * MEAL_MULT[level]
    return total

def suggest_meals(target_kcal, base):
    """組出最接近 target_kcal 的三餐份量。偏好：正餐不要沒吃、少用大餐、點心別吃多、三餐份量一致"""
    def score(meals):
        mains = [lv for m, lv in meals.items() if m != "點心"]
        return (abs(meal_kcal(meals, base) - target_kcal) + 150 * mains.count("沒吃")
                + 60 * list(meals.values()).count("大餐") + 80 * (meals["點心"] in ("多", "大餐"))
                + 20 * len(set(mains)))
    options = [dict(zip(MEAL_NAMES, c)) for c in itertools.product(MEAL_LEVELS, repeat=len(MEAL_NAMES))]
    best = min(options, key=score)
    return best, meal_kcal(best, base)

def top_foods(um, username, days=14, n=5):
    """最近 days 天熱量最高的食物：[(名稱, 總大卡, 每份大卡)]"""
    table = load_tables(um)[0]
    total = {}
    for r in um.get_records(username, start=(date.today() - timedelta(days=days)).isoformat()):
        for f, q in r.foods.items():
            if f in table:
                total[f] = total.get(f, 0) + table[f][0] * q
    ranked = sorted(total.items(), key=lambda x: -x[1])[:n]
    return [(f, kcal, table[f][0]) for f, kcal in ranked]

def base_tdee(um, username, day):
    p = um.get_profile(username)
    return bmr_mifflin(p.sex, weight_on(um, username, day), p.height_cm,
                       _age_on(p.birth_date, day)) * p.activity_factor

def exercise_kcal(met, weight_kg, minutes):
    return max(0.0, (met - 1) * weight_kg * minutes / 60)

def exercise_from_dict(exercises, weight_kg, mets):
    total, unknown = 0.0, []
    for k, minutes in exercises.items():
        if k in mets:
            total += exercise_kcal(mets[k], weight_kg, minutes)
        else:
            unknown.append(k)
    return total, unknown

def bmr_mifflin(sex, weight_kg, height_cm, age):
    bmr = 10 * weight_kg + 6.25 * height_cm - 5 * age
    if sex == "男":
        return bmr + 5
    return bmr - 161

def weight_on(um, username, day):
    weight = um.get_profile(username).initial_weight_kg
    for d, w in um.weight_history(username):
        if d <= day:
            weight = w
    return weight

# 更新每日紀錄
def update_day(um, username, day, *, add_foods=None, add_exercises=None, set_meals=None, remove=None):
    rec = um.get_record(username, day) or DailyRecord(day)
    for k, v in (add_foods or {}).items():
        rec.foods[k] = round(rec.foods.get(k, 0) + float(v), 2)
    for k, v in (add_exercises or {}).items():
        rec.exercises[k] = round(rec.exercises.get(k, 0) + float(v), 1)
    rec.meals.update(set_meals or {})
    if remove:
        had_food, had_ex = bool(rec.foods or rec.meals), bool(rec.exercises)
        for k in remove:
            rec.foods.pop(k, None)
            rec.exercises.pop(k, None)
            rec.meals.pop(k, None)
        if had_food and not (rec.foods or rec.meals):   # 最後一項也刪掉了，熱量歸零
            rec.intake_kcal = None
        if had_ex and not rec.exercises:
            rec.exercise_kcal = None
    rec = recalc(um, username, rec)
    return um.save_record(username, rec, merge=False)

def recalc(um, username, rec):
    foods_t, mets = load_tables(um)
    if rec.foods or rec.meals:
        total = intake_from_foods(rec.foods, foods_t)[0]
        if rec.meals:
            total += meal_kcal(rec.meals, base_tdee(um, username, rec.date))
        rec.intake_kcal = round(total)
    if rec.exercises:
        w = rec.weight_kg or weight_on(um, username, rec.date)
        rec.exercise_kcal = round(exercise_from_dict(rec.exercises, w, mets)[0])
    return rec

def recalc_all(um, username):
    """個人資料改過後，把有明細的日子重算，回傳改了幾天"""
    changed = 0
    for r in um.get_records(username):
        before = (r.intake_kcal, r.exercise_kcal)
        if r.foods or r.exercises or r.meals:
            recalc(um, username, r)
            if (r.intake_kcal, r.exercise_kcal) != before:
                um.save_record(username, r, merge=False)
                changed += 1
    return changed

def copy_day(um, username, to_day):
    """「跟上次一樣」：複製 to_day 之前最近一天的飲食（不含運動）"""
    prev = [r for r in um.get_records(username, end=_shift(to_day, -1)) if r.foods or r.meals]
    if not prev:
        raise ValueError("之前沒有可以複製的飲食紀錄")
    src = prev[-1]
    rec = um.get_record(username, to_day) or DailyRecord(to_day)
    rec.foods, rec.meals = dict(src.foods), dict(src.meals)
    rec = recalc(um, username, rec)
    rec.note = (rec.note + f" 飲食同 {src.date}").strip()
    return um.save_record(username, rec, merge=False)

def _shift(day, n):
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()

# 整理每日資料、排除異常值
def build_dataset(um, username, start=None, end=None):
    prof = um.get_profile(username)
    foods_t, _ = load_tables(um)
    recs = um.get_records(username)          # 全部讀，算移動平均和中位數時需要前後資料
    today = date.today().isoformat()

    basals = [r.basal_kcal for r in recs if r.basal_kcal and r.date < today]
    basal_med = median(basals) if basals else None

    weights = [(r.date, r.weight_kg) for r in recs if r.weight_kg is not None]
    outliers = set()
    for d, w in weights:
        near = [w2 for d2, w2 in weights if d2 != d and abs(_days(d2, d)) <= 3]
        if near and abs(w - median(near)) > 2.0:
            outliers.add(d)
    clean_w = [(d, w) for d, w in weights if d not in outliers]

    rows, last_w = [], prof.initial_weight_kg
    for r in recs:
        flags = []
        if r.date == today:
            flags.append("today_partial")
        if basal_med and r.basal_kcal is not None and r.basal_kcal < 0.6 * basal_med:
            flags.append("phone_incomplete")
        if r.intake_kcal is None:
            flags.append("no_intake")
        elif not 500 <= r.intake_kcal <= 6000:
            flags.append("intake_implausible")
        if r.date in outliers:
            flags.append("weight_outlier")
        if r.foods and intake_from_foods(r.foods, foods_t)[1]:
            flags.append("unknown_food")

        w_clean = None if r.date in outliers else r.weight_kg
        if w_clean is not None:
            last_w = w_clean
        week = [w for d, w in clean_w if 0 <= _days(r.date, d) <= 6]
        bmr = bmr_mifflin(prof.sex, last_w, prof.height_cm, _age_on(prof.birth_date, r.date))
        ex = r.exercise_kcal or 0
        tdee_f = bmr * prof.activity_factor + ex
        phone_ok = (r.basal_kcal is not None and r.active_kcal is not None
                    and not {"today_partial", "phone_incomplete"} & set(flags))

        rows.append({
            "date": r.date,
            "weight_kg": r.weight_kg,
            "weight_clean": w_clean,
            "weight_smooth": round(sum(week) / len(week), 2) if week else None,
            "intake_kcal": r.intake_kcal,
            "intake_method": _method(r),
            "intake_factor": None,
            "intake_corrected": r.intake_kcal,
            "exercise_kcal": r.exercise_kcal,
            "steps": r.steps,
            "active_kcal": r.active_kcal,
            "basal_kcal": r.basal_kcal,
            "bmr_formula": round(bmr),
            "tdee_formula": round(tdee_f),
            "tdee_phone": round(r.basal_kcal + r.active_kcal) if phone_ok else None,
            "balance_kcal": round(r.intake_kcal - tdee_f) if r.intake_kcal is not None else None,
            "flags": ";".join(flags),
            "usable": not (BLOCKING & set(flags)),
        })

    by_date = {x["date"]: x for x in rows}
    for x in rows:
        k = intake_factor(by_date, x["date"])
        x["intake_factor"] = k
        if k is not None and x["intake_kcal"] is not None:
            x["intake_corrected"] = round(x["intake_kcal"] * k)
    result = []
    for row in rows:
        if start and row["date"] < start:
            continue
        if end and row["date"] > end:
            continue
        result.append(row)
    return result

def _method(r):
    if r.foods and r.meals:
        return "mixed"
    if r.foods:
        return "foods"
    if r.meals:
        return "meals"
    return "manual" if r.intake_kcal is not None else None

# 以過去 28 天體重變化估算攝取校正係數
def intake_factor(by_date, day, window=CALIB_WINDOW):
    end, start = _shift(day, -1), _shift(day, -1 - window)
    ws = by_date.get(start, {}).get("weight_smooth")
    we = by_date.get(end, {}).get("weight_smooth")
    if ws is None or we is None:
        return None
    present = []
    intakes = []
    for i in range(1, window + 1):
        d = _shift(start, i)
        if d in by_date:
            row = by_date[d]
            present.append(row)
            if row["usable"] and row["intake_kcal"] is not None:
                intakes.append(row["intake_kcal"])
    if len(present) < 0.8 * window or len(intakes) < 0.5 * window:
        return None
    tdee_total = sum(x["tdee_formula"] for x in present) / len(present) * window
    k = (KCAL_PER_KG * (we - ws) + tdee_total) / (sum(intakes) / len(intakes) * window)
    return round(min(2.0, max(0.5, k)), 3)

def _days(a, b):
    return (date.fromisoformat(a) - date.fromisoformat(b)).days

def _age_on(birth, day):
    b, d = date.fromisoformat(birth), date.fromisoformat(day)
    return d.year - b.year - ((d.month, d.day) < (b.month, b.day))

def quality_report(rows):
    counts = {}
    usable = 0
    weight_days = 0
    factor = None
    for r in rows:
        if r["usable"]:
            usable += 1
        if r["weight_clean"] is not None:
            weight_days += 1
        if r["intake_factor"] is not None:
            factor = r["intake_factor"]
        for flag in r["flags"].split(";"):
            if flag:
                counts[flag] = counts.get(flag, 0) + 1
    return {"days": len(rows), "usable": usable, "weight_days": weight_days,
            "flags": counts, "first": rows[0]["date"] if rows else None,
            "last": rows[-1]["date"] if rows else None, "latest_factor": factor}

# 輸出 CSV 給其他組員使用
def export_csv(um, username, path=None, **kw):
    rows = build_dataset(um, username, **kw)
    path = path or os.path.join(um.data_dir, f"processed_{username}.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(COLUMNS))
        w.writeheader()
        w.writerows(rows)
    return path
