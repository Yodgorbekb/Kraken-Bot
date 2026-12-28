# TortibOl Bot

TortibOl Bot — aiogram asosidagi media yuklab beruvchi Telegram bot. Ushbu versiyada katta fayllar **Telegram Local Bot API server** orqali, botning o'z tokeni bilan yuboriladi. Telethon userbot, telefon raqami, SMS/Telegram login kodi, 2FA paroli yoki shaxsiy akkaunt sessiyasi talab qilinmaydi.

## Asosiy imkoniyatlar

- **YouTube:** video sifatini tanlash va MP3 audio ajratib olish.
- **Instagram:** ochiq postlar, Reels, rasm/video va carousel uchun Cobalt (ixtiyoriy), gallery-dl va yt-dlp fallback oqimi. Login talab qiladigan private kontent ochilmaydi.
- **Facebook va Pinterest:** mavjud yuklash adapterlari va media yuborish oqimi.
- **Katta fayllar:** Local Bot API server orqali 1 900 MB gacha ilova limiti. Telegram Local Bot API'ning hujjatlashtirilgan yuqori chegarasi 2 000 MB.
- **Tillar:** birinchi `/start` bosilganda o'zbek, rus yoki ingliz tilini tanlash. Tanlamasa English standart til bo'ladi. Tanlov SQLite bazasida saqlanadi; keyin `/lang` bilan o'zgartirish mumkin.
- **Admin panel:** statistika, foydalanuvchilar, yuklashlar, majburiy obuna, kanal/admin boshqaruvi, e'lon yuborish, Local Bot API holati va Cobalt sozlamalari.
- **Navbat:** foydalanuvchilar o'rtasida navbatni adolatli taqsimlash, progress indikatori va qayta ishga tushganda eskirgan ishlarni tiklash/tozalash.

## Muhim: Local Bot API nimani o'zgartiradi?

Telegram'ning oddiy cloud Bot API serveri orqali bot odatda 50 MB gacha fayl yuklaydi. O'z serveringizdagi Local Bot API esa fayllarni 2 000 MB gacha yuklashga va fayllarni hajm cheklovisiz yuklab olishga ruxsat beradi. <https://core.telegram.org/bots/api#using-a-local-bot-api-server>

Bu userbot emas: media foydalanuvchiga **bot chatining o'zidan** yuboriladi. Foydalanuvchi bot bilan avval `/start` orqali suhbatni boshlagan bo'lishi kerak.

Local Bot API serverni ishga tushirish uchun `TELEGRAM_API_ID` va `TELEGRAM_API_HASH` kerak bo'ladi. Ularni Telegram'ning <https://my.telegram.org> ilova sozlamalaridan olish uchun Telegram akkauntiga kirish talab etiladi. Lekin bu identifikatorlar userbot sessiyasi emas: bot ishga tushganda shaxsiy akkauntga login qilmaydi, telefon raqami/kod/2FA so'ramaydi va shaxsiy akkaunt sessiyasini saqlamaydi. Bot API so'rovlari faqat `BOT_TOKEN` bilan bajariladi. Rasmiy server qo'llanmasi: <https://github.com/tdlib/telegram-bot-api#usage>.

## O'rnatish

### 1. Loyihani tayyorlash

```bash
cp .env.example .env
nano .env
```

`.env` ichiga quyidagilarni kiriting:

```dotenv
BOT_TOKEN=BotFather_token
ADMIN_IDS=telegram_user_id
BOT_USERNAME=@TortibOlBot

TELEGRAM_API_ID=your_api_id
TELEGRAM_API_HASH=your_api_hash
LOCAL_BOT_API_URL=http://127.0.0.1:8081
LOCAL_BOT_API_MAX_UPLOAD_MB=1900
LOCAL_BOT_API_CONCURRENCY=2
```

`TELEGRAM_API_ID` va `TELEGRAM_API_HASH` Local Bot API server jarayoniga kerak. Bot foydalanuvchi akkauntini ulash shart emas.

