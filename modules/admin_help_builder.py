"""قالب‌بندی و ساخت بخش «دستورات ادمین» راهنمای روباه مطابق استانداردهای سروش پلاس.

- b = متن مشخص‌شده Bold باشد (MessageEntityBold)
- n = دستور داخل نقل‌قول سروش‌پلاس باشد (MessageEntityBlockquote تک‌خطی)
- n2 = دو دستور مرتبط داخل یک نقل‌قول دوتایی سروش‌پلاس باشند (MessageEntityBlockquote دوخطی)
- n3 = سه دستور مرتبط داخل یک نقل‌قول سه‌تایی سروش‌پلاس باشند (MessageEntityBlockquote سه‌خطی)
"""
import time

try:
    from splusthon.tl.types import MessageEntityBold, MessageEntityBlockquote
except ImportError:
    class MessageEntityBold:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length

    class MessageEntityBlockquote:
        def __init__(self, offset=0, length=0):
            self.offset = offset
            self.length = length


def _u16(s):
    return len(s.encode("utf-16-le")) // 2


#: 📊 متنِ راهنمای دستور «نمودار» — کامل Bold و دستور داخلِ نقل‌قول.
GROWTH_HELP_TEXT = (
    "📊 برای دیدن نمودار رشد گروه یا ریزش گروه دستور\n"
    "« نمودار »\n"
    "را ارسال کنید."
)

#: نشانهٔ «این ردیف یک بلوکِ آمادهٔ Bold/نقل‌قول است، نه عنوان + دستور».
READY_BLOCK = object()
_MEDIA_PURGE_BLOCK = object()

#: ⚠️ ارسال همهٔ نقل‌قول‌های لیست در یک پیام، برخی نقل‌قول‌های آخر را
#: در سروش‌پلاس بی‌اثر می‌کند. ۶۵ نقل‌قول بین *همان دو پیامِ موجود*
#: به‌صورت ۳۳/۳۲ تقسیم می‌شوند تا بلوک تازه («بازگشایی گروه») هم داخل
#: همان دو پیام بماند و پیام سوم ساخته نشود.
#: سقف واقعی سرور و نمایش این تعداد نقل‌قول هنوز نیازمند آزمون زنده است؛
#: این عدد تضمین سازگاری همهٔ نسخه‌های سروش نیست.
MAX_QUOTES_PER_MESSAGE = 33
MAX_UNITS_PER_MESSAGE = 3500


def _row(title, cmds, bold_cmds=False, quote=True):
    """یک ردیف را با آفست‌های **نسبی** (از صفر) می‌سازد.

    خروجی ``(text, entities)`` است و در ``_join_rows`` به هم چسبانده
    می‌شود؛ آفست‌ها فقط یک بار در همان جا جابه‌جا می‌شوند.
    """
    parts = []
    entities = []
    start_t = 0
    parts.append(title)
    entities.append(MessageEntityBold(offset=start_t, length=_u16(title)))
    parts.append("\n")
    cmd_text = "\n".join(cmds)
    start_c = _u16("".join(parts))
    parts.append(cmd_text)
    if quote:
        entities.append(MessageEntityBlockquote(offset=start_c,
                                                length=_u16(cmd_text)))
    if bold_cmds:
        # هر دستور جداگانه Bold می‌شود (نقل‌قول یکی است، دستورها جدا).
        cursor = start_c
        for line in cmds:
            if line:
                entities.append(MessageEntityBold(offset=cursor,
                                                  length=_u16(line)))
            cursor += _u16(line) + 1
    return "".join(parts), entities


def _rich_row(chunk, quote_texts=()):
    """بلوکِ آماده: کلِ متن Bold، و فقط بخش‌های خواسته‌شده داخل نقل‌قول."""
    entities = [MessageEntityBold(offset=0, length=_u16(chunk))]
    for needle in quote_texts:
        index = chunk.find(needle)
        if index < 0:
            continue
        # اگر نیدل با «\n» شروع شود یعنی «این خط، از ابتدای خط»؛ خودِ
        # خط‌شکن داخل نقل‌قول نمی‌رود. لازم است چون عنوانِ بلوک هم می‌تواند
        # همان عبارت را داشته باشد و نقل‌قول نباید داخل عنوان بیفتد.
        lead = 1 if needle.startswith("\n") else 0
        text_part = needle[lead:]
        entities.append(MessageEntityBlockquote(
            offset=_u16(chunk[:index + lead]), length=_u16(text_part)))
    return chunk, entities


def _join_rows(rows):
    """ردیف‌ها را با «\\n\\n» به هم می‌چسباند و آفست‌ها را جابه‌جا می‌کند.

    جداکننده فقط **بین** ردیف‌ها می‌آید (بعد از آخرین ردیف چیزی اضافه
    نمی‌شود) تا خروجیِ تک‌پیامی عیناً مثل قبل بماند.
    """
    parts = []
    entities = []
    for position, (text, row_entities) in enumerate(rows):
        if position:
            parts.append("\n\n")
        start = _u16("".join(parts))
        parts.append(text)
        for entity in row_entities:
            entities.append(type(entity)(offset=start + entity.offset,
                                         length=entity.length))
    return "".join(parts), entities


def _split_rows(rows, max_quotes=MAX_QUOTES_PER_MESSAGE,
                max_units=MAX_UNITS_PER_MESSAGE):
    """ردیف‌ها را به تکه‌های امن تقسیم می‌کند (هیچ ردیفی نصف نمی‌شود)."""
    chunks = []
    current = []
    current_quotes = 0
    current_units = 0
    for text, row_entities in rows:
        quotes = sum(1 for entity in row_entities
                     if type(entity).__name__ == "MessageEntityBlockquote")
        units = _u16(text)
        sep_units = 2 if current else 0
        if current and (current_quotes + quotes > max_quotes
                        or current_units + sep_units + units > max_units):
            chunks.append(current)
            current = []
            current_quotes = 0
            current_units = 0
            sep_units = 0
        current.append((text, row_entities))
        current_quotes += quotes
        current_units += sep_units + units
    if current:
        chunks.append(current)
    return chunks


