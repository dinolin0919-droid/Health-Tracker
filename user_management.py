"""A｜使用者管理：帳號、個人資料、每日紀錄與本機／雲端儲存。"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime

# ───────────────────────── 常數 ─────────────────────────
ACTIVITY_LEVELS = {          # 日常活動量 → 活動係數（算 TDEE 用）
    1: ("久坐（辦公室、少走動）", 1.2),
    2: ("輕度（常站立走動）", 1.375),
    3: ("中度（勞動型工作）", 1.55),
    4: ("高度（重體力工作）", 1.725),
}
SEXES = ("男", "女")
THEME_KEYS = ("fresh", "warm", "dark", "cute")
MEAL_NAMES = ("早餐", "午餐", "晚餐", "點心")
MEAL_LEVELS = ("沒吃", "少", "普通", "多", "大餐")   # 快速記錄用，熱量換算在 B 模組
PBKDF2_ROUNDS = 200_000
USERNAME_RE = re.compile(r"^[\w一-鿿]{2,20}$")   # 英數、底線、中文，2～20 字

# ───────────────────────── 錯誤類型 ─────────────────────────
class UserError(Exception):
    pass

class ValidationError(UserError, ValueError):
    pass

class UserExistsError(UserError):
    pass

class UserNotFoundError(UserError):
    pass

class AuthError(UserError):
    pass

# ───────────────────────── 驗證小工具 ─────────────────────────
def _check_range(name, value, lo, hi, allow_none=False):
    if value is None and allow_none:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} 必須是數字") from None
    if not lo <= v <= hi:
        raise ValidationError(f"{name} 必須在 {lo}～{hi} 之間")
    return v

def _check_date(name, value):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"{name} 格式要是 YYYY-MM-DD") from None

def _now():
    return datetime.now().isoformat(timespec="seconds")

# ───────────────────────── 共用資料格式 ─────────────────────────
@dataclass
class UserProfile:
    username: str
    display_name: str
    sex: str                      # "男" / "女"
    birth_date: str               # "YYYY-MM-DD"
    height_cm: float
    initial_weight_kg: float      # 註冊時的體重
    activity_level: int = 1       # 1～4，見 ACTIVITY_LEVELS
    goal_weight_kg: float | None = None
    registered_at: str = field(default_factory=_now)
    theme: str = "fresh"          # app 的外觀：fresh / warm / dark / cute（見 themes.py）
    plan: dict | None = None      # 目標規劃：{"target", "start", "end", "intake", "recorded", "exercise", "meals"}

    @classmethod
    def from_dict(cls, d: dict) -> "UserProfile":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def age(self) -> int:
        b, t = date.fromisoformat(self.birth_date), date.today()
        return t.year - b.year - ((t.month, t.day) < (b.month, b.day))

    @property
    def activity_factor(self) -> float:
        return ACTIVITY_LEVELS[self.activity_level][1]

    def validate(self):
        if self.sex not in SEXES:
            raise ValidationError("性別要是「男」或「女」")
        self.birth_date = _check_date("出生日期", self.birth_date)
        if not 10 <= self.age <= 120:
            raise ValidationError("年齡要在 10～120 歲之間（請確認出生日期）")
        self.height_cm = _check_range("身高", self.height_cm, 100, 250)
        self.initial_weight_kg = _check_range("體重", self.initial_weight_kg, 25, 300)
        self.goal_weight_kg = _check_range("目標體重", self.goal_weight_kg, 25, 300, allow_none=True)
        if self.activity_level not in ACTIVITY_LEVELS:
            raise ValidationError("活動量要是 1～4")
        if self.plan is not None:
            if not isinstance(self.plan, dict) or not {"target", "end", "intake"} <= set(self.plan):
                raise ValidationError("計畫格式不對")
            _check_range("計畫目標體重", self.plan["target"], 25, 300)
            _check_date("計畫結束日", self.plan["end"])
        if self.theme not in THEME_KEYS:
            raise ValidationError(f"外觀要是 {'、'.join(THEME_KEYS)} 其中之一")
        self.display_name = (self.display_name or self.username).strip()[:30]
        return self

@dataclass
class DailyRecord:
    date: str                                   # "YYYY-MM-DD"
    weight_kg: float | None = None
    intake_kcal: float | None = None            # 當天總攝取
    exercise_kcal: float | None = None          # 當天運動消耗
    foods: dict = field(default_factory=dict)   # {種類: 份數}
    exercises: dict = field(default_factory=dict)  # {種類: 分鐘}
    meals: dict = field(default_factory=dict)   # {餐別: 份量等級}，見 MEAL_NAMES、MEAL_LEVELS
    steps: int | None = None
    active_kcal: float | None = None            # 健康 app 的活動熱量
    basal_kcal: float | None = None             # 健康 app 的靜態熱量
    note: str = ""
    source: str = "manual"                      # "manual" / "health_app" / "mixed"
    updated_at: str = field(default_factory=_now)

    def validate(self):
        self.date = _check_date("日期", self.date)
        self.weight_kg = _check_range("體重", self.weight_kg, 25, 300, allow_none=True)
        self.intake_kcal = _check_range("攝取熱量", self.intake_kcal, 0, 20000, allow_none=True)
        self.exercise_kcal = _check_range("運動消耗", self.exercise_kcal, 0, 10000, allow_none=True)
        self.active_kcal = _check_range("活動熱量", self.active_kcal, 0, 10000, allow_none=True)
        self.basal_kcal = _check_range("靜態熱量", self.basal_kcal, 0, 5000, allow_none=True)
        if self.steps is not None:
            self.steps = int(_check_range("步數", self.steps, 0, 200000))
        for name, d, hi in (("食物份數", self.foods, 100), ("運動分鐘", self.exercises, 1440)):
            if not isinstance(d, dict):
                raise ValidationError(f"{name} 要是 dict")
            for k, v in d.items():
                _check_range(f"{name}「{k}」", v, 0, hi)
        if not isinstance(self.meals, dict):
            raise ValidationError("meals 要是 dict")
        for k, v in self.meals.items():
            if k not in MEAL_NAMES:
                raise ValidationError(f"餐別要是 {'、'.join(MEAL_NAMES)}，不是「{k}」")
            if v not in MEAL_LEVELS:
                raise ValidationError(f"份量要是 {'、'.join(MEAL_LEVELS)}，不是「{v}」")
        return self

    def merged_with(self, newer: "DailyRecord") -> "DailyRecord":
        out = DailyRecord(self.date)
        for f in fields(DailyRecord):
            old_v, new_v = getattr(self, f.name), getattr(newer, f.name)
            if f.name in ("foods", "exercises", "meals"):
                setattr(out, f.name, {**old_v, **new_v})
            elif f.name == "note":
                out.note = new_v or old_v
            else:
                setattr(out, f.name, new_v if new_v is not None else old_v)
        if self.source != newer.source:
            out.source = "mixed"
        out.updated_at = _now()
        return out

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

# ───────────────────────── 密碼 ─────────────────────────
def _hash_password(password: str, salt: bytes | None = None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return salt.hex(), digest.hex()

def _verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    _, digest = _hash_password(password, bytes.fromhex(salt_hex))
    return hmac.compare_digest(digest, hash_hex)

# ───────────────────────── 儲存方式 ─────────────────────────
class StorageError(UserError):
    pass

class LocalStorage:
    DIRS = {"account": "accounts", "user": "users", "truth": "truth"}

    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def _path(self, key: str) -> str:
        ns, _, name = key.partition(":")
        if not name or "/" in name or "\\" in name or name in (".", "..") or os.sep in name:
            raise StorageError(f"不合法的 key：{key}")
        if ns == "custom":
            return os.path.join(self.root, f"custom_{name}.json")
        return os.path.join(self.root, self.DIRS.get(ns, ns), name + ".json")

    def get(self, key: str):
        path = self._path(key)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def put(self, key: str, obj):
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(path + ".tmp", path)

    def delete(self, key: str):
        path = self._path(key)
        if os.path.exists(path):
            os.remove(path)

    def keys(self, prefix: str) -> list[str]:
        ns = prefix.rstrip(":")
        if ns == "custom":
            return sorted("custom:" + f[7:-5] for f in os.listdir(self.root)
                          if f.startswith("custom_") and f.endswith(".json"))
        folder = os.path.join(self.root, self.DIRS.get(ns, ns))
        if not os.path.isdir(folder):
            return []
        return sorted(f"{ns}:{f[:-5]}" for f in os.listdir(folder) if f.endswith(".json"))

class SupabaseStorage:

    def __init__(self, url: str, key: str, table: str = "kv", session=None):
        import requests
        from urllib.parse import urlparse
        u = urlparse(url.strip())                   # 只留 https://xxxx.supabase.co，多貼的 /rest/v1 等路徑去掉
        self.base = f"{u.scheme}://{u.netloc}/rest/v1/{table}"
        key = key.strip().strip('"').strip("“”").strip()   # 多貼的空白、換行、引號去掉
        self.http = session or requests.Session()
        self.http.headers.update({"apikey": key, "Authorization": f"Bearer {key}",
                                  "Content-Type": "application/json"})

    def _call(self, method, **kw):
        try:
            r = self.http.request(method, self.base, timeout=30, **kw)
        except Exception:
            raise StorageError("連不上雲端資料庫") from None
        if r.status_code >= 400:
            detail = r.text[:200]                      # Supabase 回的錯誤代碼和原因（不含金鑰）
            raise StorageError(f"雲端資料庫錯誤 {r.status_code}，請檢查連線設定及權限：{detail}")
        return r

    def get(self, key: str):
        rows = self._call("GET", params={"key": f"eq.{key}", "select": "value"}).json()
        return rows[0]["value"] if rows else None

    def put(self, key: str, obj):
        self._call("POST", json={"key": key, "value": obj, "updated_at": _now()},
                   headers={"Prefer": "resolution=merge-duplicates,return=minimal"})

    def delete(self, key: str):
        self._call("DELETE", params={"key": f"eq.{key}"})

    def keys(self, prefix: str) -> list[str]:
        rows = self._call("GET", params={"key": f"like.{prefix}*", "select": "key"}).json()
        return sorted(r["key"] for r in rows)

def cloud_storage_from_secrets(folder: str | None = None) -> "SupabaseStorage":
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if not (url and key):
        folder = folder or os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(folder, ".streamlit", "secrets.toml")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                conf = dict(re.findall(r'^\s*(\w+)\s*=\s*"([^"]*)"', f.read(), re.M))
            url, key = conf.get("SUPABASE_URL"), conf.get("SUPABASE_KEY")
    if not (url and key):
        raise StorageError("找不到雲端設定：請設定 SUPABASE_URL、SUPABASE_KEY，"
                           "或建立 .streamlit/secrets.toml（見 README.md）")
    if not url.startswith("https://") or "貼上" in url or "貼上" in key:
        raise StorageError(".streamlit/secrets.toml 還沒填好：把引號裡的文字換成 Supabase 的 "
                           "Project URL（https:// 開頭）和 sb_secret_ 開頭的金鑰")
    return SupabaseStorage(url, key)

def get_storage(data_dir: str):
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if url and key:
        return SupabaseStorage(url, key)
    return LocalStorage(data_dir)

# ───────────────────────── 主類別 ─────────────────────────
class UserManager:

    def __init__(self, data_dir: str | None = None, storage=None, cache: bool = False):
        if data_dir is None:
            data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        self.data_dir = data_dir
        os.makedirs(data_dir, exist_ok=True)       # 匯出 CSV 等檔案放這裡
        self.storage = storage or get_storage(data_dir)
        self.cache = cache
        self._cache: dict = {}

    @property
    def is_cloud(self) -> bool:
        return isinstance(self.storage, SupabaseStorage)

    # ── 讀寫（經過快取）──
    def _get(self, key):
        if self.cache and key in self._cache:
            return copy.deepcopy(self._cache[key])
        v = self.storage.get(key)
        if self.cache:
            self._cache[key] = copy.deepcopy(v)
        return v

    def _put(self, key, obj):
        self.storage.put(key, obj)
        if self.cache:
            self._cache[key] = copy.deepcopy(obj)

    def _delete(self, key):
        self.storage.delete(key)
        self._cache.pop(key, None)

    def _account(self, username: str) -> dict | None:
        username = (username or "").strip()
        if not USERNAME_RE.match(username):      # 不合格式的帳號一定不存在（也避免怪字元進到路徑）
            return None
        return self._get(f"account:{username}")

    def _user_key(self, username):
        acc = self._account(username)
        if not acc:
            raise UserNotFoundError(f"找不到帳號「{username}」")
        return f"user:{acc['user_id']}"

    def _load(self, username):
        return self._get(self._user_key(username))

    def _save(self, username, doc):
        self._put(self._user_key(username), doc)

    # ── 帳號 ──
    def exists(self, username: str) -> bool:
        return self._account(username) is not None

    def register(self, username: str, password: str, *, sex: str, birth_date: str,
                 height_cm: float, weight_kg: float, activity_level: int = 1,
                 goal_weight_kg: float | None = None, display_name: str = "") -> UserProfile:
        username = (username or "").strip()
        if not USERNAME_RE.match(username):
            raise ValidationError("帳號要 2～20 個字，只能用英數字、底線或中文")
        if self.exists(username):
            raise UserExistsError(f"帳號「{username}」已經有人用了")
        if len(password or "") < 4:
            raise ValidationError("密碼至少 4 個字")
        profile = UserProfile(username, display_name, sex, birth_date, height_cm,
                              weight_kg, int(activity_level), goal_weight_kg).validate()
        salt, pw_hash = _hash_password(password)
        acc = {"user_id": uuid.uuid4().hex, "salt": salt,
               "password_hash": pw_hash, "created_at": profile.registered_at}
        first = DailyRecord(date.today().isoformat(), weight_kg=profile.initial_weight_kg,
                            note="註冊時體重")
        doc = {"profile": asdict(profile), "records": {first.date: first.to_dict()}}
        self._put(f"user:{acc['user_id']}", doc)          # 先存資料，再建帳號
        self._put(f"account:{username}", acc)
        return profile

    def login(self, username: str, password: str) -> UserProfile:
        name = (username or "").strip()
        acc = self._account(name)
        if not acc:
            raise UserNotFoundError(f"找不到帳號「{username}」")
        if not _verify_password(password or "", acc["salt"], acc["password_hash"]):
            raise AuthError("密碼錯誤")
        return self.get_profile(name)

    def change_password(self, username: str, old: str, new: str):
        acc = self._account(username)
        if not acc:
            raise UserNotFoundError(f"找不到帳號「{username}」")
        if not _verify_password(old, acc["salt"], acc["password_hash"]):
            raise AuthError("舊密碼錯誤")
        if len(new) < 4:
            raise ValidationError("密碼至少 4 個字")
        acc["salt"], acc["password_hash"] = _hash_password(new)
        self._put(f"account:{username.strip()}", acc)

    def delete_user(self, username: str, password: str):
        acc = self._account(username)
        if not acc:
            raise UserNotFoundError(f"找不到帳號「{username}」")
        if not _verify_password(password or "", acc["salt"], acc["password_hash"]):
            raise AuthError("密碼錯誤")
        self._delete(f"user:{acc['user_id']}")
        self._delete(f"truth:{username.strip()}")
        self._delete(f"account:{username.strip()}")

    # ── 個人資料 ──
    def get_profile(self, username: str) -> UserProfile:
        return UserProfile.from_dict(self._load(username)["profile"])

    def update_profile(self, username: str, /, **changes) -> UserProfile:
        doc = self._load(username)
        locked = {"username", "registered_at"}
        unknown = set(changes) - {f.name for f in fields(UserProfile)}
        if unknown or locked & set(changes):
            raise ValidationError(f"不能修改的欄位：{', '.join(sorted(unknown | (locked & set(changes))))}")
        profile = UserProfile.from_dict({**doc["profile"], **changes}).validate()
        doc["profile"] = asdict(profile)
        self._save(username, doc)
        return profile

    # ── 每日紀錄 ──
    def save_record(self, username: str, record: DailyRecord, merge: bool = True) -> DailyRecord:
        record.validate()
        doc = self._load(username)
        old = doc["records"].get(record.date)
        if old and merge:
            record = DailyRecord.from_dict(old).merged_with(record)
        doc["records"][record.date] = record.to_dict()
        self._save(username, doc)
        return record

    def get_record(self, username: str, day: str) -> DailyRecord | None:
        d = self._load(username)["records"].get(_check_date("日期", day))
        return DailyRecord.from_dict(d) if d else None

    def get_records(self, username: str, start: str | None = None,
                    end: str | None = None) -> list[DailyRecord]:
        recs = self._load(username)["records"]
        s = _check_date("開始日期", start) if start else "0000-00-00"
        e = _check_date("結束日期", end) if end else "9999-99-99"
        return [DailyRecord.from_dict(recs[k]) for k in sorted(recs) if s <= k <= e]

    def delete_record(self, username: str, day: str) -> bool:
        doc = self._load(username)
        removed = doc["records"].pop(_check_date("日期", day), None) is not None
        if removed:
            self._save(username, doc)
        return removed

    def weight_history(self, username: str) -> list[tuple[str, float]]:
        return [(r.date, r.weight_kg) for r in self.get_records(username) if r.weight_kg is not None]

    def latest_weight(self, username: str) -> float:
        ws = self.weight_history(username)
        return ws[-1][1] if ws else self.get_profile(username).initial_weight_kg

    # ── 從健康 app 匯入（搭配 B 的 read_health.load_health）──
    def import_health_data(self, username: str, health: dict, fill_profile: bool = True) -> dict:
        changed = []
        hp = health.get("profile") or {}
        if fill_profile:
            prof = self.get_profile(username)
            updates = {}
            if hp.get("sex") in SEXES and hp["sex"] != prof.sex:
                updates["sex"] = hp["sex"]
            if hp.get("birth") and hp["birth"] != prof.birth_date:
                updates["birth_date"] = hp["birth"]
            if hp.get("height") and abs(hp["height"] - prof.height_cm) >= 0.5:
                updates["height_cm"] = hp["height"]
            if updates:
                self.update_profile(username, **updates)
                changed = list(updates)
        by_day: dict[str, DailyRecord] = {}
        def rec(d):
            return by_day.setdefault(d, DailyRecord(d, source="health_app"))
        mapping = {"weights": "weight_kg", "steps": "steps", "active_kcal": "active_kcal",
                   "basal_kcal": "basal_kcal", "diet_kcal": "intake_kcal"}
        for source, target in mapping.items():
            for d, v in (health.get(source) or {}).items():
                setattr(rec(d), target, int(v) if source == "steps" else v)
        doc = self._load(username)
        skipped = []
        for d, r in sorted(by_day.items()):
            try:
                r.validate()
            except ValidationError as e:
                skipped.append(f"{d}：{e}")
                continue
            old = doc["records"].get(d)
            doc["records"][d] = (r.merged_with(DailyRecord.from_dict(old)) if old else r).to_dict()
        self._save(username, doc)
        return {"days": len(by_day) - len(skipped), "profile_updated": changed, "skipped": skipped}
