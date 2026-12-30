#!/usr/bin/env python3
# Версия: v1.13
"""
Загружает одно видео из локальной папки в Яндекс.Дзен (студия канала).
Исправления v1.13: описание устанавливается через API Quill (dzen_browser v1.2),
поддерживаются эмодзи; пустой редактор не считается автошаблоном.
"""

import argparse
import configparser
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from dzen_browser import (
    build_driver,
    captcha_blocked,
    configure,
    ensure_no_captcha,
    ensure_tab_active,
    exc_msg,
    get_quill_text,
    handle_captcha,
    is_authorized,
    js_click,
    reset_captcha_blocked,
    safe_click,
    set_quill_text,
    wait_any,
)

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT_LOG_NAME = "uploader.log"
DEFAULT_WAIT_TIMEOUT = 60
DEFAULT_UPLOAD_TIMEOUT = 600
DEFAULT_PUBLISH_HOURS = "9"
DEFAULT_SCHEDULE_SCREENS = 1
VISIBLE_CARDS_LIMIT = 24
VERIFY_POLL_INTERVAL = 5
MAX_TITLE_LENGTH = 140
MAX_DESCRIPTION_VIDEO = 5000
MAX_DESCRIPTION_SHORTS = 200
DESCRIPTION_SEPARATOR = "\n\n"
SCROLL_FACTOR = 0.9
SCROLL_PAUSE = 1.5
SCROLL_EXTRA_PAUSE = 2.0
MOSCOW_TZ = ZoneInfo("Europe/Moscow")

DZEN_STUDIO_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/"
DZEN_PENDING_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/publications?state=pending"
DZEN_DRAFTS_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/publications?state=draft"
DZEN_MAIN_URL = "https://dzen.ru/"

EXIT_SUCCESS = 0
EXIT_ERROR = 1
EXIT_NO_FILES = 2
EXIT_CAPTCHA = 3
EXIT_NEED_AUTH = 4

MONTHS_SHORT = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4,
    "май": 5, "мая": 5, "июн": 6, "июл": 7,
    "авг": 8, "сен": 9, "сент": 9, "окт": 10,
    "ноя": 11, "нояб": 11, "дек": 12,
}
MONTHS_FULL = {
    1: "январь", 2: "февраль", 3: "март", 4: "апрель",
    5: "май", 6: "июнь", 7: "июль", 8: "август",
    9: "сентябрь", 10: "октябрь", 11: "ноябрь", 12: "декабрь",
}

TIME_RE = re.compile(r"\d{1,2}:\d{2}")
_WAIT_TIMEOUT = DEFAULT_WAIT_TIMEOUT
_UPLOAD_TIMEOUT = DEFAULT_UPLOAD_TIMEOUT
_DEBUG_MODE = False

SEL_RADIO_ALL = (By.CSS_SELECTOR, "input[type='radio'][value='all']")
SEL_RADIO_VIDEO = (By.CSS_SELECTOR, "input[type='radio'][value='gif']")
SEL_RADIO_SHORTS = (By.CSS_SELECTOR, "input[type='radio'][value='short_video']")
SEL_PUB_ROW = (By.CSS_SELECTOR, "tr[class*='publicationRow']")
SEL_PUB_TITLE = (By.CSS_SELECTOR, "h2[class*='publication-preview__title']")
SEL_PUB_SNIPPET = (By.CSS_SELECTOR, "p[class*='publication-preview__snippet']")
SEL_PUB_PREVIEW_LINK = (By.CSS_SELECTOR, "a[class*='publication-preview__publicationPreview']")
SEL_PUB_MENU_BTN = (By.CSS_SELECTOR, "button[aria-label='Меню публикации']")
SEL_PUB_TIME_CELL = (By.CSS_SELECTOR, "td[style*='width: 84px']")

SEL_ADD_BUTTON = (By.CSS_SELECTOR, "button[data-testid='add-publication-button']")
SEL_MENU_UPLOAD = (By.CSS_SELECTOR, "label[aria-label='Загрузить видео']")
SEL_FILE_INPUT = (By.CSS_SELECTOR, "input[type='file'][name='video-popup__file']")
SEL_MODAL = (By.CSS_SELECTOR, "div[class*='video-editor--modal__content']")
SEL_MODAL_TITLE = (By.CSS_SELECTOR, "h2[class*='video-settings-redesign__title']")
SEL_PUBLISH_BTN = (By.CSS_SELECTOR, "button[data-testid='publish-btn']")

SEL_TITLE_INPUT_XPATH = (
    "//div[contains(@class,'texteditor__inputWrapper')]"
    "[.//div[contains(@class,'input-wrapper__label') and normalize-space(.)='Название']]"
    "//textarea[contains(@class,'Texteditor-Control') and "
    "not(contains(@class,'_isHidden')) and not(@readonly)]"
)
SEL_TITLE_INPUT = (By.XPATH, SEL_TITLE_INPUT_XPATH)

SEL_DATE_INPUT = (
    By.CSS_SELECTOR,
    "span[class*='video-date-and-time__videoDateAndTimeInput'] input.Textinput-Control",
)
SEL_DATE_VALUE_TEXT = (By.CSS_SELECTOR, "span[class*='video-date-and-time__inputRightValueText']")
SEL_PICKER = (
    By.CSS_SELECTOR,
    "div[data-testid='popup'][class*='video-date-and-time-picker__popup']",
)
SEL_PICKER_CALENDAR = (By.CSS_SELECTOR, "div[data-testid='datepicker-calendar']")
SEL_PICKER_MONTH = (By.CSS_SELECTOR, "span[class*='datepicker-calendar-header__title']")
SEL_PICKER_NEXT_MONTH = (By.CSS_SELECTOR, "button[aria-label='Следующий месяц']")
SEL_PICKER_DAY = (By.CSS_SELECTOR, "td[data-testid='datepicker-calendar-day']")
SEL_PICKER_TIME_INPUT = (
    By.XPATH,
    "//div[contains(@class,'input-wrapper__wrapper')]"
    "[.//div[contains(@class,'input-wrapper__label') and contains(normalize-space(.),'Время')]]"
    "//input[not(@readonly)]",
)
SEL_PICKER_ERROR = (By.CSS_SELECTOR, "div[class*='video-date-and-time-picker__error']")
SEL_PICKER_SAVE = (
    By.XPATH,
    "//div[contains(@class,'video-date-and-time-picker__popupFooter')]"
    "//button[normalize-space(.)='Сохранить']",
)
SEL_UPLOAD_MESSAGE = (By.CSS_SELECTOR, "span[class*='upload-progress__messageUpload']")
SEL_HELPER_TOOLTIP_CLOSE = (By.CSS_SELECTOR, "button[class*='helper-tooltip__closeButton']")


def _norm(text: str | None) -> str:
    """Нормализует строку: NBSP, пробелы, обрезка."""
    s = (text or "").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def _cell_has_time(text: str) -> bool:
    """Есть ли в тексте ячейки время HH:MM."""
    return bool(text and TIME_RE.search(text))


def load_config(config_path: Path) -> configparser.ConfigParser:
    """Загружает и валидирует конфиг."""
    config = configparser.ConfigParser()
    if not config.read(str(config_path), encoding="utf-8"):
        logging.error("Файл конфига не найден: %s", config_path)
        sys.exit(EXIT_ERROR)
    if "upload" not in config:
        logging.error("В конфиге отсутствует секция [upload]")
        sys.exit(EXIT_ERROR)
    for key in ("channel_slug", "source_dir", "archive_dir", "failed_dir"):
        if not config.get("upload", key, fallback="").strip():
            logging.error("В секции [upload] не задан '%s'", key)
            sys.exit(EXIT_ERROR)
    return config


