# راه‌اندازی نهایی InstaBox

## وضعیت استقرار

این پروژه روی InstaBox با Python virtualenv و systemd اجرا می‌شود. برای این روش نیازی به Dockerfile یا redeploy.sh نیست.

مسیر پروژه: `/data/home/app`
محیط Python: `/data/home/venv`
سرویس ربات: `jesus.service`
سرویس به‌روزرسانی: `jesus-update.service`
تایمر به‌روزرسانی: `jesus-update.timer`

## نصب اولیه

در ترمینال InstaBox:

```bash
cd /data/home/app
 git pull --ff-only origin main
bash instabox_autodeploy.sh install
```

دستور را بهتر است به شکل زیر و بدون فاصله اضافی ابتدای خط دوم وارد کنید:

```bash
cd /data/home/app && git pull --ff-only origin main && bash instabox_autodeploy.sh install
```

## درخواست رمز sudo

هنگام نمایش پیام زیر:

`[sudo] password for user:`

رمز عبور لینوکس حساب `user` را وارد کنید و Enter بزنید. هنگام تایپ رمز هیچ کاراکتری نمایش داده نمی‌شود؛ این طبیعی است.

این رمز، رمز Telegram، Bot Token، API Hash یا رمز دیتابیس نیست.

اگر رمز لینوکس را ندارید یا حساب اجازه sudo ندارد، با Ctrl+C خارج شوید و از مدیر InstaBox بخواهید دسترسی sudo لازم را برای حساب `user` فعال کند. نصب systemd و تنظیم مجوز ری‌استارت بدون دسترسی مدیر سیستم ممکن نیست.

## بررسی نصب

پس از پایان موفق نصب:

```bash
bash /data/home/app/instabox_autodeploy.sh status
```

تایمر باید فعال باشد و زمان اجرای بعدی را نشان دهد. سرویس `jesus.service` نیز باید active باشد.

## روش کار پس از نصب

- تایمر هر ۲ دقیقه شاخه main در GitHub را بررسی می‌کند.
- با انتشار commit جدید، کد دریافت می‌شود.
- در صورت نیاز وابستگی‌های Python نصب می‌شوند.
- سرویس ری‌استارت و پاسخ HTTP بررسی می‌شود.
- در صورت شکست بررسی syntax، نصب وابستگی یا سلامت سرویس، کد به revision قبلی برمی‌گردد.
- اگر روی هاست تغییر محلی یا فایل untracked وجود داشته باشد، updater برای جلوگیری از حذف اطلاعات متوقف می‌شود.

برای اعمال تغییرات آینده، تغییرات باید در شاخه `main` مخزن GitHub منتشر شوند. صرفاً ویرایش فایل روی کامپیوتر، بدون commit و push، باعث تغییر هاست نمی‌شود.

## نکته درباره Docker

خطای `failed to read dockerfile: open Dockerfile: no such file or directory` هنگام اجرای Docker از مسیر `/opt` مربوط به مسیر کاری اشتباه یا روش استقرار اشتباه است. مسیر اجرای ربات InstaBox این پروژه `/data/home/app` است و نصب‌کننده از virtualenv و systemd استفاده می‌کند.