def _admin_rows():
    """همهٔ ردیف‌های «دستورات ادمین» — هر ردیف ``(text, entities)`` نسبی."""
    rows = []

    def add_item(title, cmds, bold_cmds=False, quote=True):
        rows.append(_row(title, cmds, bold_cmds=bold_cmds, quote=quote))

    def add_rich_item(chunk, quote_texts=()):
        rows.append(_rich_row(chunk, quote_texts=quote_texts))

    header = "👑 دستورات ادمین‌ها:"
    rows.append((header, [MessageEntityBold(offset=0, length=_u16(header))]))

    # 🦊 سخنگوی عمومی — عنوان و هر دو دستور Bold؛ دو فرمان در یک نقل‌قول.
    spokesperson_header = "🦊برای روشن / خاموش کردن سخنگوی ربات بنویسید"
    spokesperson_commands = "سخنگو روشن\nسخنگو خاموش"
    add_rich_item(
        f"{spokesperson_header}\n{spokesperson_commands}",
        quote_texts=(f"\n{spokesperson_commands}",),
    )

    # 🛡️ ضد ربات‌های تبلیغاتی — عنوان Bold و هر دو دستور Bold داخل **یک**
    # نقل‌قول سروش پلاس (مطابق اسکرین‌شاتِ کارفرما).
    _ad_guard_header = "💥برای فعال کردن ضد ربات های تبلیغ گر بنویسید"
    _ad_guard_cmds = "\n".join(["تبلیغ گر روشن", "تبلیغ گر خاموش"])
    add_rich_item(
        _ad_guard_header + "\n" + _ad_guard_cmds,
        quote_texts=("\n" + _ad_guard_cmds,),
    )

    # 🧯 ضد کانال و بیوگرافی — عنوان Bold، و هر دو دستور Bold داخل **یک**
    # نقل‌قول سروش پلاس کنارِ هم (مطابق خواستِ کارفرما). عمداً داخلِ همین
    # لیست است، نه پیامِ جدا.
    _pg_guard_header = (
        "🧯: برای فیلتر کردن بیوگرافی های مستهجن و کانال های حساب "
        "کاربری تبلیغاتی بنویسید"
    )
    _pg_guard_cmds = ["ضد کانال روشن", "ضد کانال خاموش"]
    add_item(_pg_guard_header, _pg_guard_cmds, bold_cmds=True, quote=True)

    add_item("🚨برای روشن کردن ضد استوری تبلیغات و ربات ها",
             ["ضد استوری روشن", "ضد استوری خاموش"], bold_cmds=True, quote=True)

    blocks_before_vip = [
        # 🔒 عضویت اجباری کانال — عنوان Bold و هر دو دستور Bold داخل **یک**
        # نقل‌قول سروش پلاس (نه دو نقل‌قول جدا).
        ("📣 اضافه کردن کانال من برای عضویت اجباری دستور",
         ["راهنمای کانال", "راهنمای اجرا"]),
        ("👮‍♀دیدن لیست ادمین ها با دستور", ["لیست ادمین"]),
        ("🔒قفل کردن گروه با دستور", ["قفل"]),
        ("🔓باز کردن گروه با دستور", ["باز"]),
        ("📖 ثبت قوانین گروه با دستورات", ["ثبت قوانین | قوانین | حذف قوانین"]),
        ("🗳حذف حافظه ثبت شده یک کاربر با دستور", ["ریپلای کنید : حذف حافظه"]),
        ("⚠️اخطار دادن به کاربر ریپلای با دستور", ["اخطار"]),
        ("⚙تایین سقف اخطار و تغییر اخطار دستور", ["تغییر اخطار"]),
        ("⚙تغییر مجازات از اخراج به سکوت و برعکس", ["تغییر مجازات"]),
        ("🪤فیلتر کردن کلمات گروه با دستورات", [
            "فیلتر بیو چک ← افزودن کلمه/عبارت",
            "رفع بیو چک ← حذف کلمه/عبارت",
            "فیلترها ← نمایش لیست فیلتر",
        ]),
        (READY_BLOCK, [
            "🎪برای فیلتر دست جمعی کلمات بنویسید\n"
            "فیلتر بعد جمله هارو زیرش بنویسید\n"
            "رفع بعد جمله هارو زیرش بنویسید",
            ("\nفیلتر بعد جمله هارو زیرش بنویسید"
             "\nرفع بعد جمله هارو زیرش بنویسید",),
        ]),
        ("📊نمایش آمار گروه با دستور", ["آمار گپ | آمار گروه"]),
        ("📈صفر کردن  آمار گروه با دستور", ["ریست آمار"]),
        # 📊 نمودار رشد/ریزش — متن کامل Bold، و خودِ دستور داخل نقل‌قول.
        (READY_BLOCK, [GROWTH_HELP_TEXT, ("« نمودار »",)]),
        ("📇افزودن ادمین به ربات با دستور", ["ریپلای کنید : ثبت ادمین"]),
    ]

    for index, (title, cmds) in enumerate(blocks_before_vip):
        if title is READY_BLOCK:
            add_rich_item(cmds[0], quote_texts=cmds[1])
            continue
        # فقط بلوک عضویت اجباری (اولین بلوک) دستورهایش Bold است.
        add_item(title, cmds, bold_cmds=(index == 0))

    # 🧻 هر دو عنوان Bold؛ هر دو دستور در یک نقل‌قولِ واقعی. با شریک‌کردن
    # همین نقل‌قول، راهنما همچنان فقط دو پیام دارد (حداکثر ۳۲ نقل‌قول/پیام).
    removal_title = "🗃برکناری ادمین ثبت شده ربات با دستور"
    reset_title = "🧻 برای ریست کامل ادمین های ثبت شده"
    removal_command = "با ریپلای : لغو ادمین | برکناری ادمین"
    reset_command = "ریست ادمین ها"
    headers = f"{removal_title}\n{reset_title}\n"
    commands = f"{removal_command}\n{reset_command}"
    rows.append((headers + commands, [
        MessageEntityBold(offset=0, length=_u16(removal_title)),
        MessageEntityBold(offset=_u16(removal_title + "\n"),
                          length=_u16(reset_title)),
        MessageEntityBlockquote(offset=_u16(headers), length=_u16(commands)),
        MessageEntityBold(offset=_u16(headers + removal_command + "\n"),
                          length=_u16(reset_command)),
    ]))

    # ⟲ یک ردیف داخل «لیست ادمینی»: عنوان Bold و هر دو فرمان Bold
    # داخل همان یک نقل‌قولِ دوسطری. هیچ خط یا پیام راهنمای جدا ندارد.
    add_item("🔰برای پاکسازی کامل افراد اخراج شده گروه",
             ["برسی اخراجی ها", "ریست اخراجی ها"],
             bold_cmds=True, quote=True)

    # 📞 عنوان و هر دو فرمان Bold واقعی؛ هر دو فرمان در یک نقل‌قول.
    add_item("📞 برای ایجاد تماس صوتی گروهی بنویسید",
             ["ایجاد کال", "قطع کال"], bold_cmds=True, quote=True)

    # بخش VIP
    vip_sub = [
        ("🥇برای vip کردن یک کاربر با دستور", ["ریپلای کنید : vip"]),
        # دو فرمان مرتبط VIP در یک نقل‌قول، تا بلوک جدیدِ اخراجی‌ها
        # در همان دو پیام راهنمای قبلی جا بگیرد (۳۲ نقل‌قول در هر پیام).
        (READY_BLOCK, [
            "برای لغو vip یک کاربر با دستور\n"
            "برای دیدن لیست vip ها با دستور\n"
            "ریپلای کنید : لغو vip\n"
            "لیست vip",
            ("\nریپلای کنید : لغو vip\nلیست vip",),
        ]),
    ]
    for vt, vcmds in vip_sub:
        if vt is READY_BLOCK:
            add_rich_item(vcmds[0], quote_texts=vcmds[1])
        else:
            add_item(vt, vcmds)

    blocks_after_vip = [
        ("🔐حالت سختگیرانه کلمات ممنوعه با دستور", [
            "فعال سازی : فعال کلمات ممنوعه",
            "غیر فعال سازی : لغو کلمات ممنوعه",
        ]),
        ("🔘 حذف یک پیام با ریپلای دستور", ["ریپلای کنید : پاک"]),
        ("🔘 حذف گروهی چند پیام آخر با دستور", [
            "پاک + اعداد 1 تا 800",
            "پاک 200 یا پاک 600",
        ]),
        ("برای پاک کردن کل پیام های یک کاربر ریپلای کنید روش", ["پاک کامل"]),
        ("🔇 سکوت یک کاربر با دستور", ["ریپلای کنید : سکوت"]),
        ("🔊رفع سکوت کاربر با دستور", ["ریپلای کنید : رفع سکوت"]),
        ("رفع سکوت با یوزنیم", ["رفع سکوت @osine۲ اول یوزنیم نوشته شود"]),
        ("💭 اخراج کاربر با دستور", ["ریپلای کنید : اخراج"]),
        ("💬 آزاد کردن کاربر اخراجی از لیست بن ربات", ["ریپلای کنید : آزاد"]),
        ("🗯  آزاد کردن با یوزنیم", ["آزاد @osine۲ اول یوزنیم نوشته شود"]),
        ("📌 سنجاق کردن یک پیام در گروه با دستور", ["ریپلای کنید : سنجاق"]),
        ("✂️ نمایش پیام سنجاق شده گروه با دستور", ["پیام سنجاق"]),
        ("🗂  دیدن لیست اینکه ادمین ها چه کسی و چه پیامی را اخراج یا حذف کردند با دستور", ["لاگ مدیریتی"]),
        ("📋 برای دیدن سابقه اخراج شده ها سکوت شده ها و اخطار کاربران (۲۴ ساعت اخیر ) دستور", ["سابقه ها"]),
        # 🧹 «پاکسازی رسانه» در همین فهرست و کنار پاکسازی خودکار.
        # دو دستور در یک نقل‌قول دوسطری‌اند تا سقف ۳۲ نقل‌قول/پیام و دو
        # تکهٔ راهنما حفظ شود؛ توضیح و دستور رسانه Bold جداگانه دارند.
        (_MEDIA_PURGE_BLOCK, [
            "🗑 پاکسازی خودکار پیام های گروه با دستور",
            "♻️ برای پاکسازی تکی رسانه های گیف، فیلم، عکس، موسیقی، فایل و لینک های گروه دستور",
            "پاکسازی خودکار",
            "پاکسازی رسانه",
        ]),
        # 🕹️ «اختصاصی»: عنوان Bold، دو دستور پشت سر هم داخل **یک** نقل‌قول.
        # 🔐 «پیام زماندار»: همان الگو.
        (READY_BLOCK, [
            "🕹️:برای اینکه وقتی گروه قفله یک کاربر بتونه پیام ارسال کنه دستور\n"
            "اختصاصی\n"
            "لغو اختصاصی",
            ("\nاختصاصی\nلغو اختصاصی",),
        ]),
        (READY_BLOCK, [
            "🔐 : برای زماندار کردن پیام های ارسالی در گروه\n"
            "پیام زماندار\n"
            "لغو پیام زماندار",
            ("\nپیام زماندار\nلغو پیام زماندار",),
        ]),
        # ⏰ «تأیید دو مرحله‌ای دستورات خطرناک» — همان الگوی کارفرما:
        # عنوان + هر دو دستور پشتِ سرِ هم در **یک** نقل‌قول؛ کلِ متن Bold.
        (READY_BLOCK, [
            "⏰ : برای تایید دو مرحله ای دستورات خطرناک بنویسید\n"
            "دو مرحله ای\n"
            "لغو دو مرحله ای",
            ("\nدو مرحله ای\nلغو دو مرحله ای",),
        ]),
        # 🧬 متن دقیقِ کارفرما (دو خط، بدون تکرار): عنوان Bold و خودِ دستور
        # داخل نقل‌قول سروش پلاس. «برای پاکسازی کامل پیام های گروه دستور»
        # فقط یک بار نوشته می‌شود و زیرش «پاکسازی کامل».
        (READY_BLOCK, [
            "🧬برای پاکسازی کامل پیام های گروه دستور\n"
            "پاکسازی کامل",
            ("\nپاکسازی کامل",),
        ]),
        ("🤖 فعال کردن هوش مصنوعی گوگل با دستور", [
            "فعال کردن : هوش مصنوعی فعال",
            "خاموش کردن : هوش مصنوعی خاموش",
        ]),
        ("👾انتخاب یک کاربر برای اینکه بتواند از هوش مصنوعی سوال بپرسد با دستور", [
            "ریپلای کنید : مجاز",
            "حذف دسترسی : غیر مجاز",
        ]),
        ("🔸 صفر کردن اخطار های که خودکار ربات به کاربر داده با دستور", ["ریپلای کنید : صفر"]),
        ("🔹 حذف اخطار های که مدیران به یک کاربر داده اند با دستور", ["ریپلای کنید : حذف اخطار"]),
        ("🎮خاموش کردن بازی های عمومی روباه با دستور", [
            "خاموش کردن : سرگرمی خاموش",
            "روشن کردن : سرگرمی روشن",
        ]),
        ("🎯 دیدن مهلت باقی مانده گروه شما با دستور", ["مهلت گروه"]),
        ("📮 کپی بورد حافظه بریده دان روباه با دستور", [
            "برای ایجاد کردن : کپی بورد",
            "برای نمایش پیام : کپی",
        ]),
        ("🖍 فیلتر کردن نام های کاربران در گروه با دستور", [
            "فیلتر اسم ← فیلتر اسم عسل",
            "لغو اسم ← لغو اسم عسل",
            "نمایش لیست ← لیست فیلتر اسم",
        ]),
        ("🔍 دیدن لیست افراد سکوت شده با دستور", ["لیست سکوت"]),
        ("🔍 برای پاک شدن تمام افراد لیست سکوت با دستور", ["پاک لیست سکوت"]),
        # دو عنوان قدیمی در یک ردیفِ مشترک می‌مانند تا نقل‌قول تازهٔ کال
        # پیام سوم نسازد و سقف ۳۲ نقل‌قولِ هر پیام رعایت شود.
        (READY_BLOCK, [
            "🔍 دیدن لیست تمام افراد اخراج شده توسط ربات با دستور\n"
            "🔍برای خارج کردن افراد از لیست اخراجی های ربات با دستور\n"
            "لیست اخراج\n"
            "پاک لیست اخراج",
            ("\nلیست اخراج\nپاک لیست اخراج",),
        ]),
        # فیلتر لینک/آیدی بیو خودکار است و نیاز به فعال‌کردن ندارد؛ به همین
        # دلیل دستورهایش عمداً در «لیست ادمینی» نمایش داده نمی‌شوند. خود
        # قابلیت (modules/bio_link*) دست‌نخورده و فعال باقی می‌ماند.
        ("📑 اخراج جمعی بر اساس نام؛ انتخاب اسکن ۱۰۰، ۲۰۰ یا ۳۰۰ عضو اول", [
            "اخراج نام ← اخراج نام بیو چک",
        ]),
        # ⛔️ «متخلف»: عنوان Bold، و «متخلف»/«لغو متخلف» هر دو Bold و هر دو
        # داخل **یک** نقل‌قول سروش پلاس (همان الگوی 🕹️/🔐).
        # بلوکِ تازه از **پایین** لیست اضافه می‌شود تا هیچ‌کدام از بلوک‌های
        # بالای لیست — از جمله «پاک لیست اخراج» و بلوکِ زیرِ آن که دستورهایشان
        # در نقل‌قول است — جابه‌جا نشوند؛ آفست‌ها در زمانِ ساخت حساب می‌شوند.
        (READY_BLOCK, [
            "⛔️ : برای اینکه یک کاربر ربات اجازه نده پیامی ازش ارسال بشه داخل گروه با ریپلای\n"
            "و برای لغو با یوزرنیم\n"
            "متخلف\n"
            "لغو متخلف @یوزرنیم",
            ("\nمتخلف\nلغو متخلف",),
        ]),
        # 🛎 «محدودیت پیام»: کل بلوک Bold و سه خطِ زیر عنوان با هم داخل یک نقل‌قول واحد.
        (READY_BLOCK, [
            "🛎 برای ایجاد محدودیت ارسال پیام برای یک کاربر ریپلای کنید بنویسید\n"
            "محدودیت پیام › بعد عدد مثال\n"
            "محدودیت پیام 4\n"
            "لغو محدودیت",
            ("\nمحدودیت پیام › بعد عدد مثال\nمحدودیت پیام 4\nلغو محدودیت",),
        ]),
        # 🌖 «خاموشی گروه»: کل بلوک Bold و دستور «خاموشی گروه» داخل نقل‌قول سروش‌پلاس.
        (READY_BLOCK, [
            "🌖 برای خاموشی و قفل خودکار گروه بنویسید\n"
            "خاموشی گروه",
            ("\nخاموشی گروه",),
        ]),
        # 🌕 «بازگشایی گروه» (بخش ۴ — قفل‌ها): کل بلوک Bold و دستور
        # «بازگشایی گروه» داخل نقل‌قول سروش‌پلاس، دقیقاً مثل ردیف خاموشی.
        (READY_BLOCK, [
            "🌕 برای بازگشایی و باز شدن خودکار گروه بنویسد\n"
            "بازگشایی گروه",
            ("\nبازگشایی گروه",),
        ]),
        # 👒 «مرخصی ادمین»: کل بلوک Bold و سه خطِ زیرِ عنوان با هم داخل **یک**
        # نقل‌قول سروش‌پلاس (مطابق اسکرین‌شاتِ کارفرما).
        (READY_BLOCK, [
            "👒 برای مرخصی گرفتن ادمین ها و انجام فعالیت پیشرفته روباه بنویسد\n"
            "مرخصی\n"
            "برای لغو با ریپلای\n"
            "لغو مرخصی",
            ("\nمرخصی\nبرای لغو با ریپلای\nلغو مرخصی",),
        ]),
        # ⚠️ «محدودیت دستورات»: کل بلوک Bold و دو دستور با هم داخل **یک**
        # نقل‌قول سروش‌پلاس (مطابق اسکرین‌شاتِ کارفرما).
        (READY_BLOCK, [
            "⚠️ : برای محدود کردن دسترسی یک ادمین ثبت شده برای استفاده از دستورات\n"
            "محدودیت دستورات\n"
            "لغو دستور",
            ("\nمحدودیت دستورات\nلغو دستور",),
        ]),
    ]

    for title, cmds in blocks_after_vip:
        if title is _MEDIA_PURGE_BLOCK:
            auto_title, media_title, auto_command, media_command = cmds
            block_text = "\n".join(cmds)
            command_text = f"{auto_command}\n{media_command}"
            commands_offset = _u16(f"{auto_title}\n{media_title}\n")
            media_command_offset = _u16(
                f"{auto_title}\n{media_title}\n{auto_command}\n"
            )
            rows.append((block_text, [
                MessageEntityBold(offset=0, length=_u16(auto_title)),
                MessageEntityBold(offset=_u16(auto_title + "\n"),
                                  length=_u16(media_title)),
                MessageEntityBlockquote(offset=commands_offset,
                                        length=_u16(command_text)),
                MessageEntityBold(offset=media_command_offset,
                                  length=_u16(media_command)),
            ]))
            continue
        if title is READY_BLOCK:
            add_rich_item(cmds[0], quote_texts=cmds[1])
            continue
        add_item(title, cmds)

    # 🌡 «سپر محافظتی» — عنوان Bold و هر دو دستور Bold داخل **یک** نقل‌قول
    # سروش پلاس (الگویِ «ضد کانال»). بلوکِ تازه از پایینِ لیست اضافه می‌شود
    # تا آفست‌هایِ بلوک‌هایِ بالایی جابه‌جا نشوند.
    add_item(
        "🌡 برای روشن کردن حالت بحرانی سپر محافظتی گروه بنویسید",
        ["سپر روشن", "سپر خاموش"],
        bold_cmds=True,
        quote=True,
    )

    # 🦊 تگ ادمین‌ها: خودِ عنوان و فرمان Bold واقعی‌اند و تنها فرمان
    # داخلِ نقل‌قول سروش‌پلاس است. کنار بقیهٔ فرمان‌های ادمین در پیام دوم.
    add_item("🦊برای تگ کردن ادمین های ثبت شده و گروه", ["تگ ادمین ها"],
             bold_cmds=True, quote=True)

    # دستورهای پروتکل در پیام دوم همین راهنما، نه در پیام جداگانه.
    # هر دستور جداگانه Bold و هر دو داخل یک نقل‌قول دوخطی واقعی‌اند.
    add_item("🪫برای فعال سازی پروتکل امنیتی روباه",
             ["پروتکل روشن", "پروتکل خاموش"], bold_cmds=True, quote=True)

    # راهنمای مدیریت ادمینِ واقعی گروه — مستقل از «ثبت/لغو ادمین» ربات.
    # هر دو فرمان پشت‌سرهم در یک نقل‌قولِ دوخطی واقعی‌اند؛ عنوان و هر
    # فرمان Bold واقعی خود را دارند. این بلوک در پیام دوم باقی می‌ماند.
    group_admin_title = "🌐 برای اضافه کردن یک کاربر به ادمین های گروه"
    group_admin_add = "ادمین گروه"
    group_admin_remove = "لغو ادمین گروه"
    group_admin_commands = f"{group_admin_add}\n{group_admin_remove}"
    group_admin_text = f"{group_admin_title}\n\n{group_admin_commands}"
    add_offset = _u16(group_admin_title + "\n\n")
    remove_offset = add_offset + _u16(group_admin_add + "\n")
    rows.append((group_admin_text, [
        MessageEntityBold(offset=0, length=_u16(group_admin_title)),
        MessageEntityBlockquote(offset=add_offset,
                                length=_u16(group_admin_commands)),
        MessageEntityBold(offset=add_offset, length=_u16(group_admin_add)),
        MessageEntityBold(offset=remove_offset, length=_u16(group_admin_remove)),
    ]))

    return rows