def resolve_path(raw: str) -> Path:
    """Приводит путь из конфига к абсолютному относительно папки скрипта."""
    p = Path(raw)
    if not p.is_absolute():
        p = SCRIPT_DIR / p
    return p


def parse_publish_hours(raw: str) -> list[int]:
    """Парсит строку '9' или '9, 12, 15, 18' в отсортированный список часов."""
    result = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hour = int(part)
        except ValueError:
            raise ValueError(f"не число: {part!r}")
        if not (0 <= hour <= 23):
            raise ValueError(f"час вне диапазона 0–23: {hour}")
        result.append(hour)
    if not result:
        raise ValueError("список часов пуст")
    return sorted(set(result))


def find_oldest_video(source_dir: Path, extensions: set[str]) -> Path | None:
    """Возвращает самый старый видеофайл по mtime или None."""
    if not source_dir.is_dir():
        logging.error("Папка с видео не найдена: %s", source_dir)
        return None
    candidates = []
    for entry in source_dir.iterdir():
        if not entry.is_file() or entry.suffix.lower() not in extensions:
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError as exc:
            logging.warning("Не удалось получить mtime %s: %s", entry.name, exc)
            continue
        candidates.append((mtime, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1]


def truncate_title(title: str, max_len: int = MAX_TITLE_LENGTH) -> str:
    """Обрезает название до max_len символов по границе слова, если возможно."""
    if len(title) <= max_len:
        return title
    truncated = title[:max_len]
    last_space = truncated.rfind(" ")
    if last_space >= max_len // 2:
        return truncated[:last_space].rstrip()
    return truncated.rstrip()


def find_description_file(video_path: Path) -> Path | None:
    """Ищет .txt с тем же именем, что у видео, в той же папке."""
    for ext in (".txt", ".TXT"):
        candidate = video_path.with_suffix(ext)
        if candidate.is_file():
            return candidate
    return None


def read_description(video_path: Path) -> str | None:
    """Читает описание из .txt-файла рядом с видео."""
    desc_path = find_description_file(video_path)
    if desc_path is None:
        return None
    try:
        text = desc_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        logging.warning("Не удалось прочитать описание %s: %s", desc_path.name, exc)
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        logging.info("Файл описания пуст: %s", desc_path.name)
        return None
    logging.info("Описание прочитано: %s (%d символов)", desc_path.name, len(text))
    return text


def build_final_description(our_desc: str, template: str, limit: int) -> str:
    """Склеивает наше описание с автошаблоном Дзена, соблюдая лимит."""
    if not our_desc:
        return template
    if not template:
        if len(our_desc) > limit:
            logging.warning("Описание (%d) обрезано до %d", len(our_desc), limit)
            return our_desc[:limit].rstrip()
        return our_desc
    available = limit - len(template) - len(DESCRIPTION_SEPARATOR)
    if available <= 0:
        logging.warning("Шаблон Дзена занимает %d символов — места нет", len(template))
        return template
    our_part = our_desc
    if len(our_part) > available:
        logging.warning("Наше описание (%d) обрезано до %d", len(our_desc), available)
        our_part = our_desc[:available].rstrip()
    return our_part + DESCRIPTION_SEPARATOR + template


def probe_video(video_path: Path, ffprobe_path: str | None) -> dict:
    """Возвращает {'width', 'height', 'duration'} или пустой dict при ошибке."""
    exe = ffprobe_path or "ffprobe"
    cmd = [
        exe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-show_entries", "format=duration", "-of", "json", str(video_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        logging.error("ffprobe не найден")
        return {}
    except subprocess.TimeoutExpired:
        logging.error("ffprobe не ответил за 30 секунд: %s", video_path)
        return {}
    if result.returncode != 0:
        logging.error("ffprobe вернул код %d: %s", result.returncode, result.stderr.strip())
        return {}
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        logging.error("ffprobe вернул не JSON: %s", exc)
        return {}
    streams = data.get("streams") or []
    if not streams:
        logging.error("ffprobe не нашёл видеопоток: %s", video_path)
        return {}
    width = int(streams[0].get("width") or 0)
    height = int(streams[0].get("height") or 0)
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (ValueError, TypeError):
        duration = 0.0
    if width <= 0 or height <= 0 or duration <= 0:
        logging.error("ffprobe вернул некорректные данные: %s", data)
        return {}
    return {"width": width, "height": height, "duration": duration}


def detect_type(info: dict) -> str:
    """Возвращает 'shorts' или 'video' по критериям Дзена."""
    if info["height"] > info["width"] and 2.0 <= info["duration"] <= 180.0:
        return "shorts"
    return "video"


def open_studio(driver, slug: str) -> str:
    """Открывает студию канала. Возвращает 'ok' / 'need_auth' / 'error'."""
    url = DZEN_STUDIO_TEMPLATE.format(slug=slug)
    logging.info("Открываю студию канала: %s", url)
    expected_fragment = f"/profile/editor/{slug}/"
    try:
        driver.get(url)
    except TimeoutException:
        logging.warning("Таймаут загрузки страницы. URL: %s", driver.current_url)
    except WebDriverException as exc:
        logging.error("Ошибка при открытии студии: %s", exc_msg(exc))
        return "error"
    time.sleep(3)
    current_url = driver.current_url or ""
    if expected_fragment not in current_url:
        if not is_authorized(driver):
            logging.info("URL %s не содержит студию — требуется авторизация.", current_url)
            return "need_auth"
        logging.error("URL = %s, ожидался фрагмент %s. Проверьте channel_slug.", current_url, expected_fragment)
        return "error"
    if not is_authorized(driver):
        return "need_auth"
    logging.info("Студия канала открыта: %s", current_url)
    return "ok"


def open_pending_tab(driver, slug: str) -> None:
    """Открывает вкладку «Ожидают публикации» прямой ссылкой."""
    url = DZEN_PENDING_TEMPLATE.format(slug=slug)
    logging.info("Открываю вкладку «Ожидают публикации»: %s", url)
    try:
        driver.get(url)
    except TimeoutException:
        logging.warning("Таймаут загрузки вкладки «Ожидают публикации»")
    time.sleep(3)
    ensure_tab_active(driver, "Ожидают публикации")


def open_drafts_tab(driver, slug: str) -> None:
    """Открывает вкладку «Черновики» прямой ссылкой."""
    url = DZEN_DRAFTS_TEMPLATE.format(slug=slug)
    logging.info("Открываю вкладку «Черновики»: %s", url)
    try:
        driver.get(url)
    except TimeoutException:
        logging.warning("Таймаут загрузки вкладки «Черновики»")
    time.sleep(3)
    ensure_tab_active(driver, "Черновики")


def apply_type_filter(driver, kind: str) -> None:
    """Применяет фильтр типа публикаций: all, Видео (gif) или Ролики (short_video)."""
    if kind == "all":
        selector = SEL_RADIO_ALL
    elif kind == "shorts":
        selector = SEL_RADIO_SHORTS
    else:
        selector = SEL_RADIO_VIDEO
    try:
        radio = wait_any(driver, selector, timeout=15)
    except TimeoutException:
        logging.warning("Радиокнопка фильтра типа (%s) не найдена", kind)
        return
    js_click(driver, radio)
    time.sleep(1.2)
    logging.info("Фильтр типа применён: %s", kind)


def parse_schedule_cell(text: str) -> tuple | None:
    """Парсит текст ячейки запланированного времени."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    parts = lines[0].split()
    if len(parts) != 2:
        return None
    try:
        day = int(parts[0])
    except ValueError:
        return None
    month = MONTHS_SHORT.get(parts[1].lower().rstrip("."))
    if month is None:
        return None
    time_parts = lines[1].split(":")
    if len(time_parts) != 2:
        return None
    try:
        hour = int(time_parts[0])
    except ValueError:
        return None
    year = None
    if len(lines) >= 3:
        try:
            year = int(lines[2])
        except ValueError:
            year = None
    if year is None:
        year = datetime.now(MOSCOW_TZ).year
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    return (d, hour)


def _collect_slots_on_screen(driver) -> set:
    """Собирает слоты (date, hour) с видимых строк таблицы."""
    slots = set()
    try:
        rows = driver.find_elements(*SEL_PUB_ROW)
    except WebDriverException:
        return slots
    for row in rows:
        try:
            cells = row.find_elements(*SEL_PUB_TIME_CELL)
            if not cells:
                continue
            parsed = parse_schedule_cell(cells[0].text or "")
            if parsed is not None:
                slots.add(parsed)
        except (StaleElementReferenceException, WebDriverException):
            continue
    return slots


def _scroll_by_one_screen(driver) -> None:
    """Прокручивает страницу на один экран вниз."""
    try:
        driver.execute_script(f"window.scrollBy(0, Math.max(window.innerHeight * {SCROLL_FACTOR}, 400));")
    except WebDriverException:
        pass


def _is_at_page_bottom(driver) -> bool:
    """Проверяет, достигнут ли конец страницы."""
    try:
        return bool(driver.execute_script(
            "return (window.scrollY + window.innerHeight) >= (document.body.scrollHeight - 50);"
        ))
    except WebDriverException:
        return False


def read_occupied_slots(driver, screens: int = 1) -> set:
    """Читает занятые слоты (date, hour) с первых N экранов «Ожидают публикации»."""
    if screens < 1:
        screens = 1
    slots: set = set()
    screens_read = 0
    try:
        WebDriverWait(driver, _WAIT_TIMEOUT).until(EC.presence_of_element_located(SEL_PUB_ROW))
    except TimeoutException:
        logging.info("Строк в «Ожидают публикации» нет — список слотов пуст.")
        return set()
    for screen_idx in range(screens):
        screens_read = screen_idx + 1
        current = _collect_slots_on_screen(driver)
        slots |= current
        logging.info("Экран %d: слотов %d (всего %d)", screens_read, len(current), len(slots))
        if screen_idx >= screens - 1 or _is_at_page_bottom(driver):
            break
        _scroll_by_one_screen(driver)
        time.sleep(SCROLL_PAUSE)
        after = _collect_slots_on_screen(driver)
        if not (after - slots):
            time.sleep(SCROLL_EXTRA_PAUSE)
            after2 = _collect_slots_on_screen(driver)
            if not (after2 - slots):
                logging.info("Новых слотов после прокрутки нет — остановка на %d экранах.", screens_read)
                break
    try:
        driver.execute_script("window.scrollTo(0, 0);")
        time.sleep(0.5)
    except WebDriverException:
        pass
    if slots:
        pretty = ", ".join(f"{d.strftime('%d.%m.%Y')} {h:02d}:00" for d, h in sorted(slots))
        logging.info("Занятые слоты (экранов: %d): %s", screens_read, pretty)
    else:
        logging.info("Занятых слотов не видно (экранов: %d).", screens_read)
    return slots


def find_free_slot(occupied: set, publish_hours: list[int], now_msk: datetime) -> tuple:
    """Возвращает (date, hour) ближайшего свободного слота."""
    min_dt = now_msk + timedelta(hours=1)
    today = now_msk.date()
    logging.info("Поиск слота: сейчас %s, минимум %s",
                 now_msk.strftime("%d.%m.%Y %H:%M"), min_dt.strftime("%d.%m.%Y %H:%M"))
    for hour in publish_hours:
        candidate = datetime(today.year, today.month, today.day, hour, 0, tzinfo=MOSCOW_TZ)
        if candidate < min_dt:
            continue
        if (today, hour) not in occupied:
            return (today, hour)
    day = today + timedelta(days=1)
    for _ in range(365 * 2):
        for hour in publish_hours:
            if (day, hour) not in occupied:
                return (day, hour)
        day += timedelta(days=1)
    raise RuntimeError("Не удалось найти свободный слот за 2 года")


def choose_slot(driver, slug: str, kind: str, schedule_screens: int, publish_hours: list[int]) -> datetime:
    """Открывает «Ожидают публикации», собирает занятые слоты и возвращает дату/время."""
    open_pending_tab(driver, slug)
    if not ensure_no_captcha(driver, _DEBUG_MODE, "выбор слота"):
        raise RuntimeError("капча не пройдена")
    apply_type_filter(driver, kind)
    occupied = read_occupied_slots(driver, screens=schedule_screens)
    now_msk = datetime.now(MOSCOW_TZ)
    free_day, free_hour = find_free_slot(occupied, publish_hours, now_msk)
    return datetime(free_day.year, free_day.month, free_day.day, free_hour, 0, tzinfo=MOSCOW_TZ)


def click_add_and_upload_video(driver) -> None:
    """Кликает «+» и пункт «Загрузить видео» в выпавшем меню."""
    add_btn = wait_any(driver, SEL_ADD_BUTTON)
    safe_click(driver, add_btn)
    logging.info("Клик по кнопке «+»")
    upload_item = WebDriverWait(driver, _WAIT_TIMEOUT).until(EC.element_to_be_clickable(SEL_MENU_UPLOAD))
    safe_click(driver, upload_item)
    logging.info("Клик по пункту «Загрузить видео»")


def send_file(driver, path: Path) -> None:
    """Передаёт путь к файлу в input[type=file]."""
    file_input = wait_any(driver, SEL_FILE_INPUT)
    file_input.send_keys(str(path))
    logging.info("Файл отправлен в поле ввода: %s", path.name)


def wait_editor(driver) -> str:
    """Ждёт форму редактора, возвращает её тип: 'video' или 'shorts'."""
    wait_any(driver, SEL_MODAL)
    title_el = wait_any(driver, SEL_MODAL_TITLE)
    title_text = (title_el.text or "").strip().lower()
    if "ролик" in title_text:
        logging.info("Форма редактора: ролик (%r)", title_text)
        return "shorts"
    logging.info("Форма редактора: видео (%r)", title_text)
    return "video"


def set_title(driver, title: str) -> bool:
    """Устанавливает название в форме горизонтального видео."""
    try:
        title_input = wait_any(driver, SEL_TITLE_INPUT, timeout=15)
    except TimeoutException:
        logging.error("Поле «Название» не найдено")
        return False
    try:
        safe_click(driver, title_input)
        time.sleep(0.2)
        title_input.send_keys(Keys.CONTROL, "a")
        time.sleep(0.1)
        title_input.send_keys(Keys.DELETE)
        time.sleep(0.1)
        title_input.send_keys(title)
        time.sleep(0.3)
    except WebDriverException as exc:
        logging.error("Не удалось установить название: %s", exc_msg(exc))
        return False
    logging.info("Название установлено: %r", title)
    return True


def apply_description(driver, our_desc: str, limit: int) -> None:
    """Устанавливает описание: наше + автошаблон Дзена (если он есть)."""
    template = get_quill_text(driver)
    logging.info("Автошаблон Дзена: %d символов", len(template))
    if not our_desc and not template:
        logging.info("Описание не задано — поле оставляю пустым")
        return
    final = build_final_description(our_desc, template, limit)
    if final == template:
        logging.info("Итоговое описание совпадает с шаблоном — поле не трогаю")
        return
    if set_quill_text(driver, final):
        logging.info("Описание установлено: наше %d + шаблон %d = %d (лимит %d)",
                     len(our_desc), len(template), len(final), limit)
    else:
        logging.warning("Не удалось установить описание")


def open_date_picker(driver) -> bool:
    """Кликает по полю даты и ждёт открытия пикера."""
    if not ensure_no_captcha(driver, _DEBUG_MODE, "перед открытием пикера"):
        return False
    try:
        date_input = wait_any(driver, SEL_DATE_INPUT, timeout=15)
    except TimeoutException:
        logging.error("Поле «Запланировать время публикации» не найдено")
        return False
    js_click(driver, date_input)
    logging.info("Клик по полю даты — открываю пикер")
    try:
        wait_any(driver, SEL_PICKER_CALENDAR, timeout=15)
    except TimeoutException:
        logging.error("Пикер не открылся (календарь не появился)")
        return False
    try:
        WebDriverWait(driver, 15).until(lambda d: (d.find_element(*SEL_PICKER_MONTH).text or "").strip() != "")
    except (TimeoutException, WebDriverException):
        logging.warning("Заголовок месяца не отрисовался за 15 с")
    logging.info("Пикер открыт")
    return True


def pick_month(driver, target_dt: datetime) -> bool:
    """Переключает календарь на нужный месяц."""
    target_title = f"{MONTHS_FULL[target_dt.month]} {target_dt.year}"
    deadline_title = time.time() + 15
    while time.time() < deadline_title:
        try:
            month_el = driver.find_element(*SEL_PICKER_MONTH)
            if (month_el.text or "").strip():
                break
        except (NoSuchElementException, WebDriverException):
            pass
        time.sleep(0.3)
    else:
        logging.error("Заголовок месяца не появился за 15 с")
        return False
    for _ in range(24):
        try:
            month_el = driver.find_element(*SEL_PICKER_MONTH)
            current_title = (month_el.text or "").strip().lower()
        except (NoSuchElementException, WebDriverException) as exc:
            logging.error("Заголовок месяца не найден: %s", exc_msg(exc))
            return False
        if current_title == target_title:
            return True
        try:
            next_btn = driver.find_element(*SEL_PICKER_NEXT_MONTH)
            js_click(driver, next_btn)
        except (NoSuchElementException, WebDriverException) as exc:
            logging.error("Кнопка «Следующий месяц» не найдена: %s", exc_msg(exc))
            return False
        time.sleep(0.3)
    logging.error("Не удалось дойти до месяца %s", target_title)
    return False


def pick_day(driver, target_dt: datetime) -> bool:
    """Кликает по доступному дню в календаре."""
    target_day = str(target_dt.day)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            days = driver.find_elements(*SEL_PICKER_DAY)
        except WebDriverException:
            days = []
        for cell in days:
            try:
                text = (cell.text or "").strip()
                cls = cell.get_attribute("class") or ""
            except (StaleElementReferenceException, WebDriverException):
                continue
            if text == target_day and "isAvailable" in cls and "isDisabled" not in cls:
                js_click(driver, cell)
                logging.info("Выбран день: %s", target_day)
                time.sleep(0.3)
                return True
        time.sleep(0.3)
    logging.error("День %s не найден среди доступных", target_day)
    return False


def fill_time_field(driver, target_dt: datetime) -> bool:
    """Вводит время HH:MM в поле «Время GMT+3»."""
    try:
        time_input = wait_any(driver, SEL_PICKER_TIME_INPUT, timeout=10)
    except TimeoutException:
        logging.error("Поле «Время» в пикере не найдено")
        return False
    new_value = f"{target_dt.hour:02d}:{target_dt.minute:02d}"
    try:
        js_click(driver, time_input)
        time.sleep(0.2)
        time_input.send_keys(Keys.CONTROL, "a")
        time.sleep(0.1)
        time_input.send_keys(Keys.DELETE)
        time.sleep(0.1)
        time_input.send_keys(new_value)
        time.sleep(0.3)
        actual = time_input.get_attribute("value") or ""
        if actual.strip() != new_value:
            logging.warning("Поле времени содержит %r, ожидалось %r — JS-установка", actual, new_value)
            driver.execute_script(
                """
                var el = arguments[0];
                var val = arguments[1];
                var proto = window.HTMLInputElement.prototype;
                var setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                setter.call(el, val);
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                """,
                time_input, new_value,
            )
            time.sleep(0.3)
    except WebDriverException as exc:
        logging.error("Не удалось ввести время: %s", exc_msg(exc))
        return False
    logging.info("Время введено: %s", new_value)
    return True


def wait_picker_valid(driver, timeout: int | None = None) -> bool:
    """Ждёт, пока пикер станет валидным: исчезнет ошибка, «Сохранить» активна."""
    if timeout is None:
        timeout = _WAIT_TIMEOUT
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            errs = driver.find_elements(*SEL_PICKER_ERROR)
        except WebDriverException:
            errs = []
        err_visible = any(e.is_displayed() for e in errs if e)
        try:
            btn = driver.find_element(*SEL_PICKER_SAVE)
            btn_disabled = btn.get_attribute("disabled") is not None
        except (NoSuchElementException, WebDriverException):
            btn_disabled = True
        if not err_visible and not btn_disabled:
            return True
        time.sleep(0.5)
    return False


def _fill_schedule_once(driver, target_dt: datetime) -> bool:
    """Одна попытка заполнить пикер."""
    if not ensure_no_captcha(driver, _DEBUG_MODE, "перед выбором даты"):
        return False
    if not open_date_picker(driver):
        return False
    if not pick_month(driver, target_dt):
        return False
    if not ensure_no_captcha(driver, _DEBUG_MODE, "в пикере"):
        return False
    if not pick_day(driver, target_dt):
        return False
    if not fill_time_field(driver, target_dt):
        return False
    if not wait_picker_valid(driver):
        logging.error("Пикер не стал валидным за %d с", _WAIT_TIMEOUT)
        return False
    if not ensure_no_captcha(driver, _DEBUG_MODE, "перед сохранением даты"):
        return False
    try:
        save_btn = driver.find_element(*SEL_PICKER_SAVE)
        js_click(driver, save_btn)
    except (NoSuchElementException, WebDriverException) as exc:
        logging.error("Не удалось нажать «Сохранить»: %s", exc_msg(exc))
        return False
    logging.info("Кнопка «Сохранить» нажата, жду закрытия пикера")
    try:
        WebDriverWait(driver, 15).until(EC.invisibility_of_element_located(SEL_PICKER))
    except TimeoutException:
        logging.warning("Пикер не закрылся за 15 с")
    return True


def check_date_applied(driver) -> bool:
    """Строгая проверка, что дата применена к форме."""
    try:
        date_input = driver.find_element(*SEL_DATE_INPUT)
        value = date_input.get_attribute("value") or ""
    except (NoSuchElementException, WebDriverException):
        value = ""
    text_right = ""
    try:
        for el in driver.find_elements(*SEL_DATE_VALUE_TEXT):
            t = (el.text or "").strip()
            if t:
                text_right = t
                break
    except WebDriverException:
        pass
    btn_text = ""
    try:
        btn = driver.find_element(*SEL_PUBLISH_BTN)
        btn_text = (btn.text or "").strip()
    except (NoSuchElementException, WebDriverException):
        pass
    logging.info("Проверка даты: value=%r, text_right=%r, btn=%r", value, text_right, btn_text)
    if value != "Будет опубликовано":
        logging.warning("Дата не применена: input value=%r", value)
        return False
    if not TIME_RE.search(text_right):
        logging.warning("Дата не применена: в text_right нет времени (%r)", text_right)
        return False
    if "позже" not in btn_text.lower():
        logging.warning("Дата не применена: кнопка не содержит «позже» (%r)", btn_text)
        return False
    return True


def fill_schedule(driver, target_dt: datetime, retries: int = 2) -> bool:
    """Открывает пикер, выбирает дату и время, сохраняет, строго проверяет применение."""
    for attempt in range(retries):
        if captcha_blocked():
            return False
        if attempt > 0:
            logging.info("Повторная попытка выбора даты (%d/%d)", attempt + 1, retries)
        ok = _fill_schedule_once(driver, target_dt)
        if not ok:
            logging.warning("Не удалось заполнить пикер (попытка %d)", attempt + 1)
            time.sleep(1.5)
            continue
        if check_date_applied(driver):
            time.sleep(0.8)
            if check_date_applied(driver):
                logging.info("Дата успешно применена (попытка %d)", attempt + 1)
                return True
        logging.warning("Дата не применилась после попытки %d", attempt + 1)
        time.sleep(1.5)
    return False


def wait_upload_finished(driver, timeout: int | None = None) -> bool:
    """Ждёт окончания загрузки файла на сервер (статус «Загрузили ...»)."""
    if timeout is None:
        timeout = _UPLOAD_TIMEOUT
    deadline = time.time() + timeout
    logged = False
    while time.time() < deadline:
        if not ensure_no_captcha(driver, _DEBUG_MODE, "ожидание загрузки видео"):
            return False
        try:
            for el in driver.find_elements(*SEL_UPLOAD_MESSAGE):
                if el.is_displayed():
                    txt = (el.text or "").strip()
                    if "Загрузили" in txt or "Загружено" in txt:
                        logging.info("Видео загружено на сервер: %r", txt[:80])
                        return True
        except WebDriverException:
            pass
        if not logged:
            logging.info("Жду окончания загрузки видео (до %d с)...", timeout)
            logged = True
        time.sleep(1.0)
    logging.error("Не дождался окончания загрузки видео за %d с.", timeout)
    return False


def submit_publish(driver, wait_upload: bool = True) -> bool:
    """Ждёт готовности кнопки, кликает отправку, ждёт закрытия формы."""
    if captcha_blocked():
        return False
    if wait_upload and not wait_upload_finished(driver, timeout=_UPLOAD_TIMEOUT):
        return False
    if not ensure_no_captcha(driver, _DEBUG_MODE, "перед отправкой"):
        return False
    try:
        btn = WebDriverWait(driver, _WAIT_TIMEOUT).until(EC.element_to_be_clickable(SEL_PUBLISH_BTN))
    except TimeoutException:
        logging.error("Кнопка отправки не стала clickable за %d с.", _WAIT_TIMEOUT)
        return False
    except WebDriverException as exc:
        logging.error("Ошибка ожидания кнопки отправки: %s", exc_msg(exc))
        return False
    try:
        tip_btn = driver.find_element(*SEL_HELPER_TOOLTIP_CLOSE)
        if tip_btn.is_displayed():
            js_click(driver, tip_btn)
            logging.info("Закрыл всплывающую подсказку «Уже можно публиковать»")
            time.sleep(0.3)
    except (NoSuchElementException, WebDriverException):
        pass
    try:
        btn = driver.find_element(*SEL_PUBLISH_BTN)
    except (NoSuchElementException, WebDriverException):
        pass
    text = (btn.text or "").strip()
    logging.info("Кнопка отправки перед кликом: %r", text)
    if "позже" not in text.lower():
        logging.error("Кнопка отправки не содержит «позже» (%r) — не нажимаю", text)
        return False
    safe_click(driver, btn)
    recaptcha_clicked = False
    deadline = time.time() + _WAIT_TIMEOUT
    while time.time() < deadline:
        status = handle_captcha(driver, _DEBUG_MODE, "после нажатия «Опубликовать»")
        if status == "unresolved":
            logging.error("Капча не пройдена после нажатия кнопки отправки.")
            return False
        if status == "solved":
            logging.info("Капча решена после нажатия кнопки — жду закрытия формы")
            time.sleep(1.0)
            if not recaptcha_clicked:
                recaptcha_clicked = True
                try:
                    btn = driver.find_element(*SEL_PUBLISH_BTN)
                    if "позже" in (btn.text or "").lower():
                        safe_click(driver, btn)
                        logging.info("Повторный клик по «Опубликовать позже» после капчи")
                except (NoSuchElementException, WebDriverException):
                    pass
        try:
            modal = driver.find_element(*SEL_MODAL)
            if not modal.is_displayed():
                logging.info("Форма закрылась")
                return True
        except NoSuchElementException:
            logging.info("Форма закрылась")
            return True
        except WebDriverException:
            pass
        time.sleep(0.5)
    logging.error("Форма не закрылась за %d с после нажатия «%s».", _WAIT_TIMEOUT, text)
    return False


def _row_matches_card(row, title: str | None, snippet: str | None) -> bool:
    """Проверяет, соответствует ли строка таблицы заголовку или сниппету."""
    try:
        row_text = _norm(row.text)
    except WebDriverException:
        return False
    nt = _norm(title) if title else ""
    if nt:
        try:
            for h2 in row.find_elements(*SEL_PUB_TITLE):
                t = _norm(h2.text)
                if not t:
                    continue
                if t == nt:
                    return True
                if nt.startswith(t) or t.startswith(nt):
                    return True
                if len(t) >= 15 and t[:30] in nt:
                    return True
        except WebDriverException:
            pass
        if nt[:40] in row_text:
            return True
        return False
    if snippet:
        ns = _norm(snippet)[:40]
        if ns and ns in row_text:
            return True
    return False


def _row_expected_slot(row, expected_dt: datetime | None) -> tuple[bool, str]:
    """Проверяет ячейку времени строки на совпадение с ожидаемым слотом."""
    try:
        cells = row.find_elements(*SEL_PUB_TIME_CELL)
        if not cells:
            return False, ""
        time_cell = (cells[0].text or "").strip()
    except WebDriverException:
        return False, ""
    parsed = parse_schedule_cell(time_cell)
    if parsed is None:
        return False, time_cell
    if expected_dt is None:
        return True, time_cell
    return parsed == (expected_dt.date(), expected_dt.hour), time_cell


def pending_has_card(
    driver,
    slug: str,
    title: str | None,
    snippet: str | None,
    kind: str,
    timeout: int = 30,
) -> bool:
    """Проверяет, есть ли уже карточка в «Ожидают публикации» (без привязки ко времени)."""
    open_pending_tab(driver, slug)
    if not ensure_no_captcha(driver, _DEBUG_MODE, "проверка дубликатов"):
        return False
    apply_type_filter(driver, kind)
    time.sleep(0.5)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
        except WebDriverException:
            rows = []
        for row in rows:
            if _row_matches_card(row, title, snippet):
                return True
        time.sleep(1.0)
    return False


def verify_upload(
    driver,
    slug: str,
    title: str | None,
    snippet: str | None,
    kind: str,
    expected_dt: datetime | None = None,
    timeout: int | None = None,
) -> bool:
    """Ищет карточку в «Ожидают публикации» с ожидаемым слотом; два подтверждения."""
    if timeout is None:
        timeout = _UPLOAD_TIMEOUT
    deadline = time.time() + timeout
    attempt = 0
    confirms = 0
    while time.time() < deadline:
        attempt += 1
        try:
            if attempt == 1 or attempt % 3 == 0:
                open_pending_tab(driver, slug)
                apply_type_filter(driver, kind)
                time.sleep(0.6)
            rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
            logging.info("Проверяю %d строк в «Ожидают публикации» (тип %s)", len(rows), kind)
            found_with_time = False
            for row in rows:
                try:
                    if not _row_matches_card(row, title, snippet):
                        continue
                    slot_ok, time_cell = _row_expected_slot(row, expected_dt)
                    if slot_ok:
                        logging.info("Найдена карточка с нужным слотом: time_cell=%r", time_cell)
                        found_with_time = True
                        break
                    logging.warning(
                        "Карточка найдена, но слот не совпадает (time_cell=%r, ожидалось %s)",
                        time_cell,
                        expected_dt.strftime("%d.%m.%Y %H:00") if expected_dt else "любой",
                    )
                except (StaleElementReferenceException, WebDriverException):
                    continue
            if found_with_time:
                confirms += 1
                logging.info("Подтверждение карточки с временем: %d/2", confirms)
                if confirms >= 2:
                    return True
                time.sleep(1.0)
                continue
            confirms = 0
        except WebDriverException as exc:
            logging.debug("Проверка: %s", exc_msg(exc))
        if attempt == 1:
            logging.info("Карточка пока не найдена, продолжаем поллинг (до %d с)...", timeout)
        time.sleep(VERIFY_POLL_INTERVAL)
    logging.error("Карточка с временем не найдена за %d с в «Ожидают публикации» (тип %s).", timeout, kind)
    return False


def collect_draft_cards(driver) -> list[dict]:
    """Собирает карточки из текущей таблицы «Черновиков»."""
    cards = []
    try:
        rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
    except WebDriverException:
        return cards
    for row in rows:
        title = None
        snippet = ""
        try:
            title = (row.find_element(*SEL_PUB_TITLE).text or "").strip()
        except NoSuchElementException:
            pass
        if not title:
            try:
                snippet = (row.find_element(*SEL_PUB_SNIPPET).text or "").strip()
            except (NoSuchElementException, WebDriverException):
                pass
        cards.append({"title": title, "snippet": snippet, "row": row})
    return cards


def _card_key(card: dict) -> str:
    """Возвращает ключ карточки для дедупликации в рамках запуска."""
    t = _norm(card.get("title") or "")
    if t:
        return t
    s = _norm(card.get("snippet") or "")
    return s[:60] if s else ""


def _find_file_for_card(card: dict, directory: Path, extensions: set[str]) -> Path | None:
    """Ищет файл в directory, соответствующий карточке."""
    if not directory.is_dir():
        return None
    title = card.get("title")
    snippet = card.get("snippet") or ""
    for entry in directory.iterdir():
        if not entry.is_file() or entry.suffix.lower() not in extensions:
            continue
        stem = entry.stem.strip()
        if title:
            if truncate_title(stem, MAX_TITLE_LENGTH).strip() == title.strip():
                return entry
        elif snippet:
            stem_first = stem[:40]
            snippet_first = snippet.strip()[:40]
            if stem_first and snippet_first and (stem_first in snippet or snippet_first in stem):
                return entry
    return None


def find_matching_draft(cards: list[dict], failed_dir: Path, archive_dir: Path,
                        extensions: set[str]) -> tuple[dict, Path, str] | None:
    """Находит карточку, для которой есть файл: сначала в failed_dir, затем в archive_dir."""
    for card in cards:
        fp = _find_file_for_card(card, failed_dir, extensions)
        if fp is not None:
            return (card, fp, "failed")
    for card in cards:
        fp = _find_file_for_card(card, archive_dir, extensions)
        if fp is not None:
            return (card, fp, "archive")
    return None


def find_card_row(driver, title: str | None, snippet: str | None, timeout: int = 10):
    """Находит строку карточки в текущей таблице по заголовку или сниппету."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
        except WebDriverException:
            rows = []
        for r in rows:
            if _row_matches_card(r, title, snippet):
                return r
        time.sleep(0.5)
    return None


def _try_open_editor_by_preview(driver, row) -> bool:
    """Открывает редактор кликом по ссылке превью."""
    try:
        link = row.find_element(*SEL_PUB_PREVIEW_LINK)
    except (NoSuchElementException, WebDriverException):
        return False
    windows_before = list(driver.window_handles)
    try:
        safe_click(driver, link)
    except WebDriverException as exc:
        logging.debug("Клик по превью не сработал: %s", exc_msg(exc))
        return False
    time.sleep(2.0)
    windows_after = list(driver.window_handles)
    if len(windows_after) > len(windows_before):
        new_handles = [h for h in windows_after if h not in windows_before]
        if new_handles:
            driver.switch_to.window(new_handles[0])
            logging.info("Клик по превью открыл новую вкладку — переключился")
    try:
        wait_any(driver, SEL_MODAL, timeout=8)
        logging.info("Редактор черновика открыт (модалка)")
        return True
    except TimeoutException:
        pass
    try:
        wait_any(driver, SEL_PUBLISH_BTN, timeout=5)
        logging.info("Редактор черновика открыт (кнопка публикации найдена)")
        return True
    except TimeoutException:
        pass
    logging.warning("Редактор черновика не открылся после клика по превью")
    return False


def _try_open_editor_by_menu(driver, row) -> bool:
    """Открывает редактор через меню публикации → «Редактировать»."""
    try:
        menu_btn = row.find_element(*SEL_PUB_MENU_BTN)
    except (NoSuchElementException, WebDriverException):
        logging.error("Кнопка меню публикации не найдена")
        return False
    safe_click(driver, menu_btn)
    time.sleep(1.0)
    edit_xpath = (
        "//*[self::button or self::a or self::div or self::span]"
        "[contains(normalize-space(.), 'Редактировать') "
        "or contains(normalize-space(.), 'Продолжить редактирование')]"
    )
    try:
        clicked = False
        for item in driver.find_elements(By.XPATH, edit_xpath):
            if item.is_displayed():
                safe_click(driver, item)
                clicked = True
                break
        if not clicked:
            logging.error("Пункт «Редактировать» не найден в меню")
            return False
    except WebDriverException as exc:
        logging.error("Не удалось кликнуть «Редактировать»: %s", exc_msg(exc))
        return False
    time.sleep(2.0)
    try:
        wait_any(driver, SEL_MODAL, timeout=8)
        logging.info("Редактор черновика открыт через меню")
        return True
    except TimeoutException:
        pass
    try:
        wait_any(driver, SEL_PUBLISH_BTN, timeout=5)
        logging.info("Редактор черновика открыт через меню (кнопка найдена)")
        return True
    except TimeoutException:
        pass
    logging.warning("Редактор черновика не открылся после «Редактировать»")
    return False


def try_open_draft_editor(driver, row) -> bool:
    """Открывает редактор черновика: по превью, затем по меню."""
    if _try_open_editor_by_preview(driver, row):
        return True
    logging.info("Пробую открыть редактор через меню публикации...")
    return _try_open_editor_by_menu(driver, row)


def process_drafts(
    driver,
    slug: str,
    failed_dir: Path,
    archive_dir: Path,
    extensions: set[str],
    publish_hours: list[int],
    schedule_screens: int,
    debug: bool,
    ffprobe_path: str | None,
) -> int:
    """Обрабатывает черновики: пропускает проблемные, не блокируя остальные."""
    processed = 0
    max_iterations = 50
    skipped_keys: set[str] = set()
    processed_keys: set[str] = set()

    for iteration in range(max_iterations):
        logging.info("Обработка черновиков: итерация %d", iteration + 1)
        open_drafts_tab(driver, slug)
        if not ensure_no_captcha(driver, debug, "в черновиках"):
            break
        cards = collect_draft_cards(driver)
        logging.info("В «Черновиках» найдено карточек: %d", len(cards))

        unique_cards: list[dict] = []
        seen_keys: set[str] = set()
        for c in cards:
            key = _card_key(c)
            if not key:
                continue
            if key in seen_keys:
                continue
            seen_keys.add(key)
            if key in skipped_keys or key in processed_keys:
                continue
            unique_cards.append(c)
            logging.info("  К обработке: title=%r, snippet=%r",
                         c.get("title"), (c.get("snippet") or "")[:60])
        if not unique_cards:
            logging.info("Нет новых черновиков для обработки")
            break

        matched = find_matching_draft(unique_cards, failed_dir, archive_dir, extensions)
        if matched is None:
            logging.info("Не найдено соответствий между «Черновиками» и файлами")
            break

        card, file_path, source_kind = matched
        key = _card_key(card)
        title_search = card.get("title")
        snippet_search = (card.get("snippet") or "")[:40] if not title_search else None
        logging.info("Найдено соответствие: карточка %r ↔ файл %s (%s)",
                     title_search or snippet_search, file_path.name, source_kind)

        info = probe_video(file_path, ffprobe_path)
        if not info:
            logging.error("Не удалось получить параметры видео для черновика: %s", file_path.name)
            skipped_keys.add(key)
            continue
        kind = detect_type(info)
        logging.info("Тип черновика по ffprobe: %s", kind)

        if pending_has_card(driver, slug, title_search, snippet_search, kind):
            logging.warning("Черновик %r уже есть в «Ожидают публикации» — пропускаю, чтобы не дублировать", key)
            if source_kind == "failed":
                move_video_and_description(file_path, archive_dir)
                logging.info("Файл перенесён из карантина в архив: %s", file_path.name)
            processed_keys.add(key)
            continue

        try:
            publish_dt = choose_slot(driver, slug, kind, schedule_screens, publish_hours)
            logging.info("Для черновика выбран слот: %s МСК", publish_dt.strftime("%d.%m.%Y %H:%M"))
        except RuntimeError as exc:
            if captcha_blocked():
                break
            logging.error("Не удалось подобрать слот для %r: %s", key, exc)
            skipped_keys.add(key)
            continue

        open_drafts_tab(driver, slug)
        if not ensure_no_captcha(driver, debug, "повторно в черновиках"):
            break
        apply_type_filter(driver, kind)
        time.sleep(1.0)
        row = find_card_row(driver, title_search, snippet_search, timeout=10)
        if row is None:
            logging.warning("Строка не найдена под фильтром %s — пробую «Все»", kind)
            apply_type_filter(driver, "all")
            time.sleep(1.0)
            row = find_card_row(driver, title_search, snippet_search, timeout=10)
        if row is None:
            logging.error("Строка черновика не найдена (%s) — пропускаю", kind)
            skipped_keys.add(key)
            continue

        if not try_open_draft_editor(driver, row):
            logging.error("Не удалось открыть редактор черновика %r — пропускаю", key)
            skipped_keys.add(key)
            continue
        if not ensure_no_captcha(driver, debug, "в редакторе черновика"):
            break

        if not fill_schedule(driver, publish_dt):
            logging.error("Не удалось выбрать дату/время для черновика %r — пропускаю", key)
            skipped_keys.add(key)
            continue

        submit_ok = submit_publish(driver, wait_upload=False)
        if captcha_blocked():
            logging.error("Капча не пройдена при публикации черновика")
            break
        if not submit_ok:
            logging.warning("submit_publish не подтвердил отправку черновика %r", key)

        if not verify_upload(
            driver, slug, title_search, snippet_search, kind,
            expected_dt=publish_dt,
            timeout=_UPLOAD_TIMEOUT if submit_ok else 90,
        ):
            logging.error("Карточка с нужным временем не найдена — пропускаю %r", key)
            skipped_keys.add(key)
            continue

        if source_kind == "failed":
            move_video_and_description(file_path, archive_dir)
            logging.info("Файл перенесён из карантина в архив: %s", file_path.name)
        else:
            logging.info("Файл уже в архиве: %s", file_path.name)
        processed_keys.add(key)
        processed += 1

    return processed


def move_file(src: Path, dst_dir: Path) -> Path:
    """Переносит файл в dst_dir, возвращает финальный путь."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.exists():
        stem = src.stem
        suffix = src.suffix
        i = 1
        while True:
            candidate = dst_dir / f"{stem}__{i}{suffix}"
            if not candidate.exists():
                dst = candidate
                break
            i += 1
    shutil.move(str(src), str(dst))
    return dst


def move_video_and_description(video_path: Path, dst_dir: Path) -> None:
    """Переносит видео и его .txt-описание в целевую папку."""
    desc_path = find_description_file(video_path)
    dst_video = move_file(video_path, dst_dir)
    logging.info("Видео перемещено: %s", dst_video)
    if desc_path is not None:
        try:
            dst_desc = move_file(desc_path, dst_dir)
            logging.info("Описание перемещено: %s", dst_desc)
        except OSError as exc:
            logging.warning("Не удалось перенести описание %s: %s", desc_path, exc)


def do_login(config: configparser.ConfigParser) -> int:
    """Открывает видимый браузер с профилем для ручного входа."""
    try:
        driver = build_driver(config, True)
    except WebDriverException as exc:
        logging.error("Не удалось создать WebDriver: %s", exc_msg(exc))
        return EXIT_ERROR
    try:
        channel_slug = config.get("upload", "channel_slug", fallback="").strip()
        login_url = DZEN_STUDIO_TEMPLATE.format(slug=channel_slug) if channel_slug else DZEN_MAIN_URL
        logging.info("Открываю для ручного входа: %s", login_url)
        try:
            driver.get(login_url)
        except TimeoutException:
            logging.warning("Таймаут загрузки страницы входа — продолжаю в видимом браузере")
        time.sleep(3)
        print()
        print("=" * 70)
        print(f"Открыта страница: {login_url}")
        print("В открытом окне браузера:")
        print("  1. Войдите в Дзен (логин/пароль, код и т. п.).")
        print("  2. Если открылась публичная страница канала или главная —")
        if channel_slug:
            print(f"     перейдите в студию канала: {DZEN_STUDIO_TEMPLATE.format(slug=channel_slug)}")
        else:
            print("     откройте студию нужного канала.")
        print("  3. Вернитесь в терминал и нажмите Enter.")
        print("")
        print("После этого браузер закроется, сессия сохранится в профиле.")
        print("=" * 70)
        input(">>> Нажмите Enter для завершения... ")
        logging.info("Вход завершён, браузер закрывается.")
    finally:
        try:
            driver.quit()
        except Exception:
            pass
        logging.info("Браузер закрыт.")
    return EXIT_SUCCESS


def run(config: configparser.ConfigParser, debug: bool) -> int:
    """Выполняет один цикл: черновики → новый файл. Возвращает код выхода."""
    global _WAIT_TIMEOUT, _UPLOAD_TIMEOUT, _DEBUG_MODE
    _DEBUG_MODE = debug
    reset_captcha_blocked()
    channel_slug = config.get("upload", "channel_slug").strip()
    source_dir = resolve_path(config.get("upload", "source_dir").strip())
    archive_dir = resolve_path(config.get("upload", "archive_dir").strip())
    failed_dir = resolve_path(config.get("upload", "failed_dir").strip())
    ffprobe_path = config.get("upload", "ffprobe_path", fallback="").strip() or None
    extensions_raw = config.get("upload", "video_extensions", fallback=".mp4, .mov, .mkv, .webm, .avi")
    extensions = {
        ext.strip().lower() if ext.strip().startswith(".") else "." + ext.strip().lower()
        for ext in extensions_raw.split(",") if ext.strip()
    }
    _WAIT_TIMEOUT = config.getint("upload", "wait_timeout", fallback=DEFAULT_WAIT_TIMEOUT)
    _UPLOAD_TIMEOUT = config.getint("upload", "upload_timeout", fallback=DEFAULT_UPLOAD_TIMEOUT)
    if _WAIT_TIMEOUT <= 0 or _UPLOAD_TIMEOUT <= 0:
        logging.error("Таймауты должны быть положительными")
        return EXIT_ERROR
    configure(_WAIT_TIMEOUT, _UPLOAD_TIMEOUT, debug)
    logging.info("Канал: %s", channel_slug)
    logging.info("Таймауты: wait_timeout=%d с, upload_timeout=%d с", _WAIT_TIMEOUT, _UPLOAD_TIMEOUT)
    raw_hours = config.get("upload", "publish_hours", fallback="").strip() or DEFAULT_PUBLISH_HOURS
    try:
        publish_hours = parse_publish_hours(raw_hours)
    except ValueError as exc:
        logging.error("Некорректный publish_hours %r: %s", raw_hours, exc)
        return EXIT_ERROR
    logging.info("Слоты публикации (часы): %s", ", ".join(f"{h:02d}:00" for h in publish_hours))
    raw_screens = config.get("upload", "schedule_screens", fallback="").strip()
    if not raw_screens:
        schedule_screens = DEFAULT_SCHEDULE_SCREENS
    else:
        try:
            schedule_screens = int(raw_screens)
        except ValueError:
            logging.error("schedule_screens должно быть целым числом, получено: %r", raw_screens)
            return EXIT_ERROR
        if schedule_screens < 1:
            schedule_screens = DEFAULT_SCHEDULE_SCREENS
    logging.info("Экранов «Ожидают публикации» для чтения: %d", schedule_screens)
    driver = build_driver(config, debug)
    auth_ok = False
    published_from_drafts = 0
    try:
        studio_status = open_studio(driver, channel_slug)
        if studio_status == "need_auth":
            logging.error("Требуется авторизация. Войдите: python3 dzen-uploader.py --login. Файл остаётся на месте.")
            return EXIT_NEED_AUTH
        if studio_status != "ok":
            logging.error("Не удалось открыть студию канала.")
            return EXIT_ERROR
        auth_ok = True
        published_from_drafts = process_drafts(
            driver, channel_slug, failed_dir, archive_dir,
            extensions, publish_hours, schedule_screens, debug, ffprobe_path,
        )
        if captcha_blocked():
            logging.error("Капча не пройдена при обработке черновиков. Требуется ручное прохождение.")
            return EXIT_CAPTCHA
        logging.info("Из черновиков опубликовано: %d", published_from_drafts)
        video = find_oldest_video(source_dir, extensions)
        if video is None:
            if published_from_drafts:
                logging.info("В source_dir нет файлов; из черновиков опубликовано: %d — код 0.", published_from_drafts)
                return EXIT_SUCCESS
            logging.info("В папке %s нет подходящих видеофайлов — выходим (код 2).", source_dir)
            return EXIT_NO_FILES
        logging.info("Выбран файл: %s", video.name)
        info = probe_video(video, ffprobe_path)
        if not info:
            logging.error("Не удалось получить параметры видео, файл остаётся на месте.")
            return EXIT_ERROR
        kind_ffprobe = detect_type(info)
        logging.info("Параметры: %dx%d, %.1f с → тип (по ffprobe) %s",
                     info["width"], info["height"], info["duration"], kind_ffprobe)
        title_raw = video.stem.strip()
        if not title_raw:
            logging.error("Имя файла не даёт названия: %s", video)
            return EXIT_ERROR
        if len(title_raw) > MAX_TITLE_LENGTH:
            title = truncate_title(title_raw, MAX_TITLE_LENGTH)
            logging.warning("Название (%d) обрезано до %d: %r", len(title_raw), MAX_TITLE_LENGTH, title)
        else:
            title = title_raw
        our_description = read_description(video)
        check_title = title if kind_ffprobe == "video" else None
        check_snippet = None if check_title else (our_description or title_raw or "").strip()[:40] or None
        if pending_has_card(driver, channel_slug, check_title, check_snippet, kind_ffprobe):
            logging.warning("Видео уже есть в «Ожидают публикации» — пропускаю, чтобы не дублировать")
            move_video_and_description(video, archive_dir)
            return EXIT_SUCCESS
        try:
            publish_dt = choose_slot(driver, channel_slug, kind_ffprobe, schedule_screens, publish_hours)
            logging.info("Выбран слот публикации: %s МСК", publish_dt.strftime("%d.%m.%Y %H:%M"))
        except RuntimeError as exc:
            logging.error("Не удалось выбрать слот: %s", exc)
            return EXIT_CAPTCHA if captcha_blocked() else EXIT_ERROR
        click_add_and_upload_video(driver)
        send_file(driver, video)
        kind_form = wait_editor(driver)
        if not ensure_no_captcha(driver, debug, "после открытия формы"):
            return EXIT_CAPTCHA
        if kind_form == "video":
            if not set_title(driver, title):
                logging.warning("Название не установлено — продолжаю")
            desc_limit = MAX_DESCRIPTION_VIDEO
        else:
            logging.info("Форма ролика: поля «Название» нет — пропускаю установку названия")
            desc_limit = MAX_DESCRIPTION_SHORTS
        if not ensure_no_captcha(driver, debug, "после установки названия"):
            return EXIT_CAPTCHA
        if our_description:
            apply_description(driver, our_description, desc_limit)
        else:
            logging.info("Описание из .txt не задано — Дзен останется с автошаблоном")
        if not ensure_no_captcha(driver, debug, "после установки описания"):
            return EXIT_CAPTCHA
        if not fill_schedule(driver, publish_dt):
            logging.error("Не удалось выбрать дату/время. Файл в карантин.")
            move_video_and_description(video, failed_dir)
            return EXIT_ERROR
        if not ensure_no_captcha(driver, debug, "после выбора даты"):
            return EXIT_CAPTCHA
        submit_ok = submit_publish(driver, wait_upload=True)
        if captcha_blocked():
            logging.error("Капча не пройдена автоматически. Файл остаётся на месте.")
            return EXIT_CAPTCHA
        if not submit_ok:
            logging.warning("submit_publish не подтвердил отправку — проверяю карточку")
        verify_title = title if kind_form == "video" else None
        verify_snippet = None
        if verify_title is None:
            src_text = (our_description or title_raw or "").strip()
            verify_snippet = src_text[:40] if src_text else None
        if not verify_upload(
            driver, channel_slug, verify_title, verify_snippet, kind_form,
            expected_dt=publish_dt,
            timeout=_UPLOAD_TIMEOUT if submit_ok else 90,
        ):
            logging.error("Карточка с нужным временем не найдена в «Ожидают публикации». Файл в карантин.")
            move_video_and_description(video, failed_dir)
            return EXIT_ERROR
        move_video_and_description(video, archive_dir)
        logging.info("Итог: загружено одно видео — %s, тип %s, слот %s МСК.",
                     video.name, kind_form, publish_dt.strftime("%d.%m.%Y %H:%M"))
        if published_from_drafts:
            logging.info("Также из черновиков опубликовано: %d", published_from_drafts)
        return EXIT_SUCCESS
    except WebDriverException as exc:
        logging.error("Ошибка браузера (%s): %s", type(exc).__name__, exc_msg(exc))
        if not auth_ok:
            logging.error("Ошибка произошла до подтверждения авторизации — файл остаётся на месте.")
            return EXIT_NEED_AUTH
        return EXIT_ERROR
    finally:
        try:
            driver.quit()
        except Exception:
            pass
        logging.info("Браузер закрыт.")


def main() -> int:
    """Точка входа: разбор аргументов, настройка логов, запуск."""
    parser = argparse.ArgumentParser(description="Загрузка одного видео в Яндекс.Дзен")
    parser.add_argument("--config", default="config.ini", help="Путь к config.ini")
    parser.add_argument("--debug", action="store_true", help="Открыть видимый браузер")
    parser.add_argument("--login", action="store_true",
                        help="Открыть браузер для ручного входа в Дзен-студию и сохранить сессию")
    args = parser.parse_args()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = SCRIPT_DIR / config_path
    log_path = SCRIPT_DIR / SCRIPT_LOG_NAME
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_path, mode="a", encoding="utf-8"),
        ],
    )
    logging.info("=== Запуск dzen-uploader (v1.13) ===")
    logging.info("Конфиг: %s", config_path)
    if not config_path.is_file():
        logging.error("Конфиг не найден: %s", config_path)
        return EXIT_ERROR
    config = load_config(config_path)
    if args.login:
        return do_login(config)
    return run(config, args.debug)


if __name__ == "__main__":
    sys.exit(main())