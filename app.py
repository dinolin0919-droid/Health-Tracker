"""熱量帳本（簡化版）：寫法比較精簡，方便組員看懂架構。執行：streamlit run 這個檔名.py"""
import os
import time
from datetime import date
import altair as alt
import pandas as pd
import streamlit as st

import adaptive as ad
import data_processing as dp
import prediction_models as pm
from user_management import (
    ACTIVITY_LEVELS, MEAL_LEVELS, MEAL_NAMES,
    DailyRecord, StorageError, UserError, UserManager
)

os.environ["TZ"] = "Asia/Taipei"   # 雲端主機在美國，改成台灣時間，日期才不會差一天
if hasattr(time, "tzset"):         # Windows 沒有 tzset，在 Windows 上本來就是電腦的時間
    time.tzset()

st.set_page_config(page_title="熱量帳本", page_icon="⚖️", layout="centered")

# 讀取雲端 Secrets（如果本機沒有 .streamlit/secrets.toml 就略過，資料存在電腦上）
try:
    for key in ("SUPABASE_URL", "SUPABASE_KEY"):
        if key in st.secrets and not os.environ.get(key):
            os.environ[key] = str(st.secrets[key])
except Exception:
    pass

um = UserManager(os.environ.get("KCAL_DATA_DIR"), cache=True)


def done(msg):
    """先把訊息存起來再重新整理，重新整理後由 main() 顯示"""
    st.session_state["msg"] = msg
    st.rerun()


# ────────── 1. 登入與註冊 ──────────
def login_page():
    st.title("⚖️ 熱量帳本")
    st.caption("每天記錄體重、三餐與運動，估算並預測你的體重變化。")
    tab_login, tab_reg = st.tabs(["登入", "註冊"])

    with tab_login:
        with st.form("login_form"):
            name = st.text_input("帳號")
            pw = st.text_input("密碼", type="password")
            if st.form_submit_button("登入", type="primary"):   # 外層守門員：確認使用者真的按下按鈕
                try:
                    um.login(name, pw)
                    st.session_state["user"] = name.strip()
                    st.rerun()
                except UserError as e:         # UserError: 組員在 user_management.py 裡自己定義的錯誤類型
                    st.error(str(e))           # st.error(...)：Streamlit 內建的錯誤訊息元件

    with tab_reg:
        with st.form("reg_form"):
            name = st.text_input("帳號（2～20 字，英數或中文）")
            pw = st.text_input("密碼（至少 4 字）", type="password")
            sex = st.radio("性別", ["女", "男"], horizontal=True)
            birth = st.date_input("出生日期", value=date(2000, 1, 1),
                                  min_value=date(1920, 1, 1), max_value=date.today())
            h = st.number_input("身高 (cm)", 100.0, 250.0, 165.0, 0.5)
            w = st.number_input("目前體重 (kg)", 25.0, 300.0, 60.0, 0.1)
            g = st.number_input("目標體重 (kg)", 25.0, 300.0, 55.0, 0.1)
            act = st.selectbox("日常活動量", list(ACTIVITY_LEVELS),
                               format_func=lambda k: ACTIVITY_LEVELS[k][0], index=1)
            st.caption("運動會另外記錄，所以活動量選久坐或輕度就好，以免重複計算。")
            if st.form_submit_button("註冊", type="primary"):
                try:
                    um.register(name, pw, sex=sex, birth_date=birth.isoformat(),
                                height_cm=h, weight_kg=w, activity_level=act, goal_weight_kg=g)
                    um.login(name, pw)
                    st.session_state["user"] = name.strip()
                    st.rerun()
                except UserError as e:
                    st.error(str(e))


# ────────── 2. 今天（輸入體重、三餐、運動）──────────
QUICK_EXERCISE = {"無": 0, "少量（約15分鐘）": 15, "普通（約30分鐘）": 30,
                  "多（約45分鐘）": 45, "大量（約60分鐘）": 60}