def build_admin_help():
    """تولید متن کامل راهنمای ادمین به همراه آرایه دقیق موجودیت‌های نقل‌قول و ضخیم."""
    return _join_rows(_admin_rows())


def build_admin_help_messages(max_quotes=MAX_QUOTES_PER_MESSAGE,
                              max_units=MAX_UNITS_PER_MESSAGE):
    """همان لیست، تکه‌تکه — تا هیچ نقلیول به‌خاطر ازدحام حذف نشود.

    هر تکه تعداد محدودی نقل‌قول دارد و هیچ ردیفی بین دو پیام نصف نمی‌شود.
    """
    return [_join_rows(chunk) for chunk in _split_rows(
        _admin_rows(), max_quotes=max_quotes, max_units=max_units)]


ADMIN_HELP_TEXT, ADMIN_HELP_ENTITIES = build_admin_help()
#: تکه‌های آمادهٔ ارسال (اولی همان ADMIN_HELP_TEXT است، فقط جابه‌جاشده).
ADMIN_HELP_MESSAGES = build_admin_help_messages()


# ---------------------------------------------------------------------------
# 🧭 منوی «لیست ادمینی» — انتخاب بخش با عدد ۱ تا ۱۰
# ---------------------------------------------------------------------------
# طبق اسکرین‌شات کارفرما: «لیست ادمینی» دیگر همهٔ لیست را یکجا نمی‌فرستد؛
# منوی ۱۰ گزینه‌ای می‌فرستد و کاربر با عدد (فارسی یا انگلیسی، با ریپلای
# یا بدون آن) بخش موردنظرش را می‌خواهد. انتخاب فقط تا ۱۰ دقیقه بعد از
# ارسال منو معتبر است تا عددِ تصادفیِ بعدی در گروه برای منو تفسیر نشود.

