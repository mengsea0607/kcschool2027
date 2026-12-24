"""Khmer lunar date (ចន្ទគតិ) of a Gregorian date: day + កើត/រោច, month, animal year, sak and BE year.

A Python port of the conversion in `momentkh` (https://github.com/ThyrithSor/momentkh, MIT licence,
Copyright (c) Thyrith Sor and the momentkh contributors), which follows Mr. Phylypo Tum's Khmer
calendar algorithm (Soriyatra). The port was checked against momentkh for thousands of dates."""
import datetime as dt

MONTHS = ["មិគសិរ", "បុស្ស", "មាឃ", "ផល្គុន", "ចេត្រ", "ពិសាខ", "ជេស្ឋ", "អាសាឍ", "ស្រាពណ៍", "ភទ្របទ",
          "អស្សុជ", "កត្ដិក", "បឋមាសាឍ", "ទុតិយាសាឍ"]
ANIMALS = ["ជូត", "ឆ្លូវ", "ខាល", "ថោះ", "រោង", "ម្សាញ់", "មមី", "មមែ", "វក", "រកា", "ច", "កុរ"]
SAKS = ["សំរឹទ្ធិស័ក", "ឯកស័ក", "ទោស័ក", "ត្រីស័ក", "ចត្វាស័ក", "បញ្ចស័ក", "ឆស័ក", "សប្តស័ក", "អដ្ឋស័ក", "នព្វស័ក"]
WEEKDAYS = ["អាទិត្យ", "ចន្ទ", "អង្គារ", "ពុធ", "ព្រហស្បតិ៍", "សុក្រ", "សៅរ៍"]
PISAKH, JESTH, CHEIT, KADEUK, MIGASIR, SRAP, PATHAMASADH, TUTIYASADH = 5, 6, 4, 11, 0, 8, 12, 13
KH = str.maketrans("0123456789", "០១២៣៤៥៦៧៨៩")
NEW_YEAR_MOMENTS = {1879: (1879, 4, 12, 11, 36), 1897: (1897, 4, 13, 2, 0), 2011: (2011, 4, 14, 13, 12),
                    2012: (2012, 4, 14, 19, 11), 2013: (2013, 4, 14, 2, 12), 2014: (2014, 4, 14, 8, 7),
                    2015: (2015, 4, 14, 14, 2), 2024: (2024, 4, 13, 22, 17)}


# ---------------------------------------------------------------- Julian day helpers
def _jdn(y, m, d):
    a = (14 - m) // 12
    yy = y + 4800 - a
    mm = m + 12 * a - 3
    return d + (153 * mm + 2) // 5 + 365 * yy + yy // 4 - yy // 100 + yy // 400 - 32045


def _from_jdn(j):
    a = j + 32044
    b = (4 * a + 3) // 146097
    c = a - (146097 * b) // 4
    d = (4 * c + 3) // 1461
    e = c - (1461 * d) // 4
    m = (5 * e + 2) // 153
    return 100 * b + d - 4800 + m // 10, m + 3 - 12 * (m // 10), e - (153 * m + 2) // 5 + 1


def _weekday(y, m, d):
    return (_jdn(y, m, d) + 1) % 7                    # 0 = Sunday


# ---------------------------------------------------------------- calendar arithmetic (BE years)
def _aharkun(be):
    return (be * 292207 + 499) // 800 + 4


def _kromthupul(be):
    return 800 - (be * 292207 + 499) % 800


def _avoman(be):
    return (_aharkun(be) * 11 + 25) % 692


