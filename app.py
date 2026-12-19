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
DOWNLOAD_HTML = """
<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>أولاد الكنيسة — تحميل التطبيق</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,"Segoe UI",Tahoma,Arial,sans-serif;background:#0f1115;color:#e8eaed;
     display:flex;justify-content:center;padding:26px 16px 40px}
.wrap{width:100%;max-width:430px}
.hd{text-align:center;margin-bottom:22px}
.hd .ic{width:74px;height:74px;border-radius:22px;background:linear-gradient(145deg,#4f8cff,#2f6ae0);
        display:flex;align-items:center;justify-content:center;font-size:34px;margin:0 auto 12px}
h1{font-size:21px;margin:0 0 6px}
.sub{color:#9aa3b2;font-size:13px;line-height:1.7}
.btn{display:block;width:100%;text-align:center;padding:17px;border-radius:15px;
     background:#4f8cff;color:#fff;font-size:17px;font-weight:600;text-decoration:none;margin:20px 0 8px}
.btn:active{background:#3f78e0}
.small{text-align:center;color:#9aa3b2;font-size:12px}
.card{background:#171a21;border:1px solid #252a34;border-radius:16px;padding:16px;margin-top:16px}
.card h2{font-size:15px;margin:0 0 12px}
.step{display:flex;gap:11px;margin-bottom:13px;font-size:13.5px;line-height:1.6;color:#d7dbe2}
.num{flex:0 0 24px;width:24px;height:24px;border-radius:50%;background:rgba(79,140,255,.16);
     color:#4f8cff;font-size:12.5px;display:flex;align-items:center;justify-content:center;font-weight:700}
.warn{background:rgba(245,165,36,.1);border:1px solid rgba(245,165,36,.3);border-radius:12px;
      padding:11px 13px;font-size:12.5px;line-height:1.7;color:#f5c06a;margin-top:14px}
.qr{text-align:center;margin-top:18px}
.qr img{background:#fff;padding:10px;border-radius:14px;width:170px;height:170px}
.qr div{color:#9aa3b2;font-size:12px;margin-top:8px;word-break:break-all}
.ft{text-align:center;color:#5d6470;font-size:11.5px;margin-top:22px}
</style></head><body><div class="wrap">
<div class="hd">
  <div class="ic">⛪</div>
  <h1>أولاد الكنيسة</h1>
  <div class="sub">تطبيق سجل الكروت والرسائل<br>نزّله مرة واحدة وخلاص</div>
</div>
<a class="btn" href="/download/apk">حمّل التطبيق</a>
<div class="small">الحجم حوالي ٣٠٠ كيلو — ثواني وينزل</div>

<div class="card">
  <h2>خطوات التثبيت</h2>
  <div class="step"><span class="num">١</span><span>دوس «حمّل التطبيق» فوق، واستنى التحميل يخلص.</span></div>
  <div class="step"><span class="num">٢</span><span>افتح الملف من شريط التحميلات أو من مجلد Downloads.</span></div>
  <div class="step"><span class="num">٣</span><span>لو ظهرلك «التثبيت محظور»، دوس «الإعدادات» ← «السماح من هذا المصدر» ← ارجع ودوس تثبيت.</span></div>
  <div class="step"><span class="num">٤</span><span>افتح التطبيق، اختار «أنا عضو»، واملأ بياناتك مرة واحدة.</span></div>
  <div class="warn">أندرويد ممكن يحذّرك إن التطبيق مش من متجر جوجل. ده طبيعي لأي تطبيق خاص، والتحذير مش معناه إن فيه مشكلة — دوس «تثبيت مع ذلك».</div>
</div>

<div class="qr">
  <img src="https://api.qrserver.com/v1/create-qr-code/?size=340x340&margin=0&data={{URL}}" alt="QR">
  <div>{{URL}}</div>
</div>
<div class="ft">أولاد الكنيسة</div>
</div></body></html>
"""


@app.get("/download")
def download_page():
    base = request.host_url.rstrip("/")
    return render_template_string(DOWNLOAD_HTML.replace("{{URL}}", base + "/download"))


@app.get("/download/apk")
def download_apk():
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("awlad-alkanisa.apk", "awlad.apk"):
        path = os.path.join(here, name)
        if os.path.exists(path):
            return send_file(path, mimetype="application/vnd.android.package-archive",
                             as_attachment=True, download_name="awlad-alkanisa.apk")
    return ("ملف التطبيق لسه ما اترفعش على السيرفر. ارفع awlad-alkanisa.apk جنب app.py.", 404)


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


if __name__ == "__main__":
    if not ADMIN_PASSWORD:
        print("⚠️  مفيش ADMIN_PASSWORD — اللوحة مش هتفتح.")
    port = int(os.environ.get("PORT", 8000))
    print("السيرفر شغال على http://localhost:%d  (قاعدة البيانات: %s)"
          % (port, "Postgres" if USE_PG else "SQLite"))
    app.run(host="0.0.0.0", port=port, debug=False)