#: مهلت اعتبار انتخابِ هر منو، بر حسب ثانیه (۱۰ دقیقه).
ADMIN_MENU_TTL = 600.0

ADMIN_MENU_TITLE = "یکی از گزینه های مدیریتی رو انتخاب کنید"

#: (خط گزینه — داخل نقل‌قول شیشه‌ای، خط توضیح — عادی)؛ عیناً طبق اسکرین‌شات.
ADMIN_MENU_OPTIONS = (
    ("1- 🛡 امنیت ومحافظت گروه", "فیلترها، ضدتبلیغ و سپر امنیتی"),
    ("2- 👥 مدیریت اعضای گروه", "اخراج، سکوت، اخطار و محدودیت"),
    ("3- 👑 مدیریت ادمین‌ها", "ثبت، برکناری و دسترسی مدیران"),
    ("4- 🔒 قفل‌ها و تنظیمات گروه", "قفل، باز، اختصاصی و تنظیمات"),
    ("5- 🧹 پاکسازی و مدیریت پیام‌ها", "حذف پیام و پاکسازی رسانه"),
    ("6- 📋 سوابق و گزارش‌ها", "لاگ، آمار و لیست‌های مدیریتی"),
    ("7- 📌 ابزارهای مدیریتی و پیام‌ها", "سنجاق، زمان‌بندی و تماس"),
    ("8- 🤖 هوش مصنوعی روباه", "تنظیمات و مجوز کاربران"),
    ("9- 📢 عضویت و قوانین گروه", "قوانین و عضویت اجباری"),
    ("10- ⏳ اشتراک و امکانات ویژه", "مهلت و وضعیت گروه"),
)


