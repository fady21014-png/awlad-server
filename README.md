# سيرفر «أولاد الكنيسة»

سيرفر صغير فيه:
- استقبال تسجيل الأعضاء من التطبيق (API)
- لوحة أدمن في المتصفح: تشوف الأعضاء، تبحث، تصدّر Excel، وتبعت رسالة للجميع
- بيشتغل على قاعدة بيانات دائمة (Supabase / Postgres) أو SQLite محليًا

## 1) قاعدة البيانات (Supabase — مجانية)
1. اعمل حساب على supabase.com واختار **New project**.
2. اسم المشروع أي حاجة، وحدد **Database Password** واحفظها.
3. استنى دقيقتين لحد ما المشروع يجهز.
4. من المشروع: **Connect** → اختار **Session pooler** → انسخ الرابط (URI).
   - مهم: استخدم Session pooler مش Direct connection، لأن الاتصال المباشر بيشتغل على IPv6 بس.
5. بدّل `[YOUR-PASSWORD]` في الرابط بكلمة السر اللي حفظتها.

الرابط هيبقى شكله كده:
```
postgresql://postgres.xxxx:كلمة-السر@aws-0-eu-central-1.pooler.supabase.com:5432/postgres
```

السيرفر بيعمل الجداول لوحده أول مرة بيشتغل، مش محتاج تعمل أي SQL.

## 2) النشر على Render (مجاني)
1. ارفع ملفات المجلد ده في مستودع على GitHub.
2. render.com → **New → Blueprint** → اختار المستودع → **Apply**.
3. في إعدادات الخدمة → **Environment**، ضيف:
   - `ADMIN_PASSWORD` = كلمة سر قوية للوحة الأدمن
   - `DATABASE_URL` = رابط Supabase من الخطوة اللي فوق
4. بعد النشر هتاخد لينك زي `https://اسم-الخدمة.onrender.com`.
5. حط اللينك ده في التطبيق: الإعدادات → عنوان السيرفر → اختبار → حفظ.

ملاحظة: الخطة المجانية في Render بتنام بعد خمول، فأول طلب بعد فترة سكون بياخد كام ثانية. البيانات نفسها محفوظة في Supabase ومش بتتأثر.

## 3) تشغيل محلي للتجربة
```
pip install -r requirements.txt
ADMIN_PASSWORD=كلمتك python3 app.py
```
أو على قاعدة البيانات الحقيقية:
```
DATABASE_URL="postgresql://..." ADMIN_PASSWORD=كلمتك python3 app.py
```

## واجهات الـ API
- `GET /health` — للتأكد إن السيرفر شغال
- `POST /api/register` — تسجيل/تحديث بيانات عضو (JSON، بيرجع `token`)
- `GET /api/messages` — رسايل الأدمن (هيدر `X-Member-Token`)
- `GET /api/me` — بيانات العضو نفسه

## اللوحة
- `/admin/login` — دخول بكلمة السر
- `/admin` — الأعضاء + إرسال رسالة للجميع
- `/admin/export.csv` — تصدير كل الأعضاء Excel