def _bodithey(be):
    a = _aharkun(be)
    return ((a * 11 + 25) // 692 + a + 29) % 30


def _solar_leap(be):
    return _kromthupul(be) <= 207


def _leap_day(be):
    av = _avoman(be)
    if av == 0 and _avoman(be - 1) == 137:
        return True
    if _solar_leap(be):
        return av < 127
    if av == 137 and _avoman(be + 1) == 0:
        return False
    return av < 138


def _leap_month(be):
    b, nb = _bodithey(be), _bodithey(be + 1)
    if b == 25 and nb == 5:
        return False
    return (b == 24 and nb == 6) or b >= 25 or b < 6


def _leap_type(be):
    if _leap_month(be):
        return 1
    if _leap_day(be):
        return 2
    if _leap_month(be - 1):
        prev = be - 1
        while True:
            if _leap_day(prev):
                return 2
            prev -= 1
            if not _leap_month(prev):
                return 0
    return 0


def _days_in_month(month, be):
    lt = _leap_type(be)
    if month == JESTH and lt == 2:
        return 30
    if month in (PATHAMASADH, TUTIYASADH):
        return 30 if lt == 1 else 0
    return 29 if month % 2 == 0 else 30


def _days_in_year(be):
    return {1: 384, 2: 355}.get(_leap_type(be), 354)


def _next_month(month, be):
    if month == JESTH and _leap_type(be) == 1:
        return PATHAMASADH
    if month == KADEUK:
        return MIGASIR
    if month == PATHAMASADH:
        return TUTIYASADH
    if month == TUTIYASADH:
        return SRAP
    return month + 1


def _maybe_be(year, month):
    return year + 543 if month <= 4 else year + 544


# ---------------------------------------------------------------- Khmer New Year (JS year based)
def _aharkun_js(js):
    return (js * 292207 + 373) // 800 + 1


def _avoman_js(js):
    return (_aharkun_js(js) * 11 + 650) % 692


def _kromthupul_js(js):
    return 800 - ((292207 * js + 373) % 800)


def _bodithey_js(js):
    a = _aharkun_js(js)
    return (a + (11 * a + 650) // 692) % 30


def _adhikameas(js):
    b, nb = _bodithey_js(js), _bodithey_js(js + 1)
    if b == 24 and nb == 6:
        return True
    if b == 25 and nb == 5:
        return False
    return b > 24 or b < 6


def _chantrathimeas(js):
    av, nav, pav = _avoman_js(js), _avoman_js(js + 1), _avoman_js(js - 1)
    solar = _kromthupul_js(js) <= 207
    if av == 0 and pav == 137:
        return True
    if solar:
        return av < 127
    if av == 137 and nav == 0:
        return False
    if not solar and av < 138:
        return True
    return pav == 137 and av == 0


def _sun_info(js, sotin):
    r2 = 800 * sotin + _kromthupul_js(js - 1)
    reasey, r3 = divmod(r2, 24350)
    angsar, r4 = divmod(r3, 811)
    libda = r4 // 14 - 3
    avg = 30 * 60 * reasey + 60 * angsar + libda
    s1 = 30 * 60 * 2 + 60 * 20
    left = avg - s1
    if avg < s1:
        left += 30 * 60 * 12
    kaen = left // (30 * 60)
    if kaen <= 2:
        rs = kaen
    elif kaen <= 5:
        rs = 30 * 60 * 6 - left
    elif kaen <= 8:
        rs = left - 30 * 60 * 6
    elif kaen <= 11:
        rs = 30 * 60 * 11 + 60 * 29 + 60 - left
    else:
        rs = -1
    l_reasey, l_angsar, l_libda = rs // (30 * 60), (rs % (30 * 60)) // 60, rs % 60
    if l_angsar >= 15:
        khan, pouichalip = 2 * l_reasey + 1, 60 * (l_angsar - 15) + l_libda
    else:
        khan, pouichalip = 2 * l_reasey, 60 * l_angsar + l_libda
    table = [(35, 0), (32, 35), (27, 67), (22, 94), (13, 116), (5, 129)]
    mult, chhaya = table[khan] if khan <= 5 else (0, 134)
    phol = (pouichalip * mult) // 900 + chhaya
    inaug = avg - phol if kaen <= 5 else avg + phol
    return {"angsar": (inaug % (30 * 60)) // 60, "libda": inaug % 60}


def _new_year_time(js):
    sotins = [363, 364, 365, 366] if _kromthupul_js(js - 1) <= 207 else [362, 363, 364, 365]
    infos = [_sun_info(js, s) for s in sotins]
    hour = minute = 0
    for s in infos:
        if s["angsar"] == 0:
            minutes = 24 * 60 - s["libda"] * 24
            hour, minute = (minutes // 60) % 24, minutes % 60
            break
    return (hour, minute), infos[0]["angsar"]


_ny_cache = {}


def _new_year(ce):
    """-> (new year moment, midnight of Lerng Sak) as naive datetimes"""
    if ce in _ny_cache:
        return _ny_cache[ce]
    js = ce - 638
    (hour, minute), first_angsar = _new_year_time(js)
    bod = _bodithey_js(js)
    if _adhikameas(js - 1) and _chantrathimeas(js - 1):
        bod = (bod + 1) % 30
    lerng_day, lerng_month = (bod - 1, 4) if bod >= 6 else (bod, 5)
    days_of_ny = 4 if first_angsar == 0 else 3
    k_month, k_daynum = _to_lunar(ce, 4, 17, searching=True)
    diff = ((k_month - 4) * 29 + k_daynum) - ((lerng_month - 4) * 29 + lerng_day)
    new_year_jdn = _jdn(ce, 4, 17) - (diff + days_of_ny - 1)
    if ce in NEW_YEAR_MOMENTS:
        y, m, d, hour, minute = NEW_YEAR_MOMENTS[ce]
        new_year_jdn = _jdn(y, m, d)
    y, m, d = _from_jdn(new_year_jdn)
    ly, lm, ld = _from_jdn(new_year_jdn + days_of_ny - 1)
    _ny_cache[ce] = (dt.datetime(y, m, d, hour, minute), dt.datetime(ly, lm, ld))
    return _ny_cache[ce]


# ---------------------------------------------------------------- Gregorian -> lunar
def _to_lunar(year, month, day, searching=False):
    """-> (month index, day number 0..29 where 15.. = រោច) counted from the 1900-01-01 epoch."""
    epoch = _jdn(1900, 1, 1)
    target = _jdn(year, month, day)
    k_month, diff = 1, target - epoch
    if diff > 0:
        while True:
            ey, em, _ = _from_jdn(epoch)
            nxt = _days_in_year(_maybe_be(ey + 1, em))
            if diff > nxt:
                diff -= nxt
                epoch += nxt
            else:
                break
    elif diff < 0:
        while diff < 0:
            ey, em, _ = _from_jdn(epoch)
            cur = _days_in_year(_maybe_be(ey, em))
            diff += cur
            epoch -= cur
    while diff > 0:
        ey, em, _ = _from_jdn(epoch)
        be = _maybe_be(ey, em)
        dim = _days_in_month(k_month, be)
        if diff > dim:
            diff -= dim
            epoch += dim
            k_month = _next_month(k_month, be)
        else:
            break
    final_be = _maybe_be(year, month)
    total = _days_in_month(k_month, final_be)
    if diff >= total:
        diff %= total
        k_month = _next_month(k_month, final_be)
    return k_month, diff


_pisakh_cache = {}


def _pisakha_bochea(year):
    """Midnight of 1រោច ខែពិសាខ: the day the BE year changes."""
    if year not in _pisakh_cache:
        found = dt.datetime(year, 4, 15)
        for m in (4, 5, 6):
            for d in range(1, (dt.date(year + (m == 12), m % 12 + 1, 1) - dt.date(year, m, 1)).days + 1):
                month, num = _to_lunar(year, m, d, searching=True)
                if month == PISAKH and num == 15:
                    found = dt.datetime(year, m, d)
                    break
            else:
                continue
            break
        _pisakh_cache[year] = found
    return _pisakh_cache[year]


def lunar(date):
    """date -> dict(weekday, day, phase 'កើត'|'រោច', month, animal, sak, be) of that Gregorian day."""
    y, m, d = date.year, date.month, date.day
    month, num = _to_lunar(y, m, d)
    when = dt.datetime(y, m, d, 12)                          # noon: the lunar day it belongs to
    be = y + 544 if when >= _pisakha_bochea(y) else y + 543
    animal = ((be + 4) % 12 + 12) % 12
    js = be - 1182
    new_year, lerng_sak = _new_year(y)
    if new_year <= when <= _pisakha_bochea(y):
        animal = (animal + 1) % 12
    if lerng_sak <= when <= _pisakha_bochea(y):
        js += 1
    phase, day = ("កើត", num + 1) if num < 15 else ("រោច", num - 14)
    return {"weekday": WEEKDAYS[_weekday(y, m, d)], "day": day, "phase": phase, "month": MONTHS[month],
            "animal": ANIMALS[animal], "sak": SAKS[js % 10], "be": be, "month_index": month}


def text(date):
    """'ថ្ងៃអង្គារ ១២រោច ខែមិគសិរ ឆ្នាំមមី អដ្ឋស័ក ព.ស. ២៥៧០'"""
    L = lunar(date)
    return (f"ថ្ងៃ{L['weekday']} {str(L['day']).translate(KH)}{L['phase']} ខែ{L['month']} "
            f"ឆ្នាំ{L['animal']} {L['sak']} ព.ស. {str(L['be']).translate(KH)}")
