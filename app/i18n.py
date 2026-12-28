"""Uch tilli interfeys (uz, ru, en).

Kod matnlari o'zbekcha qoladi; Telegram'ga yuborilayotgan payt foydalanuvchi tiliga
tarjima qilinadi. Yangi matn qo'shsangiz, TEXTS ga ham qo'shing: kalit manba
kodidagi matn bilan aynan bir xil bo'lishi kerak.
"""
from __future__ import annotations

import html
import re
from contextvars import ContextVar

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.types import InlineKeyboardMarkup

LANGUAGES = {"uz": "🇺🇿 O'zbekcha", "ru": "🇷🇺 Русский", "en": "🇬🇧 English"}
current_user_id: ContextVar[int | None] = ContextVar("current_user_id", default=None)

# kalit (uz): (ru, en)
TEXTS: dict[str, tuple[str, str]] = {
    # start, help, obuna
    "Story yuklash uchun Instagram cookie kerak, hozir faol cookie yo'q. Admin paneldan cookie.txt ni yangilang.": (
        "Для загрузки Story нужны cookie Instagram, сейчас активных нет. Админ должен обновить cookie.txt.",
        "Instagram cookies are required for Stories and none are active. The admin needs to update cookie.txt."),
    "<b>TortibOl Bot</b> ga xush kelibsiz!\n\nYouTube, Instagram, Facebook yoki Pinterest media havolasini yuboring.\nTilni o'zgartirish: /lang": (
        "Добро пожаловать в <b>TortibOl Bot</b>!\n\nОтправьте ссылку на медиа из YouTube, Instagram, Facebook или Pinterest.\nСменить язык: /lang",
        "Welcome to <b>TortibOl Bot</b>!\n\nSend a media link from YouTube, Instagram, Facebook or Pinterest.\nChange language: /lang"),
    "YouTube havolasida sifat tanlaysiz. Instagram, Facebook va Pinterest media avtomatik yuklanadi. Til: /lang": (
        "Для ссылок YouTube вы выбираете качество. Медиа из Instagram, Facebook и Pinterest загружается автоматически. Язык: /lang",
        "For YouTube links you choose the quality. Instagram, Facebook and Pinterest media downloads automatically. Language: /lang"),
    "Tilni tanlang (ixtiyoriy). Tanlamasangiz, standart til English bo'ladi.": (
        "Выберите язык (необязательно). Если пропустить, языком по умолчанию будет English.",
        "Choose a language (optional). If you skip, English will be used by default."),
    "YouTube, Instagram, Facebook yoki Pinterest havolasini yuboring.": (
        "Отправьте ссылку YouTube, Instagram, Facebook или Pinterest.",
        "Send a YouTube, Instagram, Facebook or Pinterest link."),
    "Obunani tekshirish hozir ishlamayapti. Bot kanalga administrator qilib qo'shilganini tekshiring.": (
        "Проверка подписки сейчас не работает. Убедитесь, что бот добавлен администратором канала.",
        "Subscription check is not working right now. Make sure the bot is a channel administrator."),
    "<b>TortibOl Botdan foydalanish uchun kanallarimizga obuna bo'ling.</b>\nObuna bo'lgach, «Tekshirish» tugmasini bosing.": (
        "<b>Чтобы пользоваться TortibOl Bot, подпишитесь на наши каналы.</b>\nПосле подписки нажмите «Проверить».",
        "<b>Subscribe to our channels to use TortibOl Bot.</b>\nThen press “Check”."),
    "✅ Obunani tekshirish": ("✅ Проверить подписку", "✅ Check subscription"),
    "✅ Obuna tasdiqlandi.": ("✅ Подписка подтверждена.", "✅ Subscription confirmed."),
    "Rahmat! Endi media havolasini yuborishingiz mumkin.": ("Спасибо! Теперь можете отправить ссылку.", "Thank you! You can send a link now."),
    "Obuna tasdiqlanmadi yoki tekshiruv ishlamayapti.": ("Подписка не подтверждена или проверка не работает.", "Subscription not confirmed or the check is not working."),
    "Obuna holati tasdiqlanmadi.": ("Подписка не подтверждена.", "Subscription not confirmed."),
    "Avval majburiy obunani bajaring.": ("Сначала подпишитесь на каналы.", "Please subscribe to the channels first."),
    "Obuna talab qilinadi.": ("Требуется подписка.", "Subscription required."),
    # YouTube tugmalari va holatlar
    "Yuklash variantini tanlang:": ("Выберите вариант загрузки:", "Choose a download option:"),
    "Noma'lum kanal": ("Неизвестный канал", "Unknown channel"),
    "Noma'lum": ("Неизвестно", "Unknown"),
    "So'rov noto'g'ri.": ("Неверный запрос.", "Invalid request."),
    "Tanlov eskirgan. Havolani qayta yuboring.": ("Выбор устарел. Отправьте ссылку ещё раз.", "This choice has expired. Send the link again."),
    "Bu tugma siz uchun emas.": ("Эта кнопка не для вас.", "This button is not for you."),
    "Bu yuklash allaqachon navbatda.": ("Эта загрузка уже в очереди.", "This download is already queued."),
    "Bu sifat mavjud emas.": ("Это качество недоступно.", "This quality is not available."),
    "Yuklash varianti noto'g'ri.": ("Неверный вариант загрузки.", "Invalid download option."),
    "Navbatga qo'shildi.": ("Добавлено в очередь.", "Added to the queue."),
    "Havola tekshirilmoqda...": ("Проверяю ссылку...", "Checking the link..."),
    "YouTube media yuklanmoqda...": ("Загружаю с YouTube...", "Downloading from YouTube..."),
    "Instagram media avtomatik yuklanmoqda...": ("Загружаю с Instagram...", "Downloading from Instagram..."),
    "Instagram media yuklanmoqda...": ("Загружаю с Instagram...", "Downloading from Instagram..."),
    "Facebook media yuklanmoqda...": ("Загружаю с Facebook...", "Downloading from Facebook..."),
    "Pinterest media yuklanmoqda...": ("Загружаю с Pinterest...", "Downloading from Pinterest..."),
    "Telegram'ga yuborilmoqda...": ("Отправляю в Telegram...", "Sending to Telegram..."),
    "✅ Katta fayl yuborildi.": ("✅ Большой файл отправлен.", "✅ The large file has been sent."),
    "Katta fayl yuborish uchun Local Bot API server sozlanmagan yoki fayl limiti oshgan.": (
        "Local Bot API не настроен или превышен лимит размера файла.",
        "Local Bot API is not configured or the file exceeds its size limit."),
    "Katta Instagram faylini yuborish uchun Local Bot API server sozlanmagan yoki fayl hajmi belgilangan limitdan oshgan.": (
        "Local Bot API не настроен или превышен лимит размера Instagram-файла.",
        "Local Bot API is not configured or the Instagram file exceeds its size limit."),
    "Katta Facebook faylini yuborish uchun Local Bot API server sozlanmagan yoki fayl hajmi belgilangan limitdan oshgan.": (
        "Local Bot API не настроен или превышен лимит размера Facebook-файла.",
        "Local Bot API is not configured or the Facebook file exceeds its size limit."),
    "Katta Pinterest faylini yuborish uchun Local Bot API server sozlanmagan yoki fayl hajmi belgilangan limitdan oshgan.": (
        "Local Bot API не настроен или превышен лимит размера Pinterest-файла.",
        "Local Bot API is not configured or the Pinterest file exceeds its size limit."),
    "Telegram Local Bot API orqali media yuborilmadi. Server holati va fayl hajmini tekshiring.": (
        "Не удалось отправить медиа через Local Bot API. Проверьте сервер и размер файла.",
        "Could not send media through Local Bot API. Check the server and file size."),
    "Bu platforma hozircha qo'llab-quvvatlanmaydi.": ("Эта платформа пока не поддерживается.", "This platform is not supported yet."),
    "Havolani tekshirishda xatolik yuz berdi. Keyinroq qayta urinib ko'ring.": ("Не удалось проверить ссылку. Попробуйте позже.", "Could not check the link. Try again later."),
    # umumiy xatolar va navbat
    "Yuklashda xatolik yuz berdi. Qayta urinib ko'ring.": ("Ошибка загрузки. Попробуйте ещё раз.", "Download failed. Please try again."),
    "Yuklashda xatolik yuz berdi.": ("Ошибка загрузки.", "Download failed."),
    "Yuklash xizmati qayta ishga tushirilmoqda.": ("Сервис загрузки перезапускается.", "The download service is restarting."),
    "Diskda yetarli bo'sh joy yo'q. Vaqtinchalik fayllarni tozalang yoki MAX_DOWNLOAD_MB/MIN_FREE_DISK_MB qiymatlarini tekshiring.": (
        "На сервере не хватает места. Попробуйте позже.", "The server is low on disk space. Try again later."),
    "Disk bo'sh joyini tekshirib bo'lmadi.": ("Не удалось проверить место на диске.", "Could not check free disk space."),
    # Instagram
    "Instagram postidan yuboriladigan media topilmadi.": ("В посте Instagram не найдено медиа.", "No media found in the Instagram post."),
    "Admin paneldan yangi cookie.txt yuklang.": ("Загрузите новый cookie.txt в админ-панели.", "Upload a new cookie.txt in the admin panel."),
    "Instagram mediasini hozircha yuklab bo'lmadi. Keyinroq qayta urinib ko'ring.": ("Пока не удалось загрузить из Instagram. Попробуйте позже.", "Could not download from Instagram right now. Try again later."),
    "Instagram media yuklashda xatolik yuz berdi.": ("Ошибка загрузки из Instagram.", "Instagram download failed."),
    "Instagram cookie muddati tugagan.": ("Срок cookie Instagram истёк.", "The Instagram cookie has expired."),
    "Instagram cookie eskirgan yoki akkaunt sessiyasi tugagan.": ("Сессия Instagram истекла.", "The Instagram session has expired."),
    "Instagram cookie eskirgan.": ("Cookie Instagram устарел.", "The Instagram cookie is outdated."),
    "Instagram akkauntda tasdiqlash (challenge/checkpoint) talab qildi.": ("Instagram требует подтверждения аккаунта.", "Instagram requires account verification."),
    "Instagram mediasini olishning imkoni bo'lmadi. Havola ochiqligini yoki post mavjudligini tekshiring.": (
        "Не удалось получить медиа Instagram. Проверьте, что пост открыт и существует.", "Could not get the Instagram media. Check that the post is public and exists."),
    "Instagram foydalanuvchi yoki Story identifikatorini topmadi. Havola noto'g'ri, Story muddati tugagan yoki akkauntga kirish cheklangan bo'lishi mumkin.": (
        "Instagram не нашёл пользователя или Story. Возможно, ссылка неверна, Story истекла или доступ ограничен.",
        "Instagram could not find the user or Story. The link may be wrong, the Story expired or access restricted."),
    "Instagram vaqtincha so'rovlarni chekladi. Keyinroq qayta urinib ko'ring.": ("Instagram временно ограничил запросы. Попробуйте позже.", "Instagram is limiting requests. Try again later."),
    "Bu Instagram havola turi hozircha qo'llab-quvvatlanmaydi.": ("Этот тип ссылки Instagram пока не поддерживается.", "This type of Instagram link is not supported yet."),
    "Instagram havolasi noto'g'ri.": ("Неверная ссылка Instagram.", "Invalid Instagram link."),
    "Instagram media olinmadi. U o'chirilgan bo'lishi yoki Instagram login/ruxsat talab qilishi mumkin.": (
        "Не удалось получить медиа Instagram. Возможно, оно удалено или требует входа.", "Could not get the Instagram media. It may be deleted or require login."),
    "Instagram bu havolaga kirishni rad etdi. Post yopiq (private), o'chirilgan yoki akkaunt ko'ra olmaydigan bo'lishi mumkin.": (
        "Instagram отказал в доступе. Пост может быть закрытым или удалённым.", "Instagram denied access. The post may be private or deleted."),
    "Instagram serveri so'rovni rad etdi (401/403). Bu postda video yo'q degani emas: Instagram login talab qilayotgan yoki so'rovni vaqtincha cheklayotgan bo'lishi mumkin. Private yoki login talab qiladigan kontentni bu rejim yuklay olmaydi; ochiq havolani keyinroq qayta sinab ko'ring.": (
        "Instagram отклонил запрос (401/403): возможно, нужен вход или действует временное ограничение. Закрытый контент в этом режиме недоступен.",
        "Instagram rejected the request (401/403): login may be required or requests are limited. Private content is not available in this mode."),
    "Instagram ayrim carousel slaydlarini bermadi. Quyida muvaffaqiyatli yuklangan ochiq elementlar yuborildi.": (
        "Instagram отдал не все слайды. Отправлены те, что удалось загрузить.", "Instagram did not return every slide. The downloaded ones were sent."),
    "Instagram yuklashi 5 daqiqalik vaqt limitiga yetdi. Keyinroq qayta urinib ko'ring.": ("Загрузка из Instagram превысила 5 минут. Попробуйте позже.", "The Instagram download exceeded 5 minutes. Try again later."),
    "Instagram media olinmadi. Post mavjudligini va ruxsatlarni tekshiring.": ("Не удалось получить медиа Instagram. Проверьте пост и доступ.", "Could not get the Instagram media. Check the post and permissions."),
    "Instagram media hajmi belgilangan umumiy limitdan katta.": ("Медиа Instagram больше допустимого размера.", "The Instagram media exceeds the size limit."),
    "Instagram videosi belgilangan hajm limitidan katta.": ("Видео Instagram больше допустимого размера.", "The Instagram video exceeds the size limit."),
    # Facebook
    "Facebook havolasidan yuboriladigan media topilmadi.": ("По ссылке Facebook не найдено медиа.", "No media found at the Facebook link."),
    "Facebook mediasini yuklashda xatolik yuz berdi.": ("Ошибка загрузки из Facebook.", "Facebook download failed."),
    "Facebook mediasini yuklab olishning imkoni bo'lmadi. Havola ochiq (public) ekanligini tekshiring.": (
        "Не удалось загрузить из Facebook. Проверьте, что ссылка открытая.", "Could not download from Facebook. Check that the link is public."),
    "Facebook havolasi juda ko'p marta yo'naltirildi.": ("Слишком много перенаправлений по ссылке Facebook.", "The Facebook link redirected too many times."),
    "Facebook bu havolaga kirishga ruxsat bermadi. Post yopiq (private), guruh ichida yoki login talab qiladigan bo'lishi mumkin.": (
        "Facebook отказал в доступе. Пост может быть закрытым или в группе.", "Facebook denied access. The post may be private or inside a group."),
    "Facebook havolasi noto'g'ri.": ("Неверная ссылка Facebook.", "Invalid Facebook link."),
    "Postning faqat asosiy rasmi olindi.": ("Получена только главная картинка поста.", "Only the main image of the post was retrieved."),
    "Facebook mediasini olib bo'lmadi.": ("Не удалось получить медиа Facebook.", "Could not get the Facebook media."),
    "Facebook media hajmi belgilangan limitdan katta.": ("Медиа Facebook больше допустимого размера.", "The Facebook media exceeds the size limit."),
    # Pinterest
    "Pinterest havolasidan yuboriladigan media topilmadi.": ("По ссылке Pinterest не найдено медиа.", "No media found at the Pinterest link."),
    "Pinterest mediasini yuklashda xatolik yuz berdi.": ("Ошибка загрузки из Pinterest.", "Pinterest download failed."),
    "Pinterest mediasini yuklab olishning imkoni bo'lmadi.": ("Не удалось загрузить из Pinterest.", "Could not download from Pinterest."),
    "Pinterest bu havolaga cookiesiz kirishga ruxsat bermadi yoki Pin topilmadi. Havola ochiq (public) ekanligini tekshiring.": (
        "Pin не найден или закрыт. Проверьте, что ссылка открытая.", "The Pin was not found or is restricted. Check that the link is public."),
    "Pinterest havolasi noto'g'ri.": ("Неверная ссылка Pinterest.", "Invalid Pinterest link."),
    "Pinterest mediasini cookiesiz olib bo'lmadi.": ("Не удалось получить медиа Pinterest.", "Could not get the Pinterest media."),
    "Pinterest media hajmi belgilangan limitdan katta.": ("Медиа Pinterest больше допустимого размера.", "The Pinterest media exceeds the size limit."),
    # YouTube xatolari
    "Videoni yuklab olishda xatolik yuz berdi. Havolani qayta yuborib ko'ring.": ("Ошибка загрузки видео. Отправьте ссылку ещё раз.", "Video download failed. Send the link again."),
    "YouTube ma'lumotini olish imkoni bo'lmadi. Keyinroq qayta urinib ko'ring.": ("Не удалось получить данные YouTube. Попробуйте позже.", "Could not get YouTube data. Try again later."),
    "YouTube ma'lumotini olish imkoni bo'lmadi.": ("Не удалось получить данные YouTube.", "Could not get YouTube data."),
    "Audioni ajratib olishda xatolik yuz berdi. FFmpeg o'rnatilganini tekshiring.": ("Не удалось извлечь аудио.", "Could not extract the audio."),
    "Audioni MP3 formatga ajratish uchun FFmpeg o'rnatilmagan.": ("Извлечение MP3 сейчас недоступно.", "MP3 extraction is not available right now."),
    "Jonli efir (live stream) hozircha yuklab olinmaydi.": ("Прямые эфиры пока не загружаются.", "Live streams cannot be downloaded yet."),
    "YouTube bu video uchun cookie yoki avtorizatsiya so'rayapti.": ("YouTube требует входа для этого видео.", "YouTube requires sign-in for this video."),
    "Tanlangan format yoki kodek YouTube'da hozir mavjud emas.": ("Выбранный формат сейчас недоступен на YouTube.", "The selected format is not available on YouTube right now."),
    "Hozircha faqat YouTube havolalari qo'llab-quvvatlanadi.": ("Поддерживаются только ссылки YouTube.", "Only YouTube links are supported here."),
    "Hozircha bitta video havolasini yuboring.": ("Отправьте ссылку на одно видео.", "Send a link to a single video."),
    "YouTube video formatlari topilmadi. Birozdan keyin qayta urinib ko'ring.": ("Форматы видео не найдены. Попробуйте чуть позже.", "No video formats found. Try again shortly."),
    "Yuklangan media fayli topilmadi.": ("Загруженный файл не найден.", "The downloaded file was not found."),
    "Noto'g'ri YouTube havolasi.": ("Неверная ссылка YouTube.", "Invalid YouTube link."),
    "Fayl belgilangan hajm limitidan katta.": ("Файл больше допустимого размера.", "The file exceeds the size limit."),
    "Yuklangan video fayli bo'sh.": ("Загруженное видео пустое.", "The downloaded video is empty."),
    "Yakuniy fayl belgilangan hajm limitidan katta.": ("Итоговый файл больше допустимого размера.", "The final file exceeds the size limit."),
    "Yuklangan audio fayli bo'sh.": ("Загруженное аудио пустое.", "The downloaded audio is empty."),
    "Audio fayli belgilangan hajm limitidan katta.": ("Аудиофайл больше допустимого размера.", "The audio file exceeds the size limit."),
}

