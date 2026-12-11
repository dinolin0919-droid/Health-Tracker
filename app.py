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
            name = st.text_input("帳號（2～20 字）")
            pw = st.text_input("密碼（至少 4 字）", type="password")
            sex = st.radio("性別", ["女", "男"], horizontal=True)
            birth = st.date_input("出生日期", value=date(2000, 1, 1), max_value=date.today())
            h = st.number_input("身高 (cm)", 100.0, 250.0, 165.0, 0.5)
            w = st.number_input("目前體重 (kg)", 25.0, 300.0, 60.0, 0.1)
            g = st.number_input("目標體重 (kg)", 25.0, 300.0, 55.0, 0.1)
            act = st.selectbox("日常活動量", list(ACTIVITY_LEVELS),
                               format_func=lambda k: ACTIVITY_LEVELS[k][0], index=1)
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
def today_tab(user, rows):
    today = date.today().isoformat()
    rec = um.get_record(user, today) or DailyRecord(today)
    w_now = um.latest_weight(user)
    tdee = pm.body_of(um, user).tdee(w_now) + (rec.exercise_kcal or 0)
    eat = rec.intake_kcal                  # 還沒記錄三餐是 None

    # 頂部數據卡片
    c1, c2, c3 = st.columns(3)
    c1.metric("今日攝取", "還沒記錄" if eat is None else f"{eat:,.0f} 大卡")
    c2.metric("今日消耗", f"{tdee:,.0f} 大卡")
    c3.metric("熱量收支", "—" if eat is None else f"{eat - tdee:+,.0f} 大卡")

    # 記錄體重
    st.subheader("記錄體重")
    with st.form("weight_form"):
        w = st.number_input("今天體重 (kg)", 25.0, 300.0, float(rec.weight_kg or w_now), 0.1)
        if st.form_submit_button("儲存體重", type="primary"):
            um.save_record(user, DailyRecord(today, weight_kg=w))
            done(f"已記錄 {w} kg")

    # 記錄三餐
    st.subheader("記錄三餐")
    with st.form("meals_form"):
        choice = {}
        for m in MEAL_NAMES:
            default = rec.meals.get(m) or ("沒吃" if m == "點心" else "普通")
            choice[m] = st.radio(m, MEAL_LEVELS, index=MEAL_LEVELS.index(default), horizontal=True)
        if st.form_submit_button("儲存三餐", type="primary"):
            dp.update_day(um, user, today, set_meals=choice)
            done("三餐已儲存")

    # 記錄運動
    st.subheader("記錄運動")
    _, mets = dp.load_tables(um)
    with st.form("exercise_form"):
        ex_name = st.selectbox("運動項目", list(mets))
        mins = st.number_input("時間（分鐘）", 5, 300, 30, 5)
        kcal = dp.exercise_kcal(mets[ex_name], w_now, mins)
        st.caption(f"預估消耗約 {kcal:.0f} 大卡")
        if st.form_submit_button("加入運動"):
            dp.update_day(um, user, today, add_exercises={ex_name: mins})
            done(f"已加入 {ex_name} {mins} 分鐘")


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
        today_tab(user, rows)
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