def build_admin_menu():
    """منوی ۱۰ گزینه‌ای «لیست ادمینی» — همهٔ خطوط با «\\n» (بدون فاصلهٔ اضافه)."""
    parts = [ADMIN_MENU_TITLE]
    entities = []
    for option, description in ADMIN_MENU_OPTIONS:
        parts.append("\n")
        start = _u16("".join(parts))
        parts.append(option)
        entities.append(MessageEntityBlockquote(offset=start,
                                                length=_u16(option)))
        parts.append("\n" + description)
    return "".join(parts), entities


ADMIN_MENU_TEXT, ADMIN_MENU_ENTITIES = build_admin_menu()

#: بخشِ هر ردیفِ لیست، به‌ترتیبِ ساختِ «لیست ادمینی». اگر ردیفی اضافه یا
#: حذف شود، ادعای startswith پایین با خطای واضح شکست می‌خورد (نه بی‌صدا).
_ROW_SECTIONS = (
    (0, "👑 دستورات ادمین‌ها:"),
    (4, "🦊برای روشن / خاموش کردن سخنگوی ربات بنویسید"),
    (1, "💥برای فعال کردن ضد ربات های تبلیغ گر بنویسید"),
    (1, "🧯: برای فیلتر کردن بیوگرافی های مستهجن"),
    (1, "🚨برای روشن کردن ضد استوری تبلیغات و ربات ها"),
    (9, "📣 اضافه کردن کانال من برای عضویت اجباری دستور"),
    (3, "👮‍♀دیدن لیست ادمین ها با دستور"),
    (4, "🔒قفل کردن گروه با دستور"),
    (4, "🔓باز کردن گروه با دستور"),
    (9, "📖 ثبت قوانین گروه با دستورات"),
    (5, "🗳حذف حافظه ثبت شده یک کاربر با دستور"),
    (2, "⚠️اخطار دادن به کاربر ریپلای با دستور"),
    (2, "⚙تایین سقف اخطار و تغییر اخطار دستور"),
    (2, "⚙تغییر مجازات از اخراج به سکوت و برعکس"),
    (1, "🪤فیلتر کردن کلمات گروه با دستورات"),
    (1, "🎪برای فیلتر دست جمعی کلمات بنویسید"),
    (6, "📊نمایش آمار گروه با دستور"),
    (6, "📈صفر کردن  آمار گروه با دستور"),
    (6, "📊 برای دیدن نمودار رشد گروه"),
    (3, "📇افزودن ادمین به ربات با دستور"),
    (3, "🗃برکناری ادمین ثبت شده ربات با دستور"),
    (6, "🔰برای پاکسازی کامل افراد اخراج شده گروه"),
    (7, "📞 برای ایجاد تماس صوتی گروهی بنویسید"),
    (2, "🥇برای vip کردن یک کاربر با دستور"),
    (2, "برای لغو vip یک کاربر با دستور"),
    (1, "🔐حالت سختگیرانه کلمات ممنوعه با دستور"),
    (5, "🔘 حذف یک پیام با ریپلای دستور"),
    (5, "🔘 حذف گروهی چند پیام آخر با دستور"),
    (5, "برای پاک کردن کل پیام های یک کاربر ریپلای کنید روش"),
    (2, "🔇 سکوت یک کاربر با دستور"),
    (2, "🔊رفع سکوت کاربر با دستور"),
    (2, "رفع سکوت با یوزنیم"),
    (2, "💭 اخراج کاربر با دستور"),
    (2, "💬 آزاد کردن کاربر اخراجی از لیست بن ربات"),
    (2, "🗯  آزاد کردن با یوزنیم"),
    (7, "📌 سنجاق کردن یک پیام در گروه با دستور"),
    (7, "✂️ نمایش پیام سنجاق شده گروه با دستور"),
    (6, "🗂  دیدن لیست اینکه ادمین ها چه کسی"),
    (6, "📋 برای دیدن سابقه اخراج شده ها"),
    (5, "🗑 پاکسازی خودکار پیام های گروه با دستور"),
    (4, "🕹️:برای اینکه وقتی گروه قفله"),
    (7, "🔐 : برای زماندار کردن پیام های ارسالی در گروه"),
    (7, "⏰ : برای تایید دو مرحله ای دستورات خطرناک بنویسید"),
    (5, "🧬برای پاکسازی کامل پیام های گروه دستور"),
    (8, "🤖 فعال کردن هوش مصنوعی گوگل با دستور"),
    (8, "👾انتخاب یک کاربر برای اینکه بتواند از هوش مصنوعی"),
    (2, "🔸 صفر کردن اخطار های که خودکار ربات"),
    (2, "🔹 حذف اخطار های که مدیران"),
    (4, "🎮خاموش کردن بازی های عمومی روباه با دستور"),
    (10, "🎯 دیدن مهلت باقی مانده گروه شما با دستور"),
    (5, "📮 کپی بورد حافظه بریده دان روباه با دستور"),
    (1, "🖍 فیلتر کردن نام های کاربران در گروه با دستور"),
    (6, "🔍 دیدن لیست افراد سکوت شده با دستور"),
    (6, "🔍 برای پاک شدن تمام افراد لیست سکوت با دستور"),
    (6, "🔍 دیدن لیست تمام افراد اخراج شده توسط ربات با دستور"),
    (2, "📑 اخراج جمعی بر اساس نام"),
    (1, "⛔️ : برای اینکه یک کاربر ربات اجازه نده"),
    (2, "🛎 برای ایجاد محدودیت ارسال پیام برای یک کاربر"),
    (4, "🌖 برای خاموشی و قفل خودکار گروه بنویسید"),
    (4, "🌕 برای بازگشایی و باز شدن خودکار گروه بنویسد"),
    (3, "👒 برای مرخصی گرفتن ادمین ها"),
    (3, "⚠️ : برای محدود کردن دسترسی یک ادمین ثبت شده"),
    (1, "🌡 برای روشن کردن حالت بحرانی سپر محافظتی گروه بنویسید"),
    (3, "🦊برای تگ کردن ادمین های ثبت شده و گروه"),
    (1, "🪫برای فعال سازی پروتکل امنیتی روباه"),
    (3, "🌐 برای اضافه کردن یک کاربر به ادمین های گروه"),
)