PATTERNS: tuple[tuple[re.Pattern, str, str], ...] = (
    (re.compile(r"(\d+) ta (Facebook |Pinterest )?media Telegram'ga yuborilmoqda\.\.\."),
     r"Отправляю в Telegram: \1 \2медиа...", r"Sending \1 \2media to Telegram..."),
    (re.compile(r"(?:Media|Video) davomiyligi limitdan uzun\. Hozirgi limit: (\d+) daqiqa\."),
     r"Слишком длинное видео. Лимит: \1 мин.", r"The video is too long. Limit: \1 min."),
)


def translate(text: str, lang: str) -> str:
    if lang not in ("ru", "en") or not text:
        return text
    index = 0 if lang == "ru" else 1
    for pattern, ru, en in PATTERNS:
        text = pattern.sub(ru if lang == "ru" else en, text)
    # Uzun iboralar avval: qisqasi uzunning ichini buzmasligi uchun.
    for source in sorted(TEXTS, key=len, reverse=True):
        target = TEXTS[source][index]
        text = text.replace(source, target)
        escaped = html.escape(source)
        if escaped != source:
            text = text.replace(escaped, html.escape(target))
    return text


class LanguageStore:
    def __init__(self, database) -> None:
        self.database = database
        self._cache: dict[int, str] = {}

    async def get(self, user_id: int) -> str:
        if user_id not in self._cache:
            saved = await self.database.get_setting(f"lang:{user_id}", "")
            self._cache[user_id] = saved if saved in LANGUAGES else "en"
        return self._cache[user_id]

    async def is_selected(self, user_id: int) -> bool:
        saved = await self.database.get_setting(f"lang:{user_id}", "")
        return saved in LANGUAGES

    async def set(self, user_id: int, lang: str) -> None:
        if lang not in LANGUAGES:
            raise ValueError("Unsupported language code")
        await self.database.set_setting(f"lang:{user_id}", lang)
        self._cache[user_id] = lang