### 2. Bir martalik cloud Bot API'dan chiqish

Bot avval `https://api.telegram.org` serveridan foydalangan bo'lsa, Telegram rasmiy ko'rsatmasiga ko'ra lokal serverga o'tishdan oldin `logOut` metodini bir marta chaqirish kerak.

1. Eski bot jarayonini to'xtating.
2. `.env` ichida `BOT_TOKEN` to'g'ri ekanini tekshiring.
3. Quyidagi skriptni **faqat bir marta** ishga tushiring:

```bash
python scripts/logout_cloud_bot_api.py
```

Skript `LOGOUT` tasdig'ini so'raydi. Bu amal botni cloud Bot API serveridan chiqaradi; uni oddiy har bir restartda qayta ishga tushirmang.

### 3. Docker Compose orqali bot va Local Bot API serverini ishga tushirish

Docker va Docker Compose o'rnatilgan bo'lishi kerak:

```bash
docker compose up -d --build
docker compose logs -f bot
```

`docker-compose.yml` ikkita xizmatni ishga tushiradi:

- `telegram-bot-api` — Local Bot API server, `--local` rejimida.
- `bot` — TortibOl Bot dasturi.

Local Bot API server ma'lumotlari Docker volume'da, botning SQLite bazasi esa `./data`, yuklangan media esa `./downloads` papkalarida saqlanadi. Shu sababli mavjud loyihadagi standart `data/tortibol.sqlite3` bazasi va yuklamalar saqlanib qoladi. API server porti host kompyuterda faqat `127.0.0.1:8081` manziliga bog'langan; bot konteyneri esa ichki Docker tarmog'idagi `http://telegram-bot-api:8081` manzilidan foydalanadi.

To'xtatish:

```bash
docker compose down
```

`docker compose down -v` faqat Local Bot API serverining Docker volume ma'lumotlarini ham o'chiradi. Botning `./data` bazasi va `./downloads` fayllari host papkalarida qoladi; ularni qo'lda o'chirmang.

### 4. Botni Docker'siz, host tizimida ishlatish

Local Bot API konteynerini alohida ishga tushiring:

```bash
docker compose up -d telegram-bot-api
```

`.env` ichida `LOCAL_BOT_API_URL=http://127.0.0.1:8081` bo'lishi kerak. Keyin:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Tizimda FFmpeg va YouTube formatlarini to'liq olish uchun Node.js 22+ bo'lishi tavsiya qilinadi.

## Sozlamalar