def _rows_with_sections():
    """ردیف‌های لیست همراه با شمارهٔ بخش (۱ تا ۱۰؛ سرصفحه = ۰)."""
    rows = _admin_rows()
    if len(rows) != len(_ROW_SECTIONS):
        raise AssertionError(
            f"admin rows drifted: {len(rows)} rows vs "
            f"{len(_ROW_SECTIONS)} section entries — update _ROW_SECTIONS")
    tagged = []
    for (text, entities), (section, prefix) in zip(rows, _ROW_SECTIONS):
        if not text.startswith(prefix):
            raise AssertionError(
                f"admin row drifted: {text[:60]!r} does not start with "
                f"expected {prefix!r} — update _ROW_SECTIONS")
        tagged.append((section, text, entities))
    return tagged


def build_section_messages(section_no, max_quotes=MAX_QUOTES_PER_MESSAGE,
                           max_units=MAX_UNITS_PER_MESSAGE):
    """پیام‌های «فقط بخشی از لیست» — با همان نقل‌قول‌ها و شکلِ لیست اصلی.

    سرپیام همان خط گزینهٔ منو (داخل نقل‌قول) به‌همراه خط توضیح آن است،
    و بعد ردیف‌های همان بخش با جداکنندهٔ «\\n\\n» مثل لیست اصلی. خروجی
    فهرستی از (متن، entity) است تا سقف ۳۲ نقل‌قول هر پیام رعایت شود.
    """
    section_no = int(section_no)
    if not 1 <= section_no <= len(ADMIN_MENU_OPTIONS):
        raise ValueError(f"invalid admin menu section: {section_no}")
    body = [(text, entities)
            for section, text, entities in _rows_with_sections()
            if section == section_no]
    if section_no == 2:
        body.append(_row("👥 برای تگ کردن کاربران گروه بنویسید",
                         ["تگ کاربران"],
                         bold_cmds=True, quote=True))
        # ⚙️ بلوکِ «تغییر اختیارات یک کاربر»: توضیحِ Bold + دو دستور در یک
        # نقل‌قولِ دوخطی و هر دستور جداگانه Bold (همان قاعدهٔ n2 در این ماژول).
        body.append(_row(
            "🪫 برای تغییر اختیارات یک کاربر روی کاربر ریپلای بزنید یا با یوزنیم بنویسید",
            ["اختیارات", "اختیارات @osine1"], bold_cmds=True, quote=True,
        ))
        # 🆔 «یوزرنیم اختصاصی»: توضیحِ Bold و هر سه دستور پشتِ سرِ هم
        # داخلِ **یک** نقل‌قول، و هر سه دستور جداگانه Bold (عینِ خواستِ کارفرما).
        body.append(_row(
            "🎳 برای ساخت یوزنیم اختصاصی برای کاربرانی که یوزنیم ندارند بنویسید",
            ["» یوزنیم اختصاصی", "» لیست یوزرنیم", "» لغو یوزرنیم"],
            bold_cmds=True, quote=True,
        ))
    if section_no == 8:
        # 🧠 هوش انسانیِ خودِ روباه (چتِ دوستانه): توضیح Bold و هر دو دستور
        # پشتِ سرِ هم داخلِ **یک** نقل‌قولِ دوخطی، هر دستور جداگانه Bold.
        body.insert(0, _row(
            "🧠 برای روشن کردن هوش انسانی خود روباه برای چت دوستانه با روباه بنویسید",
            ["هوش روباه روشن", "هوش روباه خاموش"], bold_cmds=True, quote=True,
        ))
    if section_no == 4:
        body.append(_row(
            "⚙: برای باز کردن پنل مدیریت گروه از جمله تغییر اختیارات نام و بیوگرافی بنویسید",
            ["پنل گروه"], bold_cmds=True, quote=True,
        ))
        # ⏱️ «محدودیت ارسال پیام گروه»: توضیحِ Bold و هر دو دستور پشتِ سرِ هم
        # داخلِ **یک** نقل‌قول، و هر دو دستور جداگانه Bold (عینِ خواستِ کارفرما).
        body.append(_row(
            "🔐برای ایجاد محدودیت پیام گروه بنویسید",
            ["محدودیت پیام گروه", "لغو محدودیت گروه"],
            bold_cmds=True, quote=True,
        ))
    if section_no == 7:
        body.extend([
            _row("برای انتقال مالکیت ربات به فرد دیگه بنویسید",
                 ["انتقال مالکیت"], bold_cmds=True, quote=True),
            # 🚫 «تغییر اسپم»: عنوان Bold و خودِ دستور Bold داخل نقل‌قول.
            _row("🚫 برای تغییر اسپم خودکار ربات بنویسید",
                 ["تغییر اسپم"], bold_cmds=True, quote=True),
        ])
    if not body:
        raise AssertionError(f"admin section {section_no} is empty")
    option, description = ADMIN_MENU_OPTIONS[section_no - 1]
    heading_text = f"{option}\n{description}"
    heading_entities = [MessageEntityBlockquote(offset=0,
                                                length=_u16(option))]
    chunks = _split_rows([ (heading_text, heading_entities) ] + body,
                         max_quotes=max_quotes, max_units=max_units)
    return [_join_rows(chunk) for chunk in chunks]


