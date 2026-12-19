#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
سيرفر "أولاد الكنيسة"
- بيستقبل تسجيل الأعضاء من التطبيق
- لوحة أدمن: تشوف الأعضاء وتبعت رسائل للجميع
- بيشتغل على Postgres (Supabase) أو SQLite محليًا

التشغيل محليًا:      python3 app.py
مع قاعدة بيانات:     DATABASE_URL=postgresql://... python3 app.py
النشر:                gunicorn app:app
"""

import base64
import csv
import hashlib
import hmac
import io
import os
import secrets
import sqlite3
import time

from flask import (Flask, g, jsonify, redirect, render_template_string, request,
                   send_file, make_response)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "church.db")
DATABASE_URL = (os.environ.get("DATABASE_URL") or "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET = os.environ.get("SECRET_KEY", "change-me-in-production")
USE_PG = DATABASE_URL.startswith("postgres")

if not USE_PG:
    os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__)

FIELDS = ["name", "phone", "whatsapp", "birth_date", "member_code", "company", "job", "address",
          "governorate", "city", "village", "church",
          "confession_father", "confession_father_phone", "notes"]


# ------------------------------------------------------------------ DB layer
class DB:
    """غلاف بسيط بيخلي نفس الكود يشتغل على SQLite و Postgres."""

    def __init__(self, conn, is_pg):
        self.conn = conn
        self.is_pg = is_pg

    def _sql(self, sql):
        return sql.replace("?", "%s") if self.is_pg else sql

    def _cur(self, sql, params):
        cur = self.conn.cursor()
        cur.execute(self._sql(sql), params)
        return cur

    def all(self, sql, params=()):
        cur = self._cur(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def one(self, sql, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def run(self, sql, params=()):
        cur = self._cur(sql, params)
        return cur

    def insert(self, table, data):
        cols = list(data.keys())
        marks = ",".join(["?"] * len(cols))
        sql = "INSERT INTO %s (%s) VALUES (%s)" % (table, ",".join(cols), marks)
        params = [data[c] for c in cols]
        if self.is_pg:
            row = self.one(sql + " RETURNING id", params)
            return row["id"]
        cur = self.run(sql, params)
        return cur.lastrowid

    def commit(self):
        self.conn.commit()

    def close(self):
        self.conn.close()


def connect():
    if USE_PG:
        import psycopg2
        url = DATABASE_URL
        if "sslmode=" not in url:
            url += ("&" if "?" in url else "?") + "sslmode=require"
        return DB(psycopg2.connect(url), True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    return DB(conn, False)


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    conn = connect()
    pk = "SERIAL PRIMARY KEY" if conn.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.run("""
        CREATE TABLE IF NOT EXISTS members (
            id %s,
            device_id TEXT UNIQUE,
            token TEXT UNIQUE,
            name TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            whatsapp TEXT DEFAULT '',
            birth_date TEXT DEFAULT '',
            member_code TEXT DEFAULT '',
            auth_v2 INTEGER DEFAULT 0,
            company TEXT DEFAULT '',
            job TEXT DEFAULT '',
            address TEXT DEFAULT '',
            governorate TEXT DEFAULT '',
            city TEXT DEFAULT '',
            village TEXT DEFAULT '',
            church TEXT DEFAULT '',
            confession_father TEXT DEFAULT '',
            confession_father_phone TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            photo TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """ % pk)
    conn.run("""
        CREATE TABLE IF NOT EXISTS messages (
            id %s,
            title TEXT DEFAULT '',
            body TEXT DEFAULT '',
            audience_type TEXT DEFAULT 'all',
            audience_value TEXT DEFAULT '',
            send_ts INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """ % pk)
    conn.run("""
        CREATE TABLE IF NOT EXISTS thread (
            id %s,
            member_id INTEGER,
            sender TEXT DEFAULT 'member',
            body TEXT DEFAULT '',
            read_by_admin INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """ % pk)
    try:
        if conn.is_pg:
            cols = [r["column_name"] for r in conn.all("SELECT column_name FROM information_schema.columns WHERE table_name='messages'")]
        else:
            cols = [r["name"] for r in conn.all("PRAGMA table_info(messages)")]
        if "photo" not in cols:
            conn.run("ALTER TABLE messages ADD COLUMN photo TEXT DEFAULT ''")
            conn.commit()
        if "audience_type" not in cols:
            conn.run("ALTER TABLE messages ADD COLUMN audience_type TEXT DEFAULT 'all'")
            conn.commit()
        if "audience_value" not in cols:
            conn.run("ALTER TABLE messages ADD COLUMN audience_value TEXT DEFAULT ''")
            conn.commit()
        if "send_ts" not in cols:
            conn.run("ALTER TABLE messages ADD COLUMN send_ts INTEGER DEFAULT 0")
            conn.commit()
    except Exception:
        pass
    try:
        if conn.is_pg:
            mcols = [r["column_name"] for r in conn.all("SELECT column_name FROM information_schema.columns WHERE table_name='members'")]
        else:
            mcols = [r["name"] for r in conn.all("PRAGMA table_info(members)")]
        if "birth_date" not in mcols:
            conn.run("ALTER TABLE members ADD COLUMN birth_date TEXT DEFAULT ''")
            conn.commit()
        if "auth_v2" not in mcols:
            conn.run("ALTER TABLE members ADD COLUMN auth_v2 INTEGER DEFAULT 0")
            conn.commit()
        if "member_code" not in mcols:
            conn.run("ALTER TABLE members ADD COLUMN member_code TEXT DEFAULT ''")
            conn.commit()
    except Exception:
        pass
    conn.commit()
    conn.close()


init_db()


# ------------------------------------------------------------------ CORS
@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        return ("", 204)


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Member-Token, X-Admin-Pass"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


# ------------------------------------------------------------------ helpers
def admin_cookie_value():
    return hmac.new(SECRET.encode(), ADMIN_PASSWORD.encode(), hashlib.sha256).hexdigest()


def is_admin():
    return request.cookies.get("admin") == admin_cookie_value()


def require_admin(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        if not is_admin():
            return redirect("/admin/login")
        return fn(*a, **kw)
    return wrapper


def member_from_token():
    token = request.headers.get("X-Member-Token", "")
    if not token:
        return None
    return db().one("SELECT * FROM members WHERE token=?", (token,))


def clean_photo(data_uri):
    """بيرجع data URI صغير جاهز للتخزين، أو '' لو مش صالح."""
    if not data_uri or "," not in str(data_uri):
        return ""
    header, b64 = str(data_uri).split(",", 1)
    if "base64" not in header or not header.startswith("data:image/"):
        return ""
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return ""
    if len(raw) > 900 * 1024:
        return ""
    return header + "," + b64


def fmt(value):
    return value.strftime("%Y-%m-%d %H:%M") if hasattr(value, "strftime") else value


# ------------------------------------------------------------------ API
@app.get("/health")
def health():
    return jsonify({"ok": True, "app": "awlad-alkanisa", "db": "postgres" if USE_PG else "sqlite"})


@app.post("/api/register")
def api_register():
    data = request.get_json(silent=True) or {}
    device_id = (data.get("device_id") or "").strip()
    if not device_id:
        return jsonify({"ok": False, "error": "device_id مطلوب"}), 400
    if not (data.get("name") or "").strip():
        return jsonify({"ok": False, "error": "الاسم مطلوب"}), 400

    values = {f: (data.get(f) or "").strip() for f in FIELDS}
    photo = clean_photo(data.get("photo"))

    conn = db()
    row = conn.one("SELECT * FROM members WHERE device_id=?", (device_id,))
    if row:
        if int(row["auth_v2"] or 0) == 1:
            given = (request.headers.get("X-Member-Token") or data.get("token") or "").strip()
            if not given or given != (row["token"] or ""):
                return jsonify({"ok": False, "error": "unauthorized"}), 401
        sets = ",".join("%s=?" % f for f in FIELDS)
        params = [values[f] for f in FIELDS]
        if photo:
            sets += ",photo=?"
            params.append(photo)
        conn.run("UPDATE members SET " + sets + ",auth_v2=1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                 params + [row["id"]])
        member_id, token = row["id"], row["token"]
    else:
        token = secrets.token_urlsafe(24)
        payload = {"device_id": device_id, "token": token, "auth_v2": 1}
        payload.update(values)
        payload["photo"] = photo
        member_id = conn.insert("members", payload)

    conn.commit()
    return jsonify({"ok": True, "member_id": member_id, "token": token})


@app.get("/api/messages")
def api_messages():
    member = member_from_token()
    if member is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    try:
        since_id = int(request.args.get("since", "0"))
    except ValueError:
        since_id = 0
    clauses = ["audience_type='all' OR audience_type IS NULL"]
    params = []
    if (member.get("church") or "").strip():
        clauses.append("(audience_type='church' AND audience_value=?)")
        params.append(member["church"].strip())
    if (member.get("governorate") or "").strip():
        clauses.append("(audience_type='governorate' AND audience_value=?)")
        params.append(member["governorate"].strip())
    clauses.append("(audience_type='members' AND (',' || COALESCE(audience_value,'') || ',') LIKE ?)")
    params.append("%," + str(member["id"]) + ",%")
    where = "(id>?) AND (send_ts IS NULL OR send_ts<=?) AND (" + " OR ".join(clauses) + ")"
    rows = db().all(
        "SELECT id,title,body,created_at, CASE WHEN photo IS NULL OR photo='' THEN 0 ELSE 1 END AS has_photo FROM messages WHERE " + where + " ORDER BY id DESC LIMIT 100",
        tuple([since_id, int(time.time())] + params),
    )
    for r in rows:
        r["created_at"] = fmt(r["created_at"])
    return jsonify({"ok": True, "messages": rows})


@app.get("/api/me")
def api_me():
    member = member_from_token()
    if member is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    member.pop("token", None)
    member.pop("photo", None)
    member["created_at"] = fmt(member.get("created_at"))
    return jsonify({"ok": True, "member": member})


# ------------------------------------------------------------------ admin pages
LOGIN_HTML = """
<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>دخول الأدمن</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0f1115;color:#e8eaed;font-family:system-ui,Tahoma,Arial,sans-serif}
form{background:#171a21;border:1px solid #252a34;border-radius:16px;padding:24px;width:320px}
h1{font-size:18px;margin:0 0 16px}
input{width:100%;padding:12px;border-radius:10px;border:1px solid #252a34;background:#0f1115;
color:#e8eaed;font-size:15px;font-family:inherit;margin-bottom:12px}
button{width:100%;padding:12px;border-radius:10px;border:0;background:#4f8cff;color:#fff;
font-size:15px;font-family:inherit;cursor:pointer}
.err{color:#ff5c5c;font-size:13px;margin-bottom:10px}
</style></head><body>
<form method="post"><h1>لوحة الأدمن</h1>
{% if error %}<div class="err">{{ error }}</div>{% endif %}
<input type="password" name="password" placeholder="كلمة السر" autofocus>
<button type="submit">دخول</button></form></body></html>
"""


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    if request.method == "POST":
        if not ADMIN_PASSWORD:
            error = "لازم تحدد ADMIN_PASSWORD في إعدادات السيرفر"
        elif request.form.get("password") == ADMIN_PASSWORD:
            resp = make_response(redirect("/admin"))
            resp.set_cookie("admin", admin_cookie_value(), max_age=60 * 60 * 24 * 30,
                            httponly=True, samesite="Lax")
            return resp
        else:
            error = "كلمة السر غلط"
    return render_template_string(LOGIN_HTML, error=error)


@app.get("/admin/logout")
def admin_logout():
    resp = make_response(redirect("/admin/login"))
    resp.delete_cookie("admin")
    return resp


ADMIN_HTML = """
<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>لوحة الأدمن</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#252a34;--text:#e8eaed;--muted:#9aa3b2;--accent:#4f8cff}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,Tahoma,Arial,sans-serif;direction:rtl;padding:20px 14px 60px}
.wrap{max-width:1000px;margin:0 auto}
.top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:18px}
h1{font-size:19px;margin:0}
.btn{display:inline-block;padding:10px 15px;border-radius:10px;background:var(--accent);color:#fff;border:0;
font-size:14px;font-family:inherit;cursor:pointer;text-decoration:none}
.btn.ghost{background:transparent;border:1px solid var(--line);color:var(--text)}
.panel{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:18px}
.panel h2{font-size:16px;margin:0 0 12px}
input,textarea{width:100%;padding:11px 13px;border-radius:10px;border:1px solid var(--line);
background:var(--bg);color:var(--text);font-size:14px;font-family:inherit;margin-bottom:10px}
textarea{min-height:90px;resize:vertical}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.card{background:var(--bg);border:1px solid var(--line);border-radius:14px;padding:14px;display:flex;gap:12px}
.av{width:56px;height:56px;border-radius:50%;flex:0 0 56px;overflow:hidden;background:rgba(79,140,255,.15);
display:flex;align-items:center;justify-content:center;color:var(--accent);font-size:20px;font-weight:600}
.av img{width:100%;height:100%;object-fit:cover}
.info{min-width:0;flex:1}
.card h3{font-size:15px;margin:0 0 3px}
.small{color:var(--muted);font-size:12px;margin:2px 0}
.msg{border-bottom:1px solid var(--line);padding:10px 0}
.msg b{display:block;margin-bottom:3px}
.muted{color:var(--muted);font-size:12px}
</style></head><body><div class="wrap">
<div class="top"><h1>أولاد الكنيسة — لوحة الأدمن<span class="muted"> ({{ total }} عضو)</span></h1>
<div><a class="btn ghost" href="/admin/export.csv">تصدير Excel</a>
<a class="btn ghost" href="/admin/logout">خروج</a></div></div>

<div class="panel">
  <h2>إرسال رسالة للجميع</h2>
  <form method="post" action="/admin/broadcast">
    <input name="title" placeholder="العنوان (مثال: اجتماع الجمعة)">
    <textarea name="body" placeholder="نص الرسالة..."></textarea>
    <button class="btn" type="submit">إرسال للكل</button>
  </form>
</div>

<div class="panel">
  <h2>آخر الرسايل</h2>
  {% if messages %}
    {% for m in messages %}
      <div class="msg"><b>{{ m.title }}</b>{{ m.body }}<div class="muted">{{ m.created_at }}</div></div>
    {% endfor %}
  {% else %}<div class="muted">مفيش رسايل لسه.</div>{% endif %}
</div>

<div class="panel">
  <h2>الأعضاء</h2>
  <form method="get"><input name="q" value="{{ q }}" placeholder="ابحث بالاسم أو الرقم أو الكنيسة..."></form>
  <div class="grid">
  {% for m in members %}
    <div class="card">
      <div class="av">{% if m.photo %}<img src="/admin/photo/{{ m.id }}" alt="">{% else %}{{ m.name[:1] }}{% endif %}</div>
      <div class="info">
        <h3>{{ m.name }}</h3>
        {% if m.job or m.company %}<div class="small">{{ m.job }}{% if m.job and m.company %} — {% endif %}{{ m.company }}</div>{% endif %}
        {% if m.phone %}<div class="small">هاتف: <span dir="ltr">{{ m.phone }}</span></div>{% endif %}
        {% if m.whatsapp %}<div class="small">واتساب: <span dir="ltr">{{ m.whatsapp }}</span></div>{% endif %}
        {% if m.address %}<div class="small">الإقامة: {{ m.address }}</div>{% endif %}
        {% if m.church %}<div class="small">الكنيسة: {{ m.church }}</div>{% endif %}
        {% if m.confession_father %}<div class="small">أب الاعتراف: {{ m.confession_father }}{% if m.confession_father_phone %} — <span dir="ltr">{{ m.confession_father_phone }}</span>{% endif %}</div>{% endif %}
      </div>
    </div>
  {% else %}<div class="muted">مفيش أعضاء مسجلين لسه.</div>{% endfor %}
  </div>
</div>
</div></body></html>
"""


@app.get("/admin")
@require_admin
def admin_home():
    q = (request.args.get("q") or "").strip()
    conn = db()
    if q:
        like = "%" + q + "%"
        members = conn.all(
            "SELECT * FROM members WHERE name LIKE ? OR phone LIKE ? OR whatsapp LIKE ?"
            " OR church LIKE ? OR company LIKE ? ORDER BY name",
            (like,) * 5,
        )
    else:
        members = conn.all("SELECT * FROM members ORDER BY name")
    for m in members:
        m["created_at"] = fmt(m.get("created_at"))
    messages = conn.all("SELECT * FROM messages ORDER BY id DESC LIMIT 20")
    for m in messages:
        m["created_at"] = fmt(m.get("created_at"))
    total = len(conn.all("SELECT id FROM members"))
    return render_template_string(ADMIN_HTML, members=members, messages=messages,
                                  total=total, q=q)


@app.post("/admin/broadcast")
@require_admin
def admin_broadcast():
    title = (request.form.get("title") or "").strip()
    body = (request.form.get("body") or "").strip()
    if title or body:
        conn = db()
        conn.insert("messages", {"title": title, "body": body})
        conn.commit()
    return redirect("/admin")


@app.get("/admin/photo/<int:member_id>")
@require_admin
def admin_photo(member_id):
    row = db().one("SELECT photo FROM members WHERE id=?", (member_id,))
    if not row or not row["photo"]:
        return "", 404
    header, b64 = row["photo"].split(",", 1)
    mime = header.split(";")[0].replace("data:", "") or "image/jpeg"
    return send_file(io.BytesIO(base64.b64decode(b64)), mimetype=mime)


@app.get("/admin/export.csv")
@require_admin
def admin_export():
    rows = db().all("SELECT * FROM members ORDER BY name")
    cols = FIELDS + ["created_at"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["الاسم", "الهاتف", "واتساب", "تاريخ الميلاد", "الكود", "الشركة", "الوظيفة", "محل الإقامة",
                "المحافظة", "المدينة", "القرية", "الكنيسة", "أب الاعتراف",
                "هاتف أب الاعتراف", "ملاحظات", "تاريخ التسجيل"])
    for r in rows:
        w.writerow([fmt(r[c]) if c == "created_at" else r[c] for c in cols])
    data = buf.getvalue().encode("utf-8-sig")
    return send_file(io.BytesIO(data), mimetype="text/csv",
                     as_attachment=True, download_name="members.csv")


# ------------------------------------------------------------------ admin API (for the app)
def admin_pass_ok():
    given = request.headers.get("X-Admin-Pass", "")
    if not ADMIN_PASSWORD or not given:
        return False
    return hmac.compare_digest(given, ADMIN_PASSWORD)


@app.post("/api/admin/login")
def api_admin_login():
    data = request.get_json(silent=True) or {}
    given = (data.get("password") or "").strip()
    if not ADMIN_PASSWORD:
        return jsonify({"ok": False, "error": "مفيش باسورد متسجل على السيرفر"}), 500
    if not hmac.compare_digest(given, ADMIN_PASSWORD):
        return jsonify({"ok": False, "error": "الباسورد غلط"}), 401
    return jsonify({"ok": True})


@app.get("/api/admin/members")
def api_admin_members():
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    q = (request.args.get("q") or "").strip()
    conn = db()
    if q:
        like = "%" + q + "%"
        members = conn.all(
            "SELECT * FROM members WHERE name LIKE ? OR phone LIKE ? OR whatsapp LIKE ?"
            " OR church LIKE ? OR company LIKE ? ORDER BY name",
            (like,) * 5,
        )
    else:
        members = conn.all("SELECT * FROM members ORDER BY name")
    for m in members:
        m["created_at"] = fmt(m.get("created_at"))
        m["has_photo"] = bool(m.get("photo"))
        m.pop("photo", None)
        m.pop("token", None)
        m.pop("device_id", None)
    return jsonify({"ok": True, "members": members, "total": len(members)})


@app.get("/api/admin/photo/<int:member_id>")
def api_admin_photo(member_id):
    if not admin_pass_ok():
        return "", 401
    row = db().one("SELECT photo FROM members WHERE id=?", (member_id,))
    if not row or not row["photo"]:
        return "", 404
    header, b64 = row["photo"].split(",", 1)
    mime = header.split(";")[0].replace("data:", "") or "image/jpeg"
    return send_file(io.BytesIO(base64.b64decode(b64)), mimetype=mime)


@app.get("/api/message-photo/<int:message_id>")
def api_message_photo(message_id):
    if member_from_token() is None and not admin_pass_ok():
        return "", 401
    row = db().one("SELECT photo FROM messages WHERE id=?", (message_id,))
    if not row or not row["photo"]:
        return "", 404
    header, b64 = row["photo"].split(",", 1)
    mime = header.split(";")[0].replace("data:", "") or "image/jpeg"
    return send_file(io.BytesIO(base64.b64decode(b64)), mimetype=mime)


@app.post("/api/admin/broadcast")
def api_admin_broadcast():
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    body = (data.get("body") or "").strip()
    if not (title or body):
        return jsonify({"ok": False, "error": "اكتب عنوان أو رسالة"}), 400
    atype = (data.get("audience_type") or "all").strip()
    if atype not in ("all", "church", "governorate", "members"):
        atype = "all"
    avalue = (data.get("audience_value") or "").strip()
    if atype == "all":
        avalue = ""
    if atype in ("church", "governorate", "members") and not avalue:
        return jsonify({"ok": False, "error": "اختار المستلمين"}), 400
    try:
        send_ts = int(data.get("send_ts") or 0)
    except (TypeError, ValueError):
        send_ts = 0
    conn = db()
    conn.insert("messages", {"title": title, "body": body, "photo": clean_photo(data.get("photo")),
                             "audience_type": atype, "audience_value": avalue, "send_ts": send_ts})
    conn.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/update/<int:member_id>")
def api_admin_update(member_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    values = {f: (data.get(f) or "").strip() for f in FIELDS}
    if not values["name"]:
        return jsonify({"ok": False, "error": "الاسم مطلوب"}), 400
    photo = clean_photo(data.get("photo"))
    sets = ",".join("%s=?" % f for f in FIELDS)
    params = [values[f] for f in FIELDS]
    if photo:
        sets += ",photo=?"
        params.append(photo)
    conn = db()
    conn.run("UPDATE members SET " + sets + ",updated_at=CURRENT_TIMESTAMP WHERE id=?",
             params + [member_id])
    conn.commit()
    return jsonify({"ok": True})


@app.post("/api/contact")
def api_contact_send():
    member = member_from_token()
    if member is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    body = (data.get("body") or "").strip()[:2000]
    if not body:
        return jsonify({"ok": False, "error": "اكتب رسالتك الأول"}), 400
    conn = db()
    conn.run("INSERT INTO thread (member_id, sender, body) VALUES (?, 'member', ?)", (member["id"], body))
    conn.commit()
    return jsonify({"ok": True})


@app.get("/api/contact")
def api_contact_list():
    member = member_from_token()
    if member is None:
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    rows = db().all("SELECT id, sender, body, created_at FROM thread WHERE member_id=? ORDER BY id ASC LIMIT 200", (member["id"],))
    for r in rows:
        r["created_at"] = fmt(r.get("created_at"))
    return jsonify({"ok": True, "messages": rows})


@app.get("/api/admin/threads")
def api_admin_threads():
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    conn = db()
    rows = conn.all("""
        SELECT m.id AS member_id, COALESCE(m.name, '') AS name, m.phone AS phone,
               (SELECT MAX(t.id) FROM thread t WHERE t.member_id = m.id) AS last_id
        FROM members m
        ORDER BY COALESCE((SELECT MAX(t.id) FROM thread t WHERE t.member_id = m.id), 0) DESC, m.name ASC
        LIMIT 300
    """)
    out = []
    for r in rows:
        last = conn.one("SELECT body, created_at FROM thread WHERE id=?", (r["last_id"],)) or {} if r.get("last_id") else {}
        unread = conn.one("SELECT COUNT(*) AS c FROM thread WHERE member_id=? AND sender='member' AND read_by_admin=0", (r["member_id"],)) or {}
        out.append({
            "member_id": r["member_id"],
            "name": r["name"] or ("عضو " + str(r["member_id"])),
            "phone": r.get("phone") or "",
            "last": (last.get("body") or "")[:80],
            "created_at": fmt(last.get("created_at")),
            "unread": unread.get("c", 0),
        })
    return jsonify({"ok": True, "threads": out})


@app.get("/api/admin/thread/<int:member_id>")
def api_admin_thread(member_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    conn = db()
    rows = conn.all("SELECT id, sender, body, created_at FROM thread WHERE member_id=? ORDER BY id ASC LIMIT 300", (member_id,))
    for r in rows:
        r["created_at"] = fmt(r.get("created_at"))
    conn.run("UPDATE thread SET read_by_admin=1 WHERE member_id=? AND sender='member'", (member_id,))
    conn.commit()
    return jsonify({"ok": True, "messages": rows})


@app.post("/api/admin/thread/<int:member_id>")
def api_admin_thread_reply(member_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    body = (data.get("body") or "").strip()[:2000]
    if not body:
        return jsonify({"ok": False, "error": "اكتب الرد الأول"}), 400
    conn = db()
    conn.run("INSERT INTO thread (member_id, sender, body) VALUES (?, 'admin', ?)", (member_id, body))
    conn.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/thread-delete/<int:message_id>")
def api_admin_thread_delete(message_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    conn = db()
    conn.run("DELETE FROM thread WHERE id=?", (message_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/messages")
def api_admin_messages():
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    rows = db().all("SELECT id,title,body,created_at, CASE WHEN photo IS NULL OR photo='' THEN 0 ELSE 1 END AS has_photo FROM messages ORDER BY id DESC LIMIT 300")
    for r in rows:
        r["created_at"] = fmt(r.get("created_at"))
    return jsonify({"ok": True, "messages": rows})


@app.post("/api/admin/message-delete/<int:message_id>")
def api_admin_message_delete(message_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    conn = db()
    conn.run("DELETE FROM messages WHERE id=?", (message_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.post("/api/admin/delete/<int:member_id>")
def api_admin_delete(member_id):
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    conn = db()
    conn.run("DELETE FROM members WHERE id=?", (member_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.get("/api/admin/export")
def api_admin_export():
    if not admin_pass_ok():
        return jsonify({"ok": False, "error": "unauthorized"}), 401
    rows = db().all("SELECT * FROM members ORDER BY name")
    cols = FIELDS + ["created_at"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["الاسم", "الهاتف", "واتساب", "تاريخ الميلاد", "الكود", "الشركة", "الوظيفة", "محل الإقامة",
                "المحافظة", "المدينة", "القرية", "الكنيسة", "أب الاعتراف",
                "هاتف أب الاعتراف", "ملاحظات", "تاريخ التسجيل"])
    for r in rows:
        w.writerow([fmt(r[c]) if c == "created_at" else r[c] for c in cols])
    data = buf.getvalue().encode("utf-8-sig")
    return send_file(io.BytesIO(data), mimetype="text/csv",
                     as_attachment=True, download_name="members.csv")


@app.get("/")
def index():
    return redirect("/admin")


# =====================================================================
#  باقات النت  —  إضافة تانية على نفس السيرفر
#  كل الجداول بادئتها net_  وكل المسارات تحت /api/net
#  مفيش أي تعديل على مسارات أو جداول تطبيق الكنيسة.
# =====================================================================

NET_PBKDF2_ROUNDS = 120000
NET_MAX_TOPUP = 100000
NET_MIN_PASSWORD = 6

# الكتالوج الافتراضي (فودافون RED MEMBER — التفعيل برقم الموبايل بس)
# (الاسم، الوصف، السعر بالجنيه، المدة، العلامة)
NET_DEFAULT_PACKAGES = [
    ("باقة 30 جيجا + 4000 دقيقة لكل الشبكات", "", 450, "شهر", "جديدة"),
    ("باقة 40 جيجا", "4000 دقيقة لكل الشبكات", 530, "شهر", ""),
    ("باقة 50 جيجا", "5000 دقيقة لكل الشبكات", 580, "شهر", ""),
    ("باقة 60 جيجا", "6000 دقيقة لكل الشبكات", 630, "شهر", ""),
    ("باقة 70 جيجا", "7000 دقيقة لكل الشبكات", 680, "شهر", ""),
    ("باقة 85 جيجا", "8500 دقيقة لكل الشبكات", 730, "شهر", ""),
    ("باقة نت مفتوح طول الشهر (تشغيل نقطة اتصال)", "", 2000, "شهر", "نت مفتوح"),
]


def init_net_db():
    """بينشئ جداول تطبيق باقات النت لو مش موجودة (SQLite أو Postgres)."""
    conn = connect()
    pk = "SERIAL PRIMARY KEY" if conn.is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.run("""
        CREATE TABLE IF NOT EXISTS net_users (
            id %s,
            name TEXT DEFAULT '',
            phone TEXT DEFAULT '',
            password_hash TEXT DEFAULT '',
            balance INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            token TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """ % pk)
    conn.run("""
        CREATE TABLE IF NOT EXISTS net_packages (
            id %s,
            name TEXT DEFAULT '',
            description TEXT DEFAULT '',
            price INTEGER DEFAULT 0,
            duration TEXT DEFAULT 'شهر',
            tag TEXT DEFAULT '',
            active INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """ % pk)
    conn.run("""
        CREATE TABLE IF NOT EXISTS net_topups (
            id %s,
            user_id INTEGER,
            amount INTEGER DEFAULT 0,
            note TEXT DEFAULT '',
            photo TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            decided_at TIMESTAMP
        )
    """ % pk)
    conn.run("""
        CREATE TABLE IF NOT EXISTS net_orders (
            id %s,
            user_id INTEGER,
            package_id INTEGER,
            price INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            activation_date TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            decided_at TIMESTAMP
        )
    """ % pk)
    # ترقية بسيطة لو الجدول موجود من نسخة قديمة
    try:
        if conn.is_pg:
            pcols = [r["column_name"] for r in conn.all(
                "SELECT column_name FROM information_schema.columns WHERE table_name='net_packages'")]
        else:
            pcols = [r["name"] for r in conn.all("PRAGMA table_info(net_packages)")]
        if "tag" not in pcols:
            conn.run("ALTER TABLE net_packages ADD COLUMN tag TEXT DEFAULT ''")
            conn.commit()
    except Exception:
        try:
            conn.conn.rollback()
        except Exception:
            pass
    conn.commit()
    # فهارس بتساعد الاستعلامات وبتمنع تكرار الرقم
    for stmt in (
        "CREATE UNIQUE INDEX IF NOT EXISTS net_users_phone_idx ON net_users (phone)",
        "CREATE UNIQUE INDEX IF NOT EXISTS net_users_token_idx ON net_users (token)",
        "CREATE INDEX IF NOT EXISTS net_topups_user_idx ON net_topups (user_id)",
        "CREATE INDEX IF NOT EXISTS net_orders_user_idx ON net_orders (user_id)",
    ):
        try:
            conn.run(stmt)
            conn.commit()
        except Exception:
            try:
                conn.conn.rollback()
            except Exception:
                pass
    # الكتالوج الافتراضي — بيتحط مرة واحدة بس لو مفيش باقات
    try:
        row = conn.one("SELECT COUNT(*) AS c FROM net_packages")
        if int((row or {}).get("c") or 0) == 0:
            for name, desc, price, duration, tag in NET_DEFAULT_PACKAGES:
                conn.insert("net_packages", {"name": name, "description": desc, "price": price,
                                             "duration": duration, "tag": tag, "active": 1})
            conn.commit()
    except Exception:
        try:
            conn.conn.rollback()
        except Exception:
            pass
    conn.close()


init_net_db()


# ------------------------------------------------------------ helpers
def net_json():
    return request.get_json(silent=True) or {}


def net_clean_phone(raw):
    """بيرجع الرقم بأرقام بس (وبلاصقة + لو كانت مكتوبة)."""
    s = str(raw or "").strip()
    plus = s.startswith("+")
    digits = "".join(ch for ch in s if ch.isdigit())
    if not digits:
        return ""
    return ("+" + digits) if plus else digits


def net_phone_ok(phone):
    digits = phone[1:] if phone.startswith("+") else phone
    return 8 <= len(digits) <= 15


def net_int(value):
    """عدد صحيح أو None — بيرفض الكسور والنصوص الغريبة (الفلوس دايمًا integer)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == int(value) else None
    s = str(value).strip()
    if not s:
        return None
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def net_hash_password(password):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"),
                             NET_PBKDF2_ROUNDS)
    return "pbkdf2_sha256$%d$%s$%s" % (NET_PBKDF2_ROUNDS, salt, dk.hex())


def net_check_password(password, stored):
    try:
        algo, rounds, salt, hexhash = str(stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"),
                                 int(rounds))
        return hmac.compare_digest(dk.hex(), hexhash)
    except Exception:
        return False


def net_token_value():
    """التوكن بييجي في هيدر X-Net-Token، وأيضًا X-Member-Token (نفس الهيدر المسموح في CORS)."""
    tok = (request.headers.get("X-Net-Token") or request.headers.get("X-Member-Token") or "").strip()
    if not tok:
        tok = str(net_json().get("token") or request.args.get("token") or "").strip()
    return tok


def net_user():
    tok = net_token_value()
    if not tok:
        return None
    return db().one("SELECT * FROM net_users WHERE token=?", (tok,))


def net_active_user():
    u = net_user()
    if u is None:
        return None
    if (u.get("status") or "active") != "active":
        return None
    return u


def net_unauthorized():
    return jsonify({"ok": False, "error": "unauthorized"}), 401


def net_user_public(u):
    return {
        "id": u["id"],
        "name": u.get("name") or "",
        "phone": u.get("phone") or "",
        "balance": int(u.get("balance") or 0),
        "status": u.get("status") or "active",
        "created_at": fmt(u.get("created_at")),
    }


def net_pkg_public(p):
    return {
        "id": p["id"],
        "name": p.get("name") or "",
        "description": p.get("description") or "",
        "price": int(p.get("price") or 0),
        "duration": str(p.get("duration") or "شهر"),
        "tag": p.get("tag") or "",
        "active": 1 if int(p.get("active") or 0) else 0,
    }


def net_self_approval_blocked(owner_id):
    """مستخدم عنده توكن مايقدرش يوافق على طلبه هو، حتى لو معاه باسورد الأدمن."""
    u = net_user()
    if u is None:
        return False
    try:
        return int(u["id"]) == int(owner_id)
    except (TypeError, ValueError):
        return False


def net_rollback(conn):
    try:
        conn.conn.rollback()
    except Exception:
        pass


def net_pkg_from_body(data, partial=False):
    """بيقرأ بيانات الباقة من الطلب ويرجع (values, error)."""
    values = {}
    if not partial or "name" in data:
        name = (data.get("name") or "").strip()[:80]
        if not name:
            return None, "اسم الباقة مطلوب"
        values["name"] = name
    if not partial or "description" in data:
        values["description"] = (data.get("description") or "").strip()[:300]
    if not partial or "price" in data:
        price = net_int(data.get("price"))
        if price is None or price <= 0 or price > 1000000:
            return None, "السعر لازم يكون رقم صحيح أكبر من صفر"
        values["price"] = price
    if not partial or "duration" in data:
        duration = str(data.get("duration") or "شهر").strip()[:30]
        if not duration:
            duration = "شهر"
        values["duration"] = duration
    if not partial or "tag" in data:
        values["tag"] = (data.get("tag") or "").strip()[:20]
    if "active" in data:
        values["active"] = 1 if net_int(data.get("active")) else 0
    elif not partial:
        values["active"] = 1
    if not values:
        return None, "مفيش بيانات للتحديث"
    return values, None


# ------------------------------------------------------------ user API
@app.post("/api/net/register")
def net_register():
    data = net_json()
    name = (data.get("name") or "").strip()[:80]
    phone = net_clean_phone(data.get("phone"))
    password = str(data.get("password") or "")

    if not name:
        return jsonify({"ok": False, "error": "الاسم مطلوب"}), 400
    if not net_phone_ok(phone):
        return jsonify({"ok": False, "error": "رقم الموبايل مش صحيح"}), 400
    if len(password) < NET_MIN_PASSWORD:
        return jsonify({"ok": False, "error": "كلمة السر 6 حروف على الأقل"}), 400

    conn = db()
    if conn.one("SELECT id FROM net_users WHERE phone=?", (phone,)):
        return jsonify({"ok": False, "error": "الرقم ده مسجل قبل كده، جرّب تدخل"}), 409

    token = secrets.token_urlsafe(24)
    try:
        user_id = conn.insert("net_users", {
            "name": name,
            "phone": phone,
            "password_hash": net_hash_password(password),
            "balance": 0,
            "status": "active",
            "token": token,
        })
        conn.commit()
    except Exception:
        net_rollback(conn)
        return jsonify({"ok": False, "error": "الرقم ده مسجل قبل كده، جرّب تدخل"}), 409

    user = conn.one("SELECT * FROM net_users WHERE id=?", (user_id,))
    return jsonify({"ok": True, "token": token, "user": net_user_public(user)})


@app.post("/api/net/login")
def net_login():
    data = net_json()
    phone = net_clean_phone(data.get("phone"))
    password = str(data.get("password") or "")
    if not phone or not password:
        return jsonify({"ok": False, "error": "اكتب الرقم وكلمة السر"}), 400

    conn = db()
    user = conn.one("SELECT * FROM net_users WHERE phone=?", (phone,))
    if user is None or not net_check_password(password, user.get("password_hash")):
        return jsonify({"ok": False, "error": "الرقم أو كلمة السر غلط"}), 401
    if (user.get("status") or "active") != "active":
        return jsonify({"ok": False, "error": "الحساب موقوف، كلم الإدارة"}), 403

    token = user.get("token") or secrets.token_urlsafe(24)
    if token != user.get("token"):
        conn.run("UPDATE net_users SET token=? WHERE id=?", (token, user["id"]))
        conn.commit()
    return jsonify({"ok": True, "token": token, "user": net_user_public(user)})


@app.get("/api/net/me")
def net_me():
    user = net_user()
    if user is None:
        return net_unauthorized()
    return jsonify({"ok": True, "user": net_user_public(user)})


@app.get("/api/net/packages")
def net_packages_list():
    rows = db().all("SELECT * FROM net_packages WHERE active=1 ORDER BY price ASC, id ASC")
    return jsonify({"ok": True, "packages": [net_pkg_public(p) for p in rows]})


@app.post("/api/net/topup")
def net_topup_create():
    user = net_active_user()
    if user is None:
        return net_unauthorized()

    data = net_json()
    amount = net_int(data.get("amount"))
    if amount is None or amount <= 0:
        return jsonify({"ok": False, "error": "اكتب مبلغ صحيح بالجنيه"}), 400
    if amount > NET_MAX_TOPUP:
        return jsonify({"ok": False, "error": "المبلغ كبير أوي، كلم الإدارة"}), 400

    note = (data.get("note") or "").strip()[:300]
    photo = clean_photo(data.get("photo"))

    conn = db()
    topup_id = conn.insert("net_topups", {
        "user_id": user["id"],
        "amount": amount,
        "note": note,
        "photo": photo,
        "status": "pending",
    })
    conn.commit()
    return jsonify({"ok": True, "topup": {"id": topup_id, "amount": amount, "note": note,
                                          "status": "pending", "has_photo": 1 if photo else 0}})


@app.get("/api/net/topups")
def net_topups_mine():
    user = net_user()
    if user is None:
        return net_unauthorized()
    rows = db().all(
        "SELECT id, user_id, amount, note, status, created_at, decided_at,"
        " CASE WHEN photo IS NULL OR photo='' THEN 0 ELSE 1 END AS has_photo"
        " FROM net_topups WHERE user_id=? ORDER BY id DESC LIMIT 100", (user["id"],))
    for r in rows:
        r["amount"] = int(r.get("amount") or 0)
        r["created_at"] = fmt(r.get("created_at"))
        r["decided_at"] = fmt(r.get("decided_at"))
    return jsonify({"ok": True, "topups": rows})


@app.post("/api/net/order")
def net_order_create():
    user = net_active_user()
    if user is None:
        return net_unauthorized()

    data = net_json()
    package_id = net_int(data.get("package_id"))
    if package_id is None:
        return jsonify({"ok": False, "error": "اختار باقة الأول"}), 400

    conn = db()
    pkg = conn.one("SELECT * FROM net_packages WHERE id=? AND active=1", (package_id,))
    if pkg is None:
        return jsonify({"ok": False, "error": "الباقة دي مش متاحة دلوقتي"}), 404

    pending = conn.one(
        "SELECT id FROM net_orders WHERE user_id=? AND package_id=? AND status='pending'",
        (user["id"], package_id))
    if pending:
        return jsonify({"ok": False, "error": "عندك طلب على الباقة دي مستني الموافقة"}), 409

    order_id = conn.insert("net_orders", {
        "user_id": user["id"],
        "package_id": pkg["id"],
        "price": int(pkg.get("price") or 0),
        "status": "pending",
        "activation_date": "",
    })
    conn.commit()
    return jsonify({"ok": True, "order": {"id": order_id, "package_id": pkg["id"],
                                          "package_name": pkg.get("name") or "",
                                          "price": int(pkg.get("price") or 0),
                                          "status": "pending"}})


@app.get("/api/net/orders")
def net_orders_mine():
    user = net_user()
    if user is None:
        return net_unauthorized()
    rows = db().all(
        "SELECT o.id, o.user_id, o.package_id, o.price, o.status, o.activation_date,"
        " o.created_at, o.decided_at, p.name AS package_name, p.duration AS duration"
        " FROM net_orders o LEFT JOIN net_packages p ON p.id=o.package_id"
        " WHERE o.user_id=? ORDER BY o.id DESC LIMIT 100", (user["id"],))
    for r in rows:
        r["price"] = int(r.get("price") or 0)
        r["duration"] = str(r.get("duration") or "")
        r["created_at"] = fmt(r.get("created_at"))
        r["decided_at"] = fmt(r.get("decided_at"))
        if not r.get("package_name"):
            r["package_name"] = "باقة محذوفة"
    return jsonify({"ok": True, "orders": rows})


@app.get("/api/net/topup-photo/<int:topup_id>")
def net_topup_photo(topup_id):
    row = db().one("SELECT user_id, photo FROM net_topups WHERE id=?", (topup_id,))
    if row is None or not row.get("photo"):
        return "", 404
    if not admin_pass_ok():
        user = net_user()
        if user is None or int(user["id"]) != int(row["user_id"]):
            return "", 401
    header, b64 = row["photo"].split(",", 1)
    mime = header.split(";")[0].replace("data:", "") or "image/jpeg"
    return send_file(io.BytesIO(base64.b64decode(b64)), mimetype=mime)


# ------------------------------------------------------------ admin API
@app.post("/api/net/admin/login")
def net_admin_login():
    given = (net_json().get("password") or "").strip()
    if not ADMIN_PASSWORD:
        return jsonify({"ok": False, "error": "مفيش باسورد متسجل على السيرفر"}), 500
    if not hmac.compare_digest(given, ADMIN_PASSWORD):
        return jsonify({"ok": False, "error": "الباسورد غلط"}), 401
    return jsonify({"ok": True})


@app.get("/api/net/admin/users")
def net_admin_users():
    if not admin_pass_ok():
        return net_unauthorized()
    rows = db().all("SELECT id, name, phone, balance, status, created_at FROM net_users"
                    " ORDER BY id DESC LIMIT 500")
    out = []
    for r in rows:
        out.append({"id": r["id"], "name": r.get("name") or "", "phone": r.get("phone") or "",
                    "balance": int(r.get("balance") or 0),
                    "status": r.get("status") or "active",
                    "created_at": fmt(r.get("created_at"))})
    return jsonify({"ok": True, "users": out, "total": len(out)})


@app.get("/api/net/admin/topups")
def net_admin_topups():
    if not admin_pass_ok():
        return net_unauthorized()
    status = (request.args.get("status") or "").strip()
    sql = ("SELECT t.id, t.user_id, t.amount, t.note, t.status, t.created_at, t.decided_at,"
           " CASE WHEN t.photo IS NULL OR t.photo='' THEN 0 ELSE 1 END AS has_photo,"
           " u.name AS user_name, u.phone AS user_phone, u.balance AS user_balance"
           " FROM net_topups t LEFT JOIN net_users u ON u.id=t.user_id")
    params = ()
    if status in ("pending", "approved", "rejected"):
        sql += " WHERE t.status=?"
        params = (status,)
    sql += " ORDER BY CASE WHEN t.status='pending' THEN 0 ELSE 1 END, t.id DESC LIMIT 300"
    rows = db().all(sql, params)
    for r in rows:
        r["amount"] = int(r.get("amount") or 0)
        r["user_balance"] = int(r.get("user_balance") or 0)
        r["created_at"] = fmt(r.get("created_at"))
        r["decided_at"] = fmt(r.get("decided_at"))
    return jsonify({"ok": True, "topups": rows})


@app.post("/api/net/admin/topup/<int:topup_id>/approve")
def net_admin_topup_approve(topup_id):
    if not admin_pass_ok():
        return net_unauthorized()

    conn = db()
    row = conn.one("SELECT id, user_id, amount, status FROM net_topups WHERE id=?", (topup_id,))
    if row is None:
        return jsonify({"ok": False, "error": "الطلب مش موجود"}), 404
    if net_self_approval_blocked(row["user_id"]):
        return jsonify({"ok": False, "error": "مينفعش توافق على طلبك بنفسك"}), 403
    if (row.get("status") or "") != "pending":
        return jsonify({"ok": False, "error": "الطلب ده اتنفذ قبل كده"}), 409

    amount = int(row.get("amount") or 0)
    if amount <= 0:
        return jsonify({"ok": False, "error": "مبلغ الطلب غير صحيح"}), 409

    # 1) نقفل الطلب بشرط إنه لسه pending — ده اللي بيمنع التطبيق المزدوج
    cur = conn.run("UPDATE net_topups SET status='approved', decided_at=CURRENT_TIMESTAMP"
                   " WHERE id=? AND status='pending'", (topup_id,))
    if cur.rowcount != 1:
        net_rollback(conn)
        return jsonify({"ok": False, "error": "الطلب ده اتنفذ قبل كده"}), 409

    # 2) نضيف الرصيد في نفس المعاملة
    conn.run("UPDATE net_users SET balance = balance + ? WHERE id=?", (amount, row["user_id"]))
    try:
        conn.commit()
    except Exception:
        net_rollback(conn)
        return jsonify({"ok": False, "error": "حصل خطأ، جرب تاني"}), 500

    user = conn.one("SELECT balance FROM net_users WHERE id=?", (row["user_id"],))
    return jsonify({"ok": True, "topup_id": topup_id, "amount": amount,
                    "balance": int((user or {}).get("balance") or 