def today_tab(user):
    today = date.today().isoformat()
    rec = um.get_record(user, today) or DailyRecord(today)
    w_now = um.latest_weight(user)

    # ── 區塊一：今日熱量總覽 ──
    tdee = pm.body_of(um, user).tdee(w_now) + (rec.exercise_kcal or 0)
    eat = rec.intake_kcal                  # 還沒記錄三餐是 None
    c1, c2, c3 = st.columns(3)
    c1.metric("今日攝取", "還沒記錄" if eat is None else f"{eat:,.0f} 大卡")
    c2.metric("今日消耗", f"{tdee:,.0f} 大卡")
    c3.metric("熱量收支", "—" if eat is None else f"{eat - tdee:+,.0f} 大卡")

    # ── 區塊二：記錄體重 ──
    st.subheader("1. 體重")
    with st.form("weight_form"):
        w = st.number_input("今天體重 (kg)", 25.0, 300.0, float(rec.weight_kg or w_now), 0.1)
        if st.form_submit_button("儲存體重", type="primary"):
            um.save_record(user, DailyRecord(today, weight_kg=w))
            done(f"已記錄 {w} kg")

    # ── 區塊三：記錄三餐（快速五段 + 詳細與自訂） ──
    st.subheader("2. 三餐飲食")
    with st.form("quick_meals_form"):
        choice = {}
        for meal_name in MEAL_NAMES:
            default_lv = rec.meals.get(meal_name) or ("沒吃" if meal_name == "點心" else "普通")
            choice[meal_name] = st.radio(
                meal_name, MEAL_LEVELS, index=MEAL_LEVELS.index(default_lv), horizontal=True,
                format_func=lambda lv: f"{lv}（{dp.MEAL_MULT[lv]:g} 倍）",   # 倍數直接讀 B 組的設定，不會對不上
                key=f"meal_{meal_name}")
        col_save, col_copy = st.columns(2)
        btn_save = col_save.form_submit_button("儲存三餐", type="primary")
        btn_copy = col_copy.form_submit_button("跟上次一樣")
    if btn_save:
        dp.update_day(um, user, today, set_meals=choice)
        done("三餐已儲存")
    if btn_copy:
        try:
            copied = dp.copy_day(um, user, today)       # 複製最近一天有記三餐的紀錄
            done(f"已複製 {copied.note.split('同 ')[-1]} 的飲食")
        except ValueError as e:
            st.warning(str(e))

    foods_t, mets = dp.load_tables(um)
    with st.expander("➕ 詳細記錄食物 / 自訂新食物"):
        with st.form("detail_food_form"):
            st.write("**方式一：從食物清單選擇**")
            food_name = st.selectbox("選擇食物", sorted(foods_t),
                                     format_func=lambda n: f"{n}（{foods_t[n][1]}，{foods_t[n][0]:g} 大卡）")
            qty = st.number_input("份數", 0.5, 20.0, 1.0, 0.5)
            if st.form_submit_button("加入清單食物"):
                dp.update_day(um, user, today, add_foods={food_name: qty})
                done(f"已加入 {food_name} {qty:g} 份")
        st.divider()
        with st.form("custom_food_form"):
            st.write("**方式二：自訂食物（清單裡找不到時用）**")
            new_name = st.text_input("食物名稱（例如：超商雞胸肉）").strip()
            new_kcal = st.number_input("每份熱量（大卡）", 0, 3000, 200, 10)
            new_qty = st.number_input("吃了幾份", 0.5, 20.0, 1.0, 0.5)
            if st.form_submit_button("新增並加入今天"):
                if new_name:
                    dp.add_custom_food(um, new_name, new_kcal)
                    dp.update_day(um, user, today, add_foods={new_name: new_qty})
                    done(f"已新增並加入 {new_name}")
                else:
                    st.warning("請先輸入食物名稱")

    # ── 區塊四：記錄運動（快速五段 + 詳細自選） ──
    st.subheader("3. 運動消耗")
    quick_now = rec.exercises.get("快走", 0)            # 快速運動量用「快走」記，存的時候取代、不累加
    quick_keys = list(QUICK_EXERCISE)
    quick_idx = next((i for i, k in enumerate(quick_keys) if QUICK_EXERCISE[k] == quick_now), 0)
    with st.form("quick_exercise_form"):
        ex_level = st.radio("今天整體運動量", quick_keys, index=quick_idx, horizontal=True)
        if st.form_submit_button("儲存快速運動量", type="primary"):
            mins = QUICK_EXERCISE[ex_level]
            if "快走" in rec.exercises:
                dp.update_day(um, user, today, remove=["快走"])
            if mins > 0:
                dp.update_day(um, user, today, add_exercises={"快走": mins})
            done(f"今天運動量：{ex_level}")
    with st.expander("➕ 詳細選擇運動項目與時間"):
        with st.form("detail_exercise_form"):
            ex_name = st.selectbox("運動項目", list(mets))
            ex_mins = st.number_input("運動時間（分鐘）", 5, 600, 30, 5)
            st.caption(f"預估消耗約 {dp.exercise_kcal(mets[ex_name], w_now, ex_mins):.0f} 大卡")
            if st.form_submit_button("加入這項運動"):
                dp.update_day(um, user, today, add_exercises={ex_name: ex_mins})
                done(f"已加入 {ex_name} {ex_mins} 分鐘")

    # ── 區塊五：今天已記錄的明細（方便確認或刪除） ──
    items = ([(n, f"🍽️ {n} {v:g} 份") for n, v in rec.foods.items()]
             + [(n, f"🏃 {n} {v:g} 分鐘") for n, v in rec.exercises.items()])
    if items:
        st.subheader("今天已加入的明細")
        for _, label in items:
            st.write(f"- {label}")
        labels_map = {label: key for key, label in items}
        pick = st.selectbox("想刪除哪一項？", list(labels_map), label_visibility="collapsed")
        if st.button("刪除選取項目"):
            dp.update_day(um, user, today, remove=[labels_map[pick]])
            done(f"已刪除 {pick}")