class CurrentUserMiddleware(BaseMiddleware):
    """Callback javoblarida chat_id yo'q, shuning uchun foydalanuvchini eslab qoladi."""

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        token = current_user_id.set(user.id if user else None)
        try:
            return await handler(event, data)
        finally:
            current_user_id.reset(token)


class TranslateMiddleware(BaseRequestMiddleware):
    """Chiqayotgan har bir xabar, izoh va tugmani tarjima qiladi."""

    def __init__(self, store: LanguageStore, bot_username: str = "") -> None:
        self.store = store
        self.brand = "@" + bot_username.lstrip("@") if bot_username.strip("@ ") else ""

    async def __call__(self, make_request, bot, method):
        chat_id = getattr(method, "chat_id", None)
        # Musbat chat_id = shaxsiy chat (navbatdagi ishlar ham shu orqali aniqlanadi).
        user_id = chat_id if isinstance(chat_id, int) and chat_id > 0 else current_user_id.get()
        lang = await self.store.get(user_id) if user_id else "en"
        def render(value: str) -> str:
            value = translate(value, lang)
            if self.brand:
                for old, new in (
                    ("TortibOl Botdan", f"{self.brand} botidan"),
                    ("TortibOl Bot", self.brand),
                    ("TortibOl |", f"{self.brand} |"),
                ):
                    value = value.replace(old, new)
            return value

        update = {}
        for field in ("text", "caption"):
            value = getattr(method, field, None)
            if isinstance(value, str) and render(value) != value:
                update[field] = render(value)
        markup = getattr(method, "reply_markup", None)
        if lang != "uz" and isinstance(markup, InlineKeyboardMarkup):
            update["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
                [button.model_copy(update={"text": translate(button.text, lang)}) for button in row]
                for row in markup.inline_keyboard
            ])
        if update:
            method = method.model_copy(update=update)
        return await make_request(bot, method)
