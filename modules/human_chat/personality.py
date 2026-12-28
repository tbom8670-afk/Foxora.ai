"""موتور شخصیت روباه: لحن، میزان شوخی و میزان گرمی پاسخ.

قاعدهٔ سخت: در موقعیت جدی (ناراحتی، عزا، توهین، دلگیری) شوخی به صفر می‌رسد و
هیچ ایموجی خندانی استفاده نمی‌شود. در موقعیت عادی، روباه خودمانی، شوخ و
محاوره‌ای است.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Tone:
    humor: int        # 0..3
    warmth: int       # 0..2
    verbosity: int    # 0..2
    serious: bool


def local_hour() -> int:
    try:
        from modules.time_utils import now_local

        return int(now_local().hour)
    except Exception:  # pragma: no cover
        import datetime

        return int(datetime.datetime.now().hour)


def evaluate(intent, understanding, session, *, hour: int | None = None) -> Tone:
    """محاسبهٔ لحن پاسخ از نیت، وضعیت مکالمه و ساعت محلی."""
    current_hour = local_hour() if hour is None else hour
    serious = bool(understanding.serious or getattr(intent, "serious", False))
    if serious:
        return Tone(humor=0, warmth=2, verbosity=1, serious=True)

    humor = int(getattr(intent, "humor", 3))
    warmth = 2 if humor >= 2 else 1
    verbosity = 2 if humor >= 2 else 1

    # شب/سحر: آرام‌تر و کم‌حرف‌تر
    if 0 <= current_hour <= 5:
        humor = min(humor, 2)
        verbosity = 1

    # اگر چند نوبت اخیر جدی بوده، شوخی ناگهانی برنمی‌گردد
    if session.tone == "serious":
        humor = min(humor, 1)
        warmth = 2

    return Tone(humor=humor, warmth=warmth, verbosity=verbosity, serious=False)
