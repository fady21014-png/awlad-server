# سيرفر «أولاد الكنيسة»

سيرفر صغير فيه:
- استقبال تسجيل الأعضاء من التطبيق (API)
- لوحة أدمن في المتصفح: تشوف الأعضاء، تبحث، تصدّر Excel، وتبعت رسالة للجميع
- قاعدة بيانات SQLite (ملف واحد) + صور الأعضاء

## تشغيله على جهازك للتجربة
```
pip install -r requirements.txt
ADMIN_PASSWORD=كلمتك python3 app.py
```
افتح: http://localhost:8000/admin

## النشر على Render (مجاني)
1. اعمل حساب على github.com وارفع مجلد `server` كله في مستودع (repository).
2. اعمل حساب على render.com واختار **New → Blueprint**، واربط المستودع.
3. Render هيقرا `render.yaml` ويظبط كل حاجة لوحده.
4. في إعدادات الخدمة، حدّد متغير `ADMIN_PASSWORD` بكلمة سر قوية.
5. بعد النشر هتاخد لينك زي `https://اسم-الخدمة.onrender.com` — ده اللي تحطه في التطبيق في الإعدادات.

ملاحظة: الخطة المجانية في Render بتنام بعد فترة خمول، فأول طلب بياخد كام ثانية يصحى. لو ده مزعج، خطة بـ7 دولار بتخليه صاحي على طول.

## النشر على سيرفر VPS
```
pip3 install -r requirements.txt
ADMIN_PASSWORD=كلمتك SECRET_KEY=سلسلة-عشوائية DATA_DIR=/var/lib/awlad gunicorn app:app --bind 0.0.0.0:8000
```
وحط nginx قدامه لو عايز HTTPS.

## واجهات الـ API
- `GET /health` — للتأكد إن السيرفر شغال
- `POST /api/register` — تسجيل/تحديث بيانات عضو (JSON، بيرجع `token`)
- `GET /api/messages` — رسايل الأدمن (هيدر `X-Member-Token`)
- `GET /api/me` — بيانات العضو نفسه

## اللوحة
- `/admin/login` — دخول بكلمة السر
- `/admin` — الأعضاء + إرسال رسالة للجميع
- `/admin/export.csv` — تصدير كل الأعضاء Excel