| O'zgaruvchi | Vazifasi | Standart |
|---|---|---:|
| `BOT_TOKEN` | BotFather tokeni | Majburiy |
| `ADMIN_IDS` | Vergul bilan ajratilgan admin Telegram ID'lari | Bo'sh |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | Local Bot API server ilova identifikatorlari | Majburiy (Local API uchun) |
| `LOCAL_BOT_API_URL` | Bot foydalanadigan Local Bot API manzili | Bo'sh |
| `LOCAL_BOT_API_MAX_UPLOAD_MB` | Ilova ruxsat beradigan katta faylning maksimal hajmi | 1900 |
| `BOT_UPLOAD_LIMIT_MB` | Katta fayl yuborish oqimiga o'tish chegarasi | 49 |
| `MAX_DOWNLOAD_MB` | Bitta yuklab olinadigan fayl uchun limit | 1800 |
| `DOWNLOAD_WORKERS` | Parallel yuklash ishchilari | 3 |
| `METADATA_WORKERS` | Havola metadata tekshirish ishchilari | 6 |
| `LOCAL_BOT_API_CONCURRENCY` | Parallel katta fayl yuborish soni | 2 |
| `MIN_FREE_DISK_MB` | Diskda saqlanishi kerak bo'lgan minimal bo'sh joy | 512 |
| `DOWNLOAD_WAIT_SECONDS` | Disk joyi bo'shashishini kutish chegarasi | 60 |
| `SESSION_VAULT_KEY` | Sayt cookie'larini SQLite'da shifrlash kaliti | Bo'sh bo'lsa BOT_TOKEN'dan hosil qilinadi |
| `COBALT_API_URL` | Ixtiyoriy, o'zingiz boshqaradigan Cobalt API | Bo'sh |
| `COBALT_API_KEY` | Cobalt server API kaliti (kerak bo'lsa) | Bo'sh |

`LOCAL_BOT_API_MAX_UPLOAD_MB` 1 900 MB bilan cheklangan — bu Telegram hujjatlashtirgan 2 000 MB chegarasidan xavfsizroq zaxira qoldiradi. `MAX_DOWNLOAD_MB` ham server diskida joy yetarli bo'lishiga qarab moslanishi kerak.

## Til tanlash oqimi

- Birinchi `/start`: bot salomlashadi va til tugmalarini chiqaradi.
- Foydalanuvchi `O'zbekcha`, `Русский` yoki `English` ni tanlasa, tanlov bazaga yoziladi.
- Foydalanuvchi tugmani tanlamasdan havola yuborsa, xabarlar English tilida ko'rsatiladi.
- Keyingi `/start` da saqlangan til ishlatiladi. Tilni almashtirish uchun `/lang` buyrug'i mavjud.

## Admin panel

Bot bilan shaxsiy chatda `/admin` buyrug'ini yuboring.

- **Local Bot API server:** konfiguratsiyada URL bor-yo'qligini va katta fayl hajmi limitini ko'rsatadi. Serverning o'zi Docker Compose yoki alohida xizmat sifatida boshqariladi.
- **Instagram:** cookie boshqaruvi va public downloader uchun Cobalt sozlamalari.
- **YouTube / Facebook:** platforma cookie va tegishli sozlamalari.
- **Majburiy obuna / Kanallar / Adminlar:** kirish talablarini boshqarish.
- **Broadcast:** foydalanuvchilarga xabar yuborish.

## Ma'lumotlar va xavfsizlik

- Eski versiyadagi shifrlangan `telegram_userbot.session.v2` va akkaunt nomi sozlamalari yangi versiyaning ilk ishga tushishida bazadan olib tashlanadi. Boshqa foydalanuvchi/admin/kanal sozlamalari saqlanadi.
- Oldingi Telethon `.session` fayli kompyuteringizda qolgan bo'lsa, u yangi kod tomonidan ishlatilmaydi; uni qo'lda o'chiring. Avval ulangan shaxsiy akkaunt sessiyasini ham Telegram ilovasidagi **Settings → Devices** bo'limidan yakunlang.
- `.env`, cookie fayllari, SQLite bazasi, yuklangan media va Local Bot API ma'lumotlari repozitoriyga yuborilmasligi kerak.
- `SESSION_VAULT_KEY` qiymatini deploylar orasida bir xil saqlang; o'zgartirish cookie'larni qayta ochishga to'sqinlik qilishi mumkin.
- Instagram/Facebook/YouTube cookie'lari faqat tegishli platformadagi ruxsat etilgan kontentni olish uchun ishlatiladi. Private kontentga kirish yoki platforma cheklovlarini aylanib o'tish kafolatlanmaydi.
- Bot tokeni va API HASH'ni hech kimga yubormang va Git'ga commit qilmang.
- Local Bot API HTTP ishlatadi. Serverni internetga ochmang; masofadan foydalanish zarur bo'lsa, xavfsiz tarmoq va TLS reverse proxy bilan himoyalang.

## Tekshirish

```bash
python -m compileall -q app tests
python -m pytest -q
```

Yuklash va yuborish imkoniyati real Telegram bot tokeni, Local Bot API serveri va tarmoq sharoitiga bog'liq. Avval kichik fayl, keyin 50 MB dan katta test fayl bilan tekshiring.