# ────────── 3. 趨勢與預測 ──────────
def trend_tab(user):
    weeks = st.radio("預測幾週後", [4, 8, 12], index=1, horizontal=True)
    fc = ad.weighted_forecast(um, user, days=weeks * 7)

    # 整理成 DataFrame，用 Altair 畫圖（Y 軸不從 0 開始，才看得出體重變化）
    chart_df = pd.DataFrame({
        "日期": pd.to_datetime(fc["dates"]),
        "Wishnofsky": fc["wishnofsky"],
        "Antonetti": fc["antonetti"],
        "Hall": fc["hall"],
        "加權預測": fc["weighted"],
    }).melt("日期", var_name="模型", value_name="體重")

    st.altair_chart(alt.Chart(chart_df).mark_line().encode(
        x="日期:T", y=alt.Y("體重:Q", scale=alt.Scale(zero=False), title="kg"), color="模型:N"))
    st.caption(f"目前體重 {fc['w0']:.1f} kg，預估 {weeks} 週後為 **{fc['weighted'][-1]:.1f} kg**。")


# ────────── 4. 目標規劃 ──────────
def plan_tab(user):
    w_now = um.latest_weight(user)
    target = st.number_input("目標體重 (kg)", 30.0, 200.0, float(round(w_now - 3, 1)), 0.5)
    weeks = st.number_input("預計幾週達成", 1, 52, 12, 1)
    walk = st.slider("每天快走（分鐘）", 0, 90, 30, 10)
    ex_kcal = dp.exercise_kcal(dp.EXERCISE_MET["快走"], w_now, walk)

    try:
        p = ad.plan_for_goal(um, user, target, int(weeks) * 7, ex_kcal)
        c1, c2 = st.columns(2)
        c1.metric("建議每日攝取", f"{p['intake']:,.0f} 大卡")
        c2.metric("預計每週變化", f"{p['weekly']:+.2f} kg")
        for msg in p["warnings"]:
            st.warning(msg)
    except ValueError as e:
        st.warning(str(e))


# ────────── 5. 匯入 iPhone 健康 app ──────────
def health_import(user):
    st.caption("健康 app → 右上角大頭貼 → 輸出所有健康資料，把得到的 export.zip（或解壓後的 輸出.xml）上傳。"
               "建議上傳 zip，檔案比較小。")
    up = st.file_uploader("選擇檔案", type=["zip", "xml"])
    if up is None or not st.button("匯入"):
        return
    import tempfile
    from read_health import load_health
    suffix = ".zip" if up.name.lower().endswith(".zip") else ".xml"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:   # 先存成暫存檔，讀完就刪
        f.write(up.getbuffer())
    try:
        with st.spinner("讀取中，檔案大的話要等一下…"):
            res = um.import_health_data(user, load_health(f.name, days=None))
    except Exception as e:
        st.error(f"匯入失敗：{e}")
        return
    finally:
        os.remove(f.name)
    names = {"sex": "性別", "birth_date": "出生日期", "height_cm": "身高"}
    updated = "、".join(names.get(k, k) for k in res["profile_updated"])
    done(f"已匯入 {res['days']} 天" + (f"，更新個人資料：{updated}" if updated else ""))


# ────────── 6. 歷史紀錄與登出 ──────────
def records_tab(user, rows):
    if rows:
        df = pd.DataFrame(rows)[["date", "weight_kg", "intake_kcal", "exercise_kcal", "tdee_formula", "balance_kcal"]]
        df.columns = ["日期", "體重", "攝取", "運動", "消耗", "收支"]
        df = df.map(lambda v: "—" if pd.isna(v) else f"{v:g}" if isinstance(v, float) else v)  # 沒資料顯示「—」
        st.dataframe(df.iloc[::-1], hide_index=True)
    else:
        st.info("目前還沒有紀錄。")

    with st.expander("從 iPhone 健康 app 匯入"):
        health_import(user)

    with st.expander("刪除帳號"):
        st.write("會刪除你的帳號和**所有紀錄**，刪了就救不回來。")
        with st.form("delete_form"):
            pw = st.text_input("輸入密碼確認", type="password")
            sure = st.checkbox("我確定要刪除")
            if st.form_submit_button("永久刪除"):
                if not sure:
                    st.warning("請先勾選「我確定要刪除」")
                else:
                    try:
                        um.delete_user(user, pw)
                        st.session_state.pop("user", None)
                        done("帳號和所有資料都已刪除")
                    except UserError as e:
                        st.error(str(e))

    if st.button("登出"):
        st.session_state.pop("user", None)
        st.rerun()


# ────────── 主程式 ──────────
def main():
    if msg := st.session_state.pop("msg", None):
        st.success(msg)
    user = st.session_state.get("user")
    if not user or not um.exists(user):
        login_page()
        return

    prof = um.get_profile(user)
    st.title(f"⚖️ 熱量帳本 — {prof.display_name}")
    rows = dp.build_dataset(um, user)

    t1, t2, t3, t4 = st.tabs(["今天", "趨勢預測", "目標規劃", "紀錄與登出"])
    with t1:
        today_tab(user)
    with t2:
        trend_tab(user)
    with t3:
        plan_tab(user)
    with t4:
        records_tab(user, rows)


try:
    main()
except StorageError as e:          # 雲端資料庫連不上時，顯示一行說明就好
    st.error(f"資料庫暫時連不上，請稍後再試。（{e}）")