# ---------------------------------------------------------------------------
# 🪟 پنجرهٔ انتخاب: ۱۰ دقیقه پس از ارسال منو
# ---------------------------------------------------------------------------
#: chat_id → لحظهٔ انقضای اعتبار انتخاب (epoch ثانیه).
_admin_menu_deadlines = {}


def _purge_admin_menu(now):
    for key in [k for k, deadline in _admin_menu_deadlines.items()
                if now >= deadline]:
        del _admin_menu_deadlines[key]


def mark_admin_menu(chat_id, now=None):
    """منو ارسال شد؛ انتخاب‌های همین چت تا ۱۰ دقیقه معتبرند."""
    if chat_id is None:
        return
    now = time.time() if now is None else now
    _purge_admin_menu(now)
    _admin_menu_deadlines[chat_id] = now + ADMIN_MENU_TTL


def clear_admin_menu(chat_id=None):
    """بازکردن پنجرهٔ انتخاب (برای تست‌ها یا بازنشانی)."""
    if chat_id is None:
        _admin_menu_deadlines.clear()
    else:
        _admin_menu_deadlines.pop(chat_id, None)


def parse_admin_section(text):
    """عددِ ۱ تا ۱۰ (فارسی/عربی/انگلیسی، بعد از trim) یا None."""
    if not text:
        return None
    normalized = str(text).strip().translate(str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    if normalized in {"1", "2", "3", "4", "5", "6", "7", "8", "9", "10"}:
        return int(normalized)
    return None


def take_admin_menu_section(chat_id, text, now=None):
    """اگر متن انتخابِ معتبر در پنجرهٔ فعال باشد شمارهٔ بخش را برمی‌گرداند.

    پنجره مصرف یا تمدید نمی‌شود (چند انتخاب در همان ۱۰ دقیقه مجاز است)؛
    بعد از انقضا کلید پاک می‌شود و عدد دیگر متنِ عادی تلقی می‌شود.
    """
    if chat_id is None:
        return None
    now = time.time() if now is None else now
    deadline = _admin_menu_deadlines.get(chat_id)
    if deadline is None:
        return None
    if now >= deadline:
        del _admin_menu_deadlines[chat_id]
        return None
    return parse_admin_section(text)


# ---------------------------------------------------------------------------
# 📖 «راهنمای کانال» و «🚀 راهنمای اجرا» — دو متن راهنمای دستورهای کانال
# ---------------------------------------------------------------------------
# هر دو از یک تابع ساخته می‌شوند تا متن و entity هرگز از هم جدا نیفتند:
# بُردار offset با طول UTF-16 حساب می‌شود (استاندارد سروش پلاس/تلگرام).

CHANNEL_GUIDE_TITLE = "راهنمای دستورات کانال من"

#: (دستور، توضیح) — دستور Bold می‌شود
CHANNEL_GUIDE_ITEMS = (
    ("کانال من",
     "این دستور کانال رو به لیست خودش اضافه می‌کنه، اول باید کانال عمومی "
     "باشه. به این صورت مثلا « کانال من @euwoq »"),
    ("تنظیم عضویت اجباری", "برای فعال کردن عضویت اجباری"),
    ("لغو عضویت اجباری", "برای خاموش کردن قابلیت"),
    ("تست عضویت", "برای اینکه تست کنید یک کاربر عضو شده یا نه"),
)

SETUP_GUIDE_SUPPORT = "@aifox_bot"
SETUP_GUIDE_EXAMPLE = "کانال من @ai_fox"

def build_channel_guide():
    """«راهنمای کانال»: فقط نام دستورها Bold، بدون نقل‌قول."""
    parts = [CHANNEL_GUIDE_TITLE, "\n\n"]
    entities = []
    for command, description in CHANNEL_GUIDE_ITEMS:
        parts.append("» ")
        start = _u16("".join(parts))
        parts.append(command)
        entities.append(MessageEntityBold(offset=start, length=_u16(command)))
        parts.append("\n" + description + "\n\n")
    return "".join(parts).rstrip() + "\n", entities


SETUP_GUIDE_LINES = (
    ("bold",
     "قابلیت کانال من برای عضویت اجباری کاربری می‌باشد که تازه عضو گروه "
     "شده، شما باید اول از همه ربات رو عضو کانال کنید و اگه نتوانستید از "
     "طریق"),
    ("quote", f"ربات پشتیبانی : {SETUP_GUIDE_SUPPORT}"),
    ("bold",
     "لینک کانالتون بفرستید تا ربات عضو شود. در صورتی که فقط دارید از ربات "
     "تو گروهتون استفاده می‌کنید، ربات رو ادمین می‌کنید در کانال و حتما "
     "کانالتون عمومی باشه و دستور کانال من رو می‌نویسید به روش آیدی کانال"),
    ("bold", "مثال"),
    ("quote", SETUP_GUIDE_EXAMPLE),
)


def build_setup_guide():
    """«راهنمای اجرا»: کل متن Bold؛ خط پشتیبانی و خط مثال داخل نقل‌قول."""
    parts = []
    entities = []
    for kind, chunk in SETUP_GUIDE_LINES:
        start = _u16("".join(parts))
        parts.append(chunk)
        entities.append(MessageEntityBold(offset=start, length=_u16(chunk)))
        if kind == "quote":
            entities.append(MessageEntityBlockquote(
                offset=start, length=_u16(chunk)))
        parts.append("\n\n")
    return "".join(parts).rstrip() + "\n", entities


CHANNEL_GUIDE_TEXT, CHANNEL_GUIDE_ENTITIES = build_channel_guide()
SETUP_GUIDE_TEXT, SETUP_GUIDE_ENTITIES = build_setup_guide()
