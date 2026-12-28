#!/usr/bin/env python3
# Версия: v1.10
"""
Загружает одно видео из локальной папки в Яндекс.Дзен (студия канала).

Логика одного запуска:
  1. Открывает студию канала, проверяет авторизацию.
  2. Обрабатывает «Черновики»: сверяет карточки из «Черновиков» сначала
     с failed_dir (карантин), затем с archive_dir (архив). Для найденных
     соответствий: открывает редактор, выбирает свободный слот, строго
     проверяет применение даты, публикует, проверяет появление в
     «Ожидают публикации» с временем. Если файл был в карантине —
     переносит в архив; если уже в архиве — оставляет.
  3. Загружает один новый файл из source_dir (самый старый по mtime).
  4. Проверяет, что карточка появилась в «Ожидают публикации» и в ячейке
     времени есть дата и время (HH:MM). Только после этого файл
     переносится в archive_dir.

Коды выхода:
  0 — успешно загружено и запланировано (или --login завершён);
  1 — ошибка (конфиг, ffprobe, браузер, проверка успеха и т. п.);
  2 — нет подходящих файлов в папке;
  3 — капча не пройдена автоматически (требуется ручное прохождение);
  4 — требуется авторизация (файл не перемещается).

Запуск:
  python3 dzen-uploader.py [--config PATH] [--debug]
  python3 dzen-uploader.py --login
"""

import argparse
import configparser
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    SessionNotCreatedException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT_LOG_NAME = "uploader.log"
DRIVER_NAMES = ("chromedriver", "yandexdriver")
DEFAULT_BROWSER_BINARY = "/usr/bin/chromium"
DEFAULT_PAGE_LOAD_TIMEOUT = 120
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
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

DZEN_MAIN_URL = "https://dzen.ru/"
DZEN_STUDIO_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/"
DZEN_PENDING_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/publications?state=pending"
DZEN_DRAFTS_TEMPLATE = "https://dzen.ru/profile/editor/{slug}/publications?state=draft"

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

_WAIT_TIMEOUT = DEFAULT_WAIT_TIMEOUT
_UPLOAD_TIMEOUT = DEFAULT_UPLOAD_TIMEOUT
_DEBUG_MODE = False
_CAPTCHA_BLOCKED = False

TIME_RE = re.compile(r"\d{1,2}:\d{2}")
VER_RE = re.compile(r"\d+\.\d+\.\d+\.\d+")

# --- Селекторы ---

SEL_AVATAR = (By.CSS_SELECTOR, "button[data-testid='profile-avatar']")

SEL_TAB_PENDING = (By.CSS_SELECTOR, "li[role='tab'][aria-label='Ожидают публикации']")
SEL_TAB_DRAFTS = (By.CSS_SELECTOR, "li[role='tab'][aria-label='Черновики']")
SEL_RADIO_VIDEO = (By.CSS_SELECTOR, "input[type='radio'][value='gif']")
SEL_RADIO_SHORTS = (By.CSS_SELECTOR, "input[type='radio'][value='short_video']")
SEL_PUB_ROW = (By.CSS_SELECTOR, "tr[class*='publicationRow']")
SEL_PUB_TITLE = (By.CSS_SELECTOR, "h2[class*='publication-preview__title']")
SEL_PUB_SNIPPET = (By.CSS_SELECTOR, "p[class*='publication-preview__snippet']")
SEL_PUB_PREVIEW_LINK = (By.CSS_SELECTOR, "a[class*='publication-preview__publicationPreview']")
SEL_PUB_MENU_BTN = (By.CSS_SELECTOR, "button[aria-label='Меню публикации']")
SEL_PUB_TIME_CELL = (By.CSS_SELECTOR, "td[style*='width: 84px']")
SEL_PUB_STATUS_CELL = (By.CSS_SELECTOR, "td[style*='width: 108px']")
SEL_LOAD_MORE_SPINNER = (By.CSS_SELECTOR, "div[class*='publications-list__loadingMoreSpinner']")

SEL_ADD_BUTTON = (By.CSS_SELECTOR, "button[data-testid='add-publication-button']")
SEL_MENU_UPLOAD = (By.CSS_SELECTOR, "label[aria-label='Загрузить видео']")
SEL_FILE_INPUT = (By.CSS_SELECTOR, "input[type='file'][name='video-popup__file']")

SEL_MODAL = (By.CSS_SELECTOR, "div[class*='video-editor--modal__content']")
SEL_MODAL_TITLE = (By.CSS_SELECTOR, "h2[class*='video-settings-redesign__title']")
SEL_MODAL_CLOSE = (By.CSS_SELECTOR, "[data-testid='modal-close']")
SEL_PUBLISH_BTN = (By.CSS_SELECTOR, "button[data-testid='publish-btn']")

SEL_TITLE_INPUT_XPATH = (
    "//div[contains(@class,'texteditor__inputWrapper')]"
    "[.//div[contains(@class,'input-wrapper__label') and normalize-space(.)='Название']]"
    "//textarea[contains(@class,'Texteditor-Control') and "
    "not(contains(@class,'_isHidden')) and not(@readonly)]"
)
SEL_TITLE_INPUT = (By.XPATH, SEL_TITLE_INPUT_XPATH)

SEL_DESC_EDITOR = (By.CSS_SELECTOR, "div.ql-editor[contenteditable='true']")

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

SEL_CAPTCHA_TITLE = (By.CSS_SELECTOR, "[data-test-id='not-robot-captcha-title']")
SEL_CAPTCHA_ROOT = (
    By.CSS_SELECTOR,
    "div[role='dialog'][aria-label='Подтвердите, что вы не робот'], "
    "div[class*='CaptchaModal__content']",
)
SEL_CAPTCHA_CHECKBOX_LABEL = (
    By.CSS_SELECTOR,
    "label[for='checkbox:not-robot-captcha-checkbox:input']",
)
SEL_CAPTCHA_CHECKBOX_CONTROL = (
    By.CSS_SELECTOR,
    "div[data-test-id='not-robot-captcha-checkbox']",
)
SEL_CAPTCHA_CHECKBOX_INPUT = (
    By.CSS_SELECTOR,
    "input[data-test-id='not-robot-captcha-checkbox-input']",
)


# ---------------------------------------------------------------------------
# Вспомогательное
# ---------------------------------------------------------------------------

def _exc_msg(exc: Exception) -> str:
    """Возвращает читаемое сообщение из исключения."""
    return getattr(exc, "msg", None) or str(exc) or type(exc).__name__


def _cell_has_time(text: str) -> bool:
    """Есть ли в тексте ячейки время HH:MM."""
    if not text:
        return False
    return bool(TIME_RE.search(text))


def _get_cmd_version(cmd: list[str]) -> str:
    """Возвращает строку с версией из вывода команды.

    Учитывает, что обёртки (например, /usr/bin/chromium в Astra) могут
    печатать несколько строк: сначала путь, потом строку версии.
    Берём последнюю строку, содержащую шаблон версии X.Y.Z.W.
    """
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        out = (res.stdout or "").strip().splitlines()
        for line in reversed(out):
            if VER_RE.search(line):
                return line.strip()
        return out[-1].strip() if out else ""
    except Exception:
        return ""


def _major_version(ver: str) -> str:
    """Возвращает мажорную версию из строки вида '143.0.7499.146'."""
    m = re.search(r"(\d+)\.", ver or "")
    return m.group(1) if m else ""


def _resolve_browser_binary(browser_bin: str) -> str:
    """Если browser_bin — симлинк или скрипт-обёртка, находит реальный бинарник Chromium.

    ChromeDriver вызывает указанный бинарник с --version и парсит вывод.
    Если обёртка печатает лишние строки (например, путь к Preferences) —
    парсинг ломается (cannot parse internal JSON template). Использование
    реального бинарника Chromium-Gost устраняет проблему.
    """
    if not browser_bin or not os.path.exists(browser_bin):
        return browser_bin

    real = os.path.realpath(browser_bin)
    if real != browser_bin and os.path.isfile(real) and os.access(real, os.X_OK):
        logging.info(
            "browser_binary %s — симлинк; использую реальный бинарник %s",
            browser_bin, real,
        )
        return real

    try:
        with open(browser_bin, "rb") as f:
            head = f.read(2)
    except OSError:
        return browser_bin

    if head == b"#!":
        try:
            with open(browser_bin, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read(4096)
            candidates = re.findall(r"(/[^\"'\s]+)", content)
            # сначала — файлы с 'chrom' в пути
            for cand in candidates:
                if "chrom" in cand.lower() and os.path.isfile(cand) and os.access(cand, os.X_OK):
                    logging.info(
                        "browser_binary %s — скрипт-обёртка; использую %s",
                        browser_bin, cand,
                    )
                    return cand
            # затем — любой исполняемый, кроме оболочек
            for cand in candidates:
                if cand in ("/bin/sh", "/bin/bash", "/usr/bin/env"):
                    continue
                if os.path.isfile(cand) and os.access(cand, os.X_OK):
                    logging.info(
                        "browser_binary %s — скрипт-обёртка; использую %s",
                        browser_bin, cand,
                    )
                    return cand
        except OSError:
            pass
        logging.warning(
            "browser_binary %s — скрипт-обёртка; не удалось найти реальный бинарник. "
            "Возможна ошибка ChromeDriver при разборе версии. "
            "Укажите реальный бинарник Chromium-Gost в config.ini (browser_binary).",
            browser_bin,
        )
    return browser_bin


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Выбор файла
# ---------------------------------------------------------------------------

def find_oldest_video(source_dir: Path, extensions: set[str]) -> Path | None:
    """Возвращает самый старый видеофайл по mtime или None, если файлов нет."""
    if not source_dir.is_dir():
        logging.error("Папка с видео не найдена: %s", source_dir)
        return None

    candidates = []
    for entry in source_dir.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in extensions:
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


# ---------------------------------------------------------------------------
# Название
# ---------------------------------------------------------------------------

def truncate_title(title: str, max_len: int = MAX_TITLE_LENGTH) -> str:
    """Обрезает название до max_len символов по границе слова, если возможно."""
    if len(title) <= max_len:
        return title
    truncated = title[:max_len]
    last_space = truncated.rfind(" ")
    if last_space >= max_len // 2:
        return truncated[:last_space].rstrip()
    return truncated.rstrip()


# ---------------------------------------------------------------------------
# Описание (.txt рядом с видео)
# ---------------------------------------------------------------------------

def find_description_file(video_path: Path) -> Path | None:
    """Ищет .txt с тем же именем (без расширения), что у видео, в той же папке."""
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
            logging.warning(
                "Описание (%d символов) обрезано до %d (лимит Дзена)",
                len(our_desc), limit,
            )
            return our_desc[:limit].rstrip()
        return our_desc

    available = limit - len(template) - len(DESCRIPTION_SEPARATOR)
    if available <= 0:
        logging.warning(
            "Шаблон Дзена занимает %d символов — места для нашего описания нет",
            len(template),
        )
        return template

    our_part = our_desc
    if len(our_part) > available:
        logging.warning(
            "Наше описание (%d символов) обрезано до %d (лимит %d, шаблон %d)",
            len(our_desc), available, limit, len(template),
        )
        our_part = our_desc[:available].rstrip()

    return our_part + DESCRIPTION_SEPARATOR + template


# ---------------------------------------------------------------------------
# ffprobe
# ---------------------------------------------------------------------------

def probe_video(video_path: Path, ffprobe_path: str | None) -> dict:
    """Возвращает {'width', 'height', 'duration'} или пустой dict при ошибке."""
    exe = ffprobe_path or "ffprobe"
    cmd = [
        exe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-show_entries", "format=duration",
        "-of", "json",
        str(video_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        logging.error("ffprobe не найден. Установите ffmpeg или задайте ffprobe_path.")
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


# ---------------------------------------------------------------------------
# Браузер
# ---------------------------------------------------------------------------

def resolve_driver_path(config: configparser.ConfigParser) -> str | None:
    """Ищет драйвер в папке скрипта, затем в конфиге, затем Selenium Manager."""
    for name in DRIVER_NAMES:
        candidate = SCRIPT_DIR / name
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
    from_config = config.get("browser", "driver_path", fallback="").strip()
    return from_config or None


def _backup_profile_files(profile_path: Path) -> bool:
    """Резервно копирует Local State и Default/Preferences, если они есть."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    files = [
        profile_path / "Local State",
        profile_path / "Default" / "Preferences",
    ]
    backed = False
    for f in files:
        if f.is_file():
            backup = f.with_name(f.name + f".bak_{ts}")
            try:
                shutil.copy2(f, backup)
                logging.info("Резервная копия: %s -> %s", f, backup)
                backed = True
            except OSError as exc:
                logging.warning("Не удалось сделать копию %s: %s", f, exc)
    return backed


def _create_driver(options: Options, service: Service | None) -> webdriver.Chrome:
    """Создаёт Chrome с переданными options и service."""
    if service is not None:
        driver = webdriver.Chrome(service=service, options=options)
    else:
        driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(DEFAULT_PAGE_LOAD_TIMEOUT)
    return driver


def build_driver(config: configparser.ConfigParser, debug: bool) -> webdriver.Chrome:
    """Создаёт Chromium с постоянным профилем. В debug — видимый."""
    options = Options()
    browser_bin_raw = config.get(
        "browser", "browser_binary", fallback=DEFAULT_BROWSER_BINARY
    ).strip()
    browser_bin = _resolve_browser_binary(browser_bin_raw)
    options.binary_location = browser_bin

    if not debug:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(f"user-agent={USER_AGENT}")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.page_load_strategy = "eager"

    profile_raw = config.get("browser", "profile_dir", fallback="browser_profile").strip()
    profile_path = resolve_path(profile_raw)
    profile_path.mkdir(parents=True, exist_ok=True)
    options.add_argument(f"--user-data-dir={profile_path}")
    logging.info("Профиль браузера: %s", profile_path)

    driver_path = resolve_driver_path(config)
    browser_ver = _get_cmd_version([browser_bin, "--version"])
    if driver_path:
        driver_ver = _get_cmd_version([driver_path, "--version"])
    else:
        driver_ver = "(Selenium Manager)"
    logging.info("Версия браузера: %s", browser_ver or "не определена")
    logging.info("Версия драйвера: %s", driver_ver or "не определена")
    if browser_ver and driver_ver and driver_ver != "(Selenium Manager)":
        bm = _major_version(browser_ver)
        dm = _major_version(driver_ver)
        if bm and dm and bm != dm:
            logging.warning(
                "Мажорные версии браузера (%s) и драйвера (%s) не совпадают — "
                "возможна ошибка SessionNotCreatedException.",
                bm, dm,
            )

    service = Service(executable_path=driver_path)
    try:
        driver = _create_driver(options, service)
        logging.info("Драйвер Chrome создан успешно")
        return driver
    except SessionNotCreatedException as exc:
        msg = _exc_msg(exc)
        logging.error("SessionNotCreatedException при создании драйвера: %s", msg)
        if "cannot parse internal JSON template" in msg:
            logging.warning(
                "Ошибка JSON-шаблона: вероятно, browser_binary — обёртка с лишним "
                "выводом --version, либо несовместимы версии Chrome/ChromeDriver, "
                "либо повреждён профиль. Пробую очистить Local State/Preferences (с бэкапом)."
            )
            _backup_profile_files(profile_path)
            for f in (profile_path / "Local State",
                      profile_path / "Default" / "Preferences"):
                if f.is_file():
                    try:
                        f.unlink()
                        logging.info("Удалён %s", f)
                    except OSError as e:
                        logging.warning("Не удалось удалить %s: %s", f, e)
            try:
                driver = _create_driver(options, service)
                logging.info("Драйвер Chrome создан после очистки профиля")
                return driver
            except SessionNotCreatedException as exc2:
                logging.error("Повторная попытка не удалась: %s", _exc_msg(exc2))
        logging.warning("Пробую Selenium Manager (без executable_path)")
        try:
            driver = _create_driver(options, None)
            logging.info("Драйвер Chrome создан через Selenium Manager")
            return driver
        except WebDriverException as exc3:
            logging.error("Selenium Manager не помог: %s", _exc_msg(exc3))
            raise


# ---------------------------------------------------------------------------
# Утилиты поиска и кликов
# ---------------------------------------------------------------------------

def wait_any(driver: webdriver.Chrome, selector: tuple, timeout: int | None = None):
    """Ждёт появления элемента."""
    if timeout is None:
        timeout = _WAIT_TIMEOUT
    return WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located(selector)
    )


def js_click(driver: webdriver.Chrome, elem) -> None:
    """Клик по элементу через JS — обходит перекрытия и opacity."""
    driver.execute_script("arguments[0].click();", elem)


def safe_click(driver: webdriver.Chrome, elem) -> None:
    """Обычный клик; при перехвате — JS-клик."""
    try:
        elem.click()
    except WebDriverException:
        js_click(driver, elem)


def is_authorized(driver: webdriver.Chrome) -> bool:
    """Проверяет, авторизован ли пользователь в Дзен-студии."""
    current_url = (driver.current_url or "").lower()
    if "passport.yandex" in current_url or "login" in current_url:
        logging.info("URL указывает на страницу входа: %s", current_url)
        return False
    try:
        driver.find_element(*SEL_AVATAR)
        logging.info("Кнопка профиля найдена — пользователь авторизован")
        return True
    except NoSuchElementException:
        logging.info("Кнопка профиля не найдена — пользователь не авторизован")
        return False


def ensure_tab_active(driver: webdriver.Chrome, label: str, timeout: int = 10) -> bool:
    """Проверяет, что активна вкладка с данным aria-label, и переключает при необходимости."""
    selector = (By.CSS_SELECTOR, f"li[role='tab'][aria-label='{label}']")
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            tab = driver.find_element(*selector)
            selected = tab.get_attribute("aria-selected")
            if selected == "true":
                logging.info("Вкладка %r активна", label)
                return True
            safe_click(driver, tab)
            time.sleep(1.5)
            tab = driver.find_element(*selector)
            if tab.get_attribute("aria-selected") == "true":
                logging.info("Вкладка %r активирована кликом", label)
                return True
        except (NoSuchElementException, WebDriverException) as exc:
            logging.debug("Не удалось проверить вкладку %r: %s", label, _exc_msg(exc))
        time.sleep(0.5)
    logging.warning("Не удалось активировать вкладку %r", label)
    return False


# ---------------------------------------------------------------------------
# Капча
# ---------------------------------------------------------------------------

def is_captcha_visible(driver: webdriver.Chrome) -> bool:
    """Проверяет, отображается ли сейчас модальное окно капчи."""
    try:
        titles = driver.find_elements(*SEL_CAPTCHA_TITLE)
        if any(t.is_displayed() for t in titles if t):
            return True
    except WebDriverException:
        pass
    try:
        roots = driver.find_elements(*SEL_CAPTCHA_ROOT)
        if any(r.is_displayed() for r in roots if r):
            return True
    except WebDriverException:
        pass
    return False


def handle_captcha(driver: webdriver.Chrome, debug: bool, context: str = "") -> str:
    """Обнаруживает капчу и пытается нажать чекбокс «Я не робот»."""
    if not is_captcha_visible(driver):
        return "none"

    logging.warning(
        "Обнаружена капча «Подтвердите, что вы не робот»%s",
        f" ({context})" if context else "",
    )

    clicked = False
    for sel in (
        SEL_CAPTCHA_CHECKBOX_LABEL,
        SEL_CAPTCHA_CHECKBOX_CONTROL,
        SEL_CAPTCHA_CHECKBOX_INPUT,
    ):
        try:
            elems = driver.find_elements(*sel)
            if elems:
                safe_click(driver, elems[0])
                clicked = True
                logging.info("Нажат чекбокс капчи «Я не робот»")
                break
        except (NoSuchElementException, WebDriverException) as exc:
            logging.debug("Клик по чекбоксу (%s) не удался: %s", sel, _exc_msg(exc))

    if not clicked:
        logging.warning("Не удалось найти чекбокс капчи для нажатия")

    deadline = time.time() + 6
    while time.time() < deadline:
        if not is_captcha_visible(driver):
            logging.info("Капча исчезла после нажатия чекбокса")
            return "solved"
        time.sleep(0.5)

    if debug:
        logging.warning(
            "Капча не исчезла после чекбокса (вероятно, требуется второе задание). "
            "Ожидаю ручного прохождения в режиме --debug (до %d с)...",
            _UPLOAD_TIMEOUT,
        )
        manual_deadline = time.time() + _UPLOAD_TIMEOUT
        while time.time() < manual_deadline:
            if not is_captcha_visible(driver):
                logging.info("Капча пройдена вручную")
                return "solved"
            time.sleep(1.5)
        logging.error("Капча не пройдена вручную за %d с", _UPLOAD_TIMEOUT)
        return "unresolved"

    logging.error(
        "Капча не исчезла после нажатия чекбокса (вероятно, требуется второе задание). "
        "Нужно ручное прохождение (режим --debug)."
    )
    return "unresolved"


def ensure_no_captcha(driver: webdriver.Chrome, debug: bool, context: str = "") -> bool:
    """Проверяет капчу; если не решена — ставит флаг _CAPTCHA_BLOCKED."""
    global _CAPTCHA_BLOCKED
    status = handle_captcha(driver, debug, context)
    if status == "unresolved":
        _CAPTCHA_BLOCKED = True
        return False
    return True


# ---------------------------------------------------------------------------
# Канал и страницы студии
# ---------------------------------------------------------------------------

def open_studio(driver: webdriver.Chrome, slug: str) -> str:
    """Открывает студию канала. Возвращает 'ok' / 'need_auth' / 'error'."""
    url = DZEN_STUDIO_TEMPLATE.format(slug=slug)
    logging.info("Открываю студию канала: %s", url)
    expected_fragment = f"/profile/editor/{slug}/"

    try:
        driver.get(url)
    except TimeoutException:
        logging.warning(
            "Таймаут загрузки страницы за %d с. Текущий URL: %s",
            DEFAULT_PAGE_LOAD_TIMEOUT, driver.current_url,
        )
    except WebDriverException as exc:
        logging.error("Ошибка при открытии студии: %s", _exc_msg(exc))
        return "error"

    time.sleep(3)
    current_url = driver.current_url or ""

    if expected_fragment not in current_url:
        if not is_authorized(driver):
            logging.info(
                "URL %s не содержит студию, и кнопка профиля отсутствует — "
                "требуется авторизация.",
                current_url,
            )
            return "need_auth"
        logging.error(
            "После перехода URL = %s, ожидался фрагмент %s. "
            "Проверьте channel_slug в конфиге.",
            current_url, expected_fragment,
        )
        return "error"

    if not is_authorized(driver):
        logging.info("Студия открыта, но кнопка профиля не найдена — требуется авторизация.")
        return "need_auth"

    logging.info("Студия канала открыта: %s", current_url)
    return "ok"


def open_pending_tab(driver: webdriver.Chrome, slug: str) -> None:
    """Открывает вкладку «Ожидают публикации» прямой ссылкой."""
    url = DZEN_PENDING_TEMPLATE.format(slug=slug)
    logging.info("Открываю вкладку «Ожидают публикации»: %s", url)
    try:
        driver.get(url)
    except TimeoutException:
        logging.warning("Таймаут загрузки вкладки «Ожидают публикации»")
    time.sleep(3)
    ensure_tab_active(driver, "Ожидают публикации")


def open_drafts_tab(driver: webdriver.Chrome, slug: str) -> None:
    """Открывает вкладку «Черновики» прямой ссылкой."""
    url = DZEN_DRAFTS_TEMPLATE.format(slug=slug)
    logging.info("Открываю вкладку «Черновики»: %s", url)
    try:
        driver.get(url)
    except TimeoutException:
        logging.warning("Таймаут загрузки вкладки «Черновики»")
    time.sleep(3)
    ensure_tab_active(driver, "Черновики")


def apply_type_filter(driver: webdriver.Chrome, kind: str) -> None:
    """Применяет фильтр типа публикаций: Видео (gif) или Ролики (short_video)."""
    selector = SEL_RADIO_SHORTS if kind == "shorts" else SEL_RADIO_VIDEO
    try:
        radio = wait_any(driver, selector, timeout=15)
    except TimeoutException:
        logging.warning("Радиокнопка фильтра типа не найдена")
        return
    js_click(driver, radio)
    time.sleep(1.2)
    logging.info("Фильтр типа применён: %s", kind)


# ---------------------------------------------------------------------------
# Чтение занятых слотов
# ---------------------------------------------------------------------------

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


def _collect_slots_on_screen(driver: webdriver.Chrome) -> set:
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
            text = cells[0].text or ""
        except (StaleElementReferenceException, WebDriverException):
            continue
        parsed = parse_schedule_cell(text)
        if parsed is not None:
            slots.add(parsed)
    return slots


def _scroll_by_one_screen(driver: webdriver.Chrome) -> None:
    """Прокручивает страницу на один экран вниз."""
    try:
        driver.execute_script(
            f"window.scrollBy(0, Math.max(window.innerHeight * {SCROLL_FACTOR}, 400));"
        )
    except WebDriverException:
        pass


def _is_at_page_bottom(driver: webdriver.Chrome) -> bool:
    """Проверяет, достигнут ли конец страницы."""
    try:
        return bool(driver.execute_script(
            "return (window.scrollY + window.innerHeight) >= "
            "(document.body.scrollHeight - 50);"
        ))
    except WebDriverException:
        return False


def read_occupied_slots(driver: webdriver.Chrome, screens: int = 1) -> set:
    """Читает занятые слоты (date, hour) с первых N экранов «Ожидают публикации»."""
    if screens < 1:
        screens = 1

    slots: set = set()
    screens_read = 0

    try:
        WebDriverWait(driver, _WAIT_TIMEOUT).until(
            EC.presence_of_element_located(SEL_PUB_ROW)
        )
    except TimeoutException:
        logging.info("Строк в «Ожидают публикации» нет — считаем список слотов пустым.")
        return set()

    for screen_idx in range(screens):
        screens_read = screen_idx + 1
        current = _collect_slots_on_screen(driver)
        new_slots = current - slots
        slots |= current

        logging.info(
            "Экран %d: слотов на экране %d, новых %d (всего %d)",
            screens_read, len(current), len(new_slots), len(slots),
        )

        if screen_idx >= screens - 1:
            break
        if _is_at_page_bottom(driver):
            logging.info("Достигнут конец страницы после %d экранов.", screens_read)
            break

        _scroll_by_one_screen(driver)
        time.sleep(SCROLL_PAUSE)

        after = _collect_slots_on_screen(driver)
        if not (after - slots):
            time.sleep(SCROLL_EXTRA_PAUSE)
            after2 = _collect_slots_on_screen(driver)
            if not (after2 - slots):
                logging.info(
                    "После прокрутки новых слотов не появилось — "
                    "останавливаюсь на %d экранах.", screens_read,
                )
                break

    try:
        driver.execute_script("window.scrollTo(0, 0);")
        time.sleep(0.5)
    except WebDriverException:
        pass

    if slots:
        pretty = ", ".join(
            f"{d.strftime('%d.%m.%Y')} {h:02d}:00" for d, h in sorted(slots)
        )
        logging.info("Занятые слоты (экранов: %d): %s", screens_read, pretty)
    else:
        logging.info("Занятых слотов не видно (экранов: %d).", screens_read)
    return slots


def find_free_slot(occupied: set, publish_hours: list[int], now_msk: datetime) -> tuple:
    """Возвращает (date, hour) ближайшего свободного слота."""
    min_dt = now_msk + timedelta(hours=1)
    today = now_msk.date()

    logging.info(
        "Поиск слота: сейчас %s, минимум публикации %s",
        now_msk.strftime("%d.%m.%Y %H:%M"),
        min_dt.strftime("%d.%m.%Y %H:%M"),
    )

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


def choose_slot(
    driver: webdriver.Chrome,
    slug: str,
    kind: str,
    schedule_screens: int,
    publish_hours: list[int],
) -> datetime:
    """Открывает «Ожидают публикации», собирает занятые слоты и возвращает дату/время."""
    open_pending_tab(driver, slug)
    apply_type_filter(driver, kind)
    occupied = read_occupied_slots(driver, screens=schedule_screens)
    now_msk = datetime.now(MOSCOW_TZ)
    free_day, free_hour = find_free_slot(occupied, publish_hours, now_msk)
    return datetime(free_day.year, free_day.month, free_day.day, free_hour, 0, tzinfo=MOSCOW_TZ)


# ---------------------------------------------------------------------------
# Форма редактора
# ---------------------------------------------------------------------------

def click_add_and_upload_video(driver: webdriver.Chrome) -> None:
    """Кликает «+» и пункт «Загрузить видео» в выпавшем меню."""
    add_btn = wait_any(driver, SEL_ADD_BUTTON)
    safe_click(driver, add_btn)
    logging.info("Клик по кнопке «+»")

    upload_item = WebDriverWait(driver, _WAIT_TIMEOUT).until(
        EC.element_to_be_clickable(SEL_MENU_UPLOAD)
    )
    safe_click(driver, upload_item)
    logging.info("Клик по пункту «Загрузить видео»")


def send_file(driver: webdriver.Chrome, path: Path) -> None:
    """Передаёт путь к файлу в input[type=file]."""
    file_input = wait_any(driver, SEL_FILE_INPUT)
    file_input.send_keys(str(path))
    logging.info("Файл отправлен в поле ввода: %s", path.name)


def wait_editor(driver: webdriver.Chrome) -> str:
    """Ждёт форму редактора, возвращает её тип: 'video' или 'shorts'."""
    wait_any(driver, SEL_MODAL)
    title_el = wait_any(driver, SEL_MODAL_TITLE)
    title_text = (title_el.text or "").strip().lower()
    if "ролик" in title_text:
        logging.info("Форма редактора: ролик (%r)", title_text)
        return "shorts"
    logging.info("Форма редактора: видео (%r)", title_text)
    return "video"


def set_title(driver: webdriver.Chrome, title: str) -> bool:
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
        logging.error("Не удалось установить название: %s", _exc_msg(exc))
        return False

    logging.info("Название установлено: %r", title)
    return True


def get_description_current(driver: webdriver.Chrome) -> str:
    """Читает текущее значение Quill-описания."""
    try:
        el = driver.find_element(*SEL_DESC_EDITOR)
        return driver.execute_script("return arguments[0].innerText || '';", el) or ""
    except (NoSuchElementException, WebDriverException):
        return ""


def set_description_quill(driver: webdriver.Chrome, text: str) -> bool:
    """Устанавливает описание в Quill contenteditable."""
    try:
        el = wait_any(driver, SEL_DESC_EDITOR, timeout=15)
    except TimeoutException:
        logging.error("Поле описания (Quill) не найдено")
        return False

    try:
        driver.execute_script(
            """
            var el = arguments[0];
            var val = arguments[1];
            el.focus();
            el.innerText = val;
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            """,
            el, text,
        )
        time.sleep(0.3)
        actual = driver.execute_script("return arguments[0].innerText || '';", el) or ""
        if actual.strip() == text.strip():
            logging.info("Описание установлено через JS (%d символов)", len(text))
            return True
        logging.warning(
            "JS-установка описания не подтвердилась (получено %d, ожидалось %d)",
            len(actual), len(text),
        )
    except WebDriverException as exc:
        logging.warning("JS-установка описания не сработала: %s", _exc_msg(exc))

    try:
        safe_click(driver, el)
        time.sleep(0.2)
        el.send_keys(Keys.CONTROL, "a")
        time.sleep(0.2)
        el.send_keys(Keys.DELETE)
        time.sleep(0.2)
        el.send_keys(text)
        time.sleep(0.5)
        actual = driver.execute_script("return arguments[0].innerText || '';", el) or ""
        if actual.strip() == text.strip():
            logging.info("Описание установлено через send_keys (%d символов)", len(text))
            return True
        logging.warning("send_keys-установка описания не подтвердилась")
    except WebDriverException as exc:
        logging.error("send_keys-установка описания не сработала: %s", _exc_msg(exc))
    return False


def apply_description(driver: webdriver.Chrome, our_desc: str, limit: int) -> None:
    """Устанавливает описание: наше + автошаблон Дзена."""
    template = get_description_current(driver)
    logging.info("Автошаблон Дзена: %d символов", len(template))

    if not our_desc and not template:
        logging.info("Описание не задано — поле оставляю пустым")
        return

    final = build_final_description(our_desc, template, limit)
    if final == template:
        logging.info("Итоговое описание совпадает с шаблоном — поле не трогаю")
        return

    if set_description_quill(driver, final):
        logging.info(
            "Описание установлено: наше %d + шаблон %d = %d символов (лимит %d)",
            len(our_desc), len(template), len(final), limit,
        )
    else:
        logging.warning("Не удалось установить описание")


# ---------------------------------------------------------------------------
# Пикер даты/времени
# ---------------------------------------------------------------------------

def open_date_picker(driver: webdriver.Chrome) -> bool:
    """Кликает по полю даты и ждёт открытия пикера (календарь + заголовок месяца)."""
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
        WebDriverWait(driver, 15).until(
            lambda d: (d.find_element(*SEL_PICKER_MONTH).text or "").strip() != ""
        )
    except (TimeoutException, WebDriverException):
        logging.warning("Заголовок месяца не отрисовался за 15 с")
    logging.info("Пикер открыт")
    return True


def pick_month(driver: webdriver.Chrome, target_dt: datetime) -> bool:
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
            logging.error("Заголовок месяца не найден: %s", _exc_msg(exc))
            return False
        if current_title == target_title:
            return True
        try:
            next_btn = driver.find_element(*SEL_PICKER_NEXT_MONTH)
            js_click(driver, next_btn)
        except (NoSuchElementException, WebDriverException) as exc:
            logging.error("Кнопка «Следующий месяц» не найдена: %s", _exc_msg(exc))
            return False
        time.sleep(0.3)
    logging.error("Не удалось дойти до месяца %s", target_title)
    return False


def pick_day(driver: webdriver.Chrome, target_dt: datetime) -> bool:
    """Кликает по доступному дню в календаре (с ожиданием)."""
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


def fill_time_field(driver: webdriver.Chrome, target_dt: datetime) -> bool:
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
            logging.warning(
                "Поле времени содержит %r, ожидалось %r — пробую JS-установку",
                actual, new_value,
            )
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
        logging.error("Не удалось ввести время: %s", _exc_msg(exc))
        return False
    logging.info("Время введено: %s", new_value)
    return True


def wait_picker_valid(driver: webdriver.Chrome, timeout: int | None = None) -> bool:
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


def _fill_schedule_once(driver: webdriver.Chrome, target_dt: datetime) -> bool:
    """Одна попытка заполнить пикер."""
    if not open_date_picker(driver):
        return False
    if not pick_month(driver, target_dt):
        return False
    if not pick_day(driver, target_dt):
        return False
    if not fill_time_field(driver, target_dt):
        return False
    if not wait_picker_valid(driver):
        logging.error(
            "Пикер не стал валидным за %d с — проверьте выбранное время",
            _WAIT_TIMEOUT,
        )
        return False
    try:
        save_btn = driver.find_element(*SEL_PICKER_SAVE)
        js_click(driver, save_btn)
    except (NoSuchElementException, WebDriverException) as exc:
        logging.error("Не удалось нажать «Сохранить»: %s", _exc_msg(exc))
        return False
    logging.info("Кнопка «Сохранить» нажата, жду закрытия пикера")
    try:
        WebDriverWait(driver, 15).until(
            EC.invisibility_of_element_located(SEL_PICKER)
        )
    except TimeoutException:
        logging.warning("Пикер не закрылся за 15 с")
    return True


def check_date_applied(driver: webdriver.Chrome) -> bool:
    """Строгая проверка, что дата применена к форме."""
    try:
        date_input = driver.find_element(*SEL_DATE_INPUT)
        value = date_input.get_attribute("value") or ""
    except (NoSuchElementException, WebDriverException):
        value = ""

    text_right = ""
    try:
        texts = driver.find_elements(*SEL_DATE_VALUE_TEXT)
        for el in texts:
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

    logging.info(
        "Проверка даты: value=%r, text_right=%r, btn=%r",
        value, text_right, btn_text,
    )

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


def fill_schedule(driver: webdriver.Chrome, target_dt: datetime, retries: int = 2) -> bool:
    """Открывает пикер, выбирает дату и время, сохраняет, строго проверяет применение."""
    for attempt in range(retries):
        if attempt > 0:
            logging.info("Повторная попытка выбора даты (%d/%d)", attempt + 1, retries)
        ok = _fill_schedule_once(driver, target_dt)
        if not ok:
            logging.warning("Не удалось заполнить пикер (попытка %d)", attempt + 1)
            time.sleep(1.5)
            continue
        if check_date_applied(driver):
            logging.info("Дата успешно применена (попытка %d)", attempt + 1)
            return True
        logging.warning("Дата не применилась после попытки %d", attempt + 1)
        time.sleep(1.5)
    return False


# ---------------------------------------------------------------------------
# Ожидание загрузки и отправка
# ---------------------------------------------------------------------------

def wait_upload_finished(driver: webdriver.Chrome, timeout: int | None = None) -> bool:
    """Ждёт окончания загрузки файла на сервер (статус «Загрузили ...»)."""
    if timeout is None:
        timeout = _UPLOAD_TIMEOUT
    deadline = time.time() + timeout
    logged = False
    while time.time() < deadline:
        if not ensure_no_captcha(driver, _DEBUG_MODE, "ожидание загрузки видео"):
            return False
        try:
            els = driver.find_elements(*SEL_UPLOAD_MESSAGE)
            for el in els:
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


def submit_publish(driver: webdriver.Chrome, wait_upload: bool = True) -> bool:
    """Ждёт готовности кнопки, кликает отправку, ждёт закрытия формы."""
    global _CAPTCHA_BLOCKED
    if _CAPTCHA_BLOCKED:
        return False

    if wait_upload:
        if not wait_upload_finished(driver, timeout=_UPLOAD_TIMEOUT):
            return False

    if not ensure_no_captcha(driver, _DEBUG_MODE, "перед отправкой"):
        return False

    try:
        btn = WebDriverWait(driver, _WAIT_TIMEOUT).until(
            EC.element_to_be_clickable(SEL_PUBLISH_BTN)
        )
    except TimeoutException:
        logging.error("Кнопка отправки не стала clickable за %d с.", _WAIT_TIMEOUT)
        return False
    except WebDriverException as exc:
        logging.error("Ошибка ожидания кнопки отправки: %s", _exc_msg(exc))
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
        logging.error(
            "Кнопка отправки не содержит «позже» (%r) — дата не применена, не нажимаю",
            text,
        )
        return False

    safe_click(driver, btn)

    deadline = time.time() + _WAIT_TIMEOUT
    while time.time() < deadline:
        status = handle_captcha(driver, _DEBUG_MODE, "после нажатия «Опубликовать»")
        if status == "unresolved":
            _CAPTCHA_BLOCKED = True
            logging.error(
                "Капча не пройдена после нажатия кнопки отправки. "
                "Нужно ручное прохождение (режим --debug)."
            )
            return False
        if status == "solved":
            logging.info("Капча решена после нажатия кнопки — жду закрытия формы")
            time.sleep(1.0)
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

    logging.error(
        "Форма не закрылась за %d с после нажатия «%s».",
        _WAIT_TIMEOUT, text,
    )
    return False


# ---------------------------------------------------------------------------
# Проверка успеха
# ---------------------------------------------------------------------------

def verify_upload(
    driver: webdriver.Chrome,
    slug: str,
    title: str | None,
    snippet: str | None,
    kind: str,
    timeout: int | None = None,
) -> bool:
    """Ищет карточку в «Ожидают публикации» с временем в ячейке."""
    if timeout is None:
        timeout = _UPLOAD_TIMEOUT
    deadline = time.time() + timeout
    attempt = 0

    while time.time() < deadline:
        attempt += 1
        try:
            if attempt == 1 or attempt % 3 == 0:
                open_pending_tab(driver, slug)
                apply_type_filter(driver, kind)
                time.sleep(0.6)

            rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
            logging.info("Проверяю %d строк в «Ожидают публикации» (тип %s)", len(rows), kind)
            for row in rows:
                try:
                    matched = False
                    title_found = None
                    if title:
                        try:
                            h2 = row.find_element(*SEL_PUB_TITLE)
                            t = (h2.text or "").strip()
                            if t == title.strip():
                                matched = True
                                title_found = t
                        except NoSuchElementException:
                            pass
                    elif snippet:
                        if snippet in (row.text or ""):
                            matched = True
                    if not matched:
                        continue

                    time_cell = ""
                    try:
                        cells = row.find_elements(*SEL_PUB_TIME_CELL)
                        if cells:
                            time_cell = (cells[0].text or "").strip()
                    except WebDriverException:
                        pass
                    has_time = _cell_has_time(time_cell)
                    logging.info(
                        "Найдена карточка: title=%r, time_cell=%r, есть_время=%s",
                        title_found or snippet, time_cell, has_time,
                    )
                    if has_time:
                        return True
                    logging.warning(
                        "Карточка найдена, но время не выставлено (только дата) — не успех"
                    )
                except (StaleElementReferenceException, WebDriverException):
                    continue
        except WebDriverException as exc:
            logging.debug("Проверка: %s", _exc_msg(exc))

        if attempt == 1:
            logging.info(
                "Карточка пока не найдена, продолжаем поллинг (до %d с)...",
                timeout,
            )
        time.sleep(VERIFY_POLL_INTERVAL)

    logging.error(
        "Карточка с временем не найдена за %d с в «Ожидают публикации» (тип %s).",
        timeout, kind,
    )
    return False


# ---------------------------------------------------------------------------
# Черновики: сбор, сопоставление, публикация
# ---------------------------------------------------------------------------

def collect_draft_cards(driver: webdriver.Chrome) -> list[dict]:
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
            h2 = row.find_element(*SEL_PUB_TITLE)
            title = (h2.text or "").strip()
        except NoSuchElementException:
            pass
        if not title:
            try:
                snip = row.find_element(*SEL_PUB_SNIPPET)
                snippet = (snip.text or "").strip()
            except (NoSuchElementException, WebDriverException):
                pass
        cards.append({
            "title": title,
            "snippet": snippet,
            "row": row,
        })
    return cards


def _find_file_for_card(card: dict, directory: Path, extensions: set[str]) -> Path | None:
    """Ищет файл в directory, соответствующий карточке (по заголовку или сниппету)."""
    if not directory.is_dir():
        return None
    title = card.get("title")
    snippet = card.get("snippet") or ""
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.lower() not in extensions:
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


def find_matching_draft(
    cards: list[dict],
    failed_dir: Path,
    archive_dir: Path,
    extensions: set[str],
) -> tuple[dict, Path, str] | None:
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


def _try_open_editor_by_preview(driver: webdriver.Chrome, row) -> bool:
    """Открывает редактор кликом по ссылке превью (с обработкой новой вкладки)."""
    try:
        link = row.find_element(*SEL_PUB_PREVIEW_LINK)
    except (NoSuchElementException, WebDriverException):
        return False

    windows_before = list(driver.window_handles)
    try:
        safe_click(driver, link)
    except WebDriverException as exc:
        logging.debug("Клик по превью не сработал: %s", _exc_msg(exc))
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


def _try_open_editor_by_menu(driver: webdriver.Chrome, row) -> bool:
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
        edit_items = driver.find_elements(By.XPATH, edit_xpath)
        clicked = False
        for item in edit_items:
            if item.is_displayed():
                safe_click(driver, item)
                clicked = True
                break
        if not clicked:
            logging.error("Пункт «Редактировать» не найден в меню")
            return False
    except WebDriverException as exc:
        logging.error("Не удалось кликнуть «Редактировать»: %s", _exc_msg(exc))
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
        logging.info("Редактор черновика открыт через меню (кнопка публикации найдена)")
        return True
    except TimeoutException:
        pass

    logging.warning("Редактор черновика не открылся после клика «Редактировать»")
    return False


def try_open_draft_editor(driver: webdriver.Chrome, row) -> bool:
    """Открывает редактор черновика: по превью, затем по меню."""
    if _try_open_editor_by_preview(driver, row):
        return True
    logging.info("Пробую открыть редактор через меню публикации...")
    return _try_open_editor_by_menu(driver, row)


def process_drafts(
    driver: webdriver.Chrome,
    slug: str,
    failed_dir: Path,
    archive_dir: Path,
    extensions: set[str],
    publish_hours: list[int],
    schedule_screens: int,
    debug: bool,
) -> int:
    """Обрабатывает черновики: сверяет «Черновики» с failed_dir, затем с archive_dir."""
    global _CAPTCHA_BLOCKED
    processed = 0
    max_iterations = 20

    for iteration in range(max_iterations):
        logging.info("Обработка черновиков: итерация %d", iteration + 1)
        open_drafts_tab(driver, slug)
        cards = collect_draft_cards(driver)
        logging.info("В «Черновиках» найдено карточек: %d", len(cards))
        for c in cards:
            logging.info(
                "  Черновик: title=%r, snippet=%r",
                c.get("title"), (c.get("snippet") or "")[:60],
            )

        if not cards:
            logging.info("В «Черновиках» нет карточек")
            break

        matched = find_matching_draft(cards, failed_dir, archive_dir, extensions)
        if matched is None:
            logging.info(
                "Не найдено соответствий между «Черновиками» и файлами в карантине/архиве"
            )
            break

        card, file_path, source_kind = matched
        logging.info(
            "Найдено соответствие: карточка title=%r ↔ файл %s (%s)",
            card.get("title"), file_path.name, source_kind,
        )

        kind = "video" if card.get("title") else "shorts"
        apply_type_filter(driver, kind)
        time.sleep(1.0)

        title_search = card.get("title")
        snippet_search = (card.get("snippet") or "")[:40] if not title_search else None
        row = None
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                rows = driver.find_elements(*SEL_PUB_ROW)[:VISIBLE_CARDS_LIMIT]
            except WebDriverException:
                rows = []
            for r in rows:
                try:
                    if title_search:
                        try:
                            h2 = r.find_element(*SEL_PUB_TITLE)
                            if (h2.text or "").strip() == title_search.strip():
                                row = r
                                break
                        except NoSuchElementException:
                            continue
                    elif snippet_search:
                        if snippet_search in (r.text or ""):
                            row = r
                            break
                except (StaleElementReferenceException, WebDriverException):
                    continue
            if row is not None:
                break
            time.sleep(0.5)

        if row is None:
            logging.error("Строка черновика не найдена после фильтра типа")
            break

        if not try_open_draft_editor(driver, row):
            logging.error("Не удалось открыть редактор черновика")
            break

        if not ensure_no_captcha(driver, debug, "в редакторе черновика"):
            break

        try:
            publish_dt = choose_slot(driver, slug, kind, schedule_screens, publish_hours)
            logging.info(
                "Для черновика выбран слот: %s МСК",
                publish_dt.strftime("%d.%m.%Y %H:%M"),
            )
        except RuntimeError as exc:
            logging.error("Не удалось подобрать слот: %s", exc)
            break

        if not fill_schedule(driver, publish_dt):
            logging.error("Не удалось выбрать дату/время для черновика")
            break

        submit_ok = submit_publish(driver, wait_upload=False)
        if _CAPTCHA_BLOCKED:
            logging.error("Капча не пройдена при публикации черновика")
            break
        if not submit_ok:
            logging.warning("submit_publish не подтвердил отправку черновика")

        if not verify_upload(
            driver, slug, title_search, snippet_search, kind,
            timeout=_UPLOAD_TIMEOUT if submit_ok else 90,
        ):
            logging.error(
                "Карточка не найдена в «Ожидают публикации» с временем — "
                "файл остаётся в %s",
                "карантине" if source_kind == "failed" else "архиве",
            )
            break

        if source_kind == "failed":
            move_video_and_description(file_path, archive_dir)
            logging.info("Файл перенесён из карантина в архив: %s", file_path.name)
        else:
            logging.info("Файл уже в архиве: %s", file_path.name)

        processed += 1

    return processed


# ---------------------------------------------------------------------------
# Перенос файлов
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Режим --login
# ---------------------------------------------------------------------------

def do_login(config: configparser.ConfigParser) -> int:
    """Открывает видимый браузер с профилем для ручного входа."""
    options = Options()
    browser_bin_raw = config.get(
        "browser", "browser_binary", fallback=DEFAULT_BROWSER_BINARY
    ).strip()
    browser_bin = _resolve_browser_binary(browser_bin_raw)
    options.binary_location = browser_bin
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1920,1080")
    options.add_argument(f"user-agent={USER_AGENT}")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.page_load_strategy = "eager"

    profile_raw = config.get("browser", "profile_dir", fallback="browser_profile").strip()
    profile_path = resolve_path(profile_raw)
    profile_path.mkdir(parents=True, exist_ok=True)
    options.add_argument(f"--user-data-dir={profile_path}")
    logging.info("Профиль браузера: %s", profile_path)

    driver_path = resolve_driver_path(config)
    service = Service(executable_path=driver_path)
    try:
        driver = _create_driver(options, service)
    except WebDriverException as exc:
        logging.error("Не удалось создать WebDriver: %s", _exc_msg(exc))
        return EXIT_ERROR

    try:
        channel_slug = config.get("upload", "channel_slug", fallback="").strip()
        login_url = (
            DZEN_STUDIO_TEMPLATE.format(slug=channel_slug) if channel_slug else DZEN_MAIN_URL
        )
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


# ---------------------------------------------------------------------------
# Основной сценарий
# ---------------------------------------------------------------------------

def run(config: configparser.ConfigParser, debug: bool) -> int:
    """Выполняет один цикл: черновики → новый файл. Возвращает код выхода."""
    global _WAIT_TIMEOUT, _UPLOAD_TIMEOUT, _DEBUG_MODE, _CAPTCHA_BLOCKED

    _DEBUG_MODE = debug
    _CAPTCHA_BLOCKED = False

    channel_slug = config.get("upload", "channel_slug").strip()
    source_dir = resolve_path(config.get("upload", "source_dir").strip())
    archive_dir = resolve_path(config.get("upload", "archive_dir").strip())
    failed_dir = resolve_path(config.get("upload", "failed_dir").strip())
    ffprobe_path = config.get("upload", "ffprobe_path", fallback="").strip() or None
    extensions_raw = config.get(
        "upload", "video_extensions",
        fallback=".mp4, .mov, .mkv, .webm, .avi",
    )
    extensions = {
        ext.strip().lower() if ext.strip().startswith(".") else "." + ext.strip().lower()
        for ext in extensions_raw.split(",")
        if ext.strip()
    }

    _WAIT_TIMEOUT = config.getint("upload", "wait_timeout", fallback=DEFAULT_WAIT_TIMEOUT)
    _UPLOAD_TIMEOUT = config.getint("upload", "upload_timeout", fallback=DEFAULT_UPLOAD_TIMEOUT)
    if _WAIT_TIMEOUT <= 0:
        logging.error("wait_timeout должен быть положительным, получено %d", _WAIT_TIMEOUT)
        return EXIT_ERROR
    if _UPLOAD_TIMEOUT <= 0:
        logging.error("upload_timeout должен быть положительным, получено %d", _UPLOAD_TIMEOUT)
        return EXIT_ERROR

    logging.info("Канал: %s", channel_slug)
    logging.info("Таймауты: wait_timeout=%d с, upload_timeout=%d с", _WAIT_TIMEOUT, _UPLOAD_TIMEOUT)

    raw_hours = config.get("upload", "publish_hours", fallback="").strip() or DEFAULT_PUBLISH_HOURS
    try:
        publish_hours = parse_publish_hours(raw_hours)
    except ValueError as exc:
        logging.error("Некорректный publish_hours %r: %s", raw_hours, exc)
        return EXIT_ERROR
    logging.info(
        "Слоты публикации (часы): %s",
        ", ".join(f"{h:02d}:00" for h in publish_hours),
    )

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
            logging.warning(
                "schedule_screens=%d меньше 1 — использую %d",
                schedule_screens, DEFAULT_SCHEDULE_SCREENS,
            )
            schedule_screens = DEFAULT_SCHEDULE_SCREENS
    logging.info("Экранов «Ожидают публикации» для чтения: %d", schedule_screens)

    driver = build_driver(config, debug)
    auth_ok = False
    published_from_drafts = 0

    try:
        studio_status = open_studio(driver, channel_slug)
        if studio_status == "need_auth":
            logging.error(
                "Требуется авторизация. Дзен перенаправил на публичную страницу. "
                "Войдите в студию: python3 dzen-uploader.py --login. "
                "Файл остаётся на месте."
            )
            return EXIT_NEED_AUTH
        if studio_status != "ok":
            logging.error("Не удалось открыть студию канала.")
            return EXIT_ERROR
        auth_ok = True

        # --- Шаг 1. Обработка черновиков (карантин + архив) ---
        published_from_drafts = process_drafts(
            driver, channel_slug, failed_dir, archive_dir,
            extensions, publish_hours, schedule_screens, debug,
        )
        if _CAPTCHA_BLOCKED:
            logging.error(
                "Капча не пройдена при обработке черновиков. Требуется ручное прохождение."
            )
            return EXIT_CAPTCHA
        logging.info("Из черновиков опубликовано: %d", published_from_drafts)

        # --- Шаг 2. Обычная загрузка нового файла ---
        video = find_oldest_video(source_dir, extensions)
        if video is None:
            if published_from_drafts:
                logging.info(
                    "В source_dir нет файлов; из черновиков опубликовано: %d — код 0.",
                    published_from_drafts,
                )
                return EXIT_SUCCESS
            logging.info("В папке %s нет подходящих видеофайлов — выходим (код 2).", source_dir)
            return EXIT_NO_FILES
        logging.info("Выбран файл: %s", video.name)

        info = probe_video(video, ffprobe_path)
        if not info:
            logging.error("Не удалось получить параметры видео, файл остаётся на месте.")
            return EXIT_ERROR
        kind_ffprobe = detect_type(info)
        logging.info(
            "Параметры: %dx%d, %.1f с → тип (по ffprobe) %s",
            info["width"], info["height"], info["duration"], kind_ffprobe,
        )

        title_raw = video.stem.strip()
        if not title_raw:
            logging.error("Имя файла не даёт названия: %s", video)
            return EXIT_ERROR
        if len(title_raw) > MAX_TITLE_LENGTH:
            title = truncate_title(title_raw, MAX_TITLE_LENGTH)
            logging.warning(
                "Название (%d символов) обрезано до %d (лимит Дзена): %r",
                len(title_raw), MAX_TITLE_LENGTH, title,
            )
        else:
            title = title_raw

        our_description = read_description(video)

        publish_dt = choose_slot(
            driver, channel_slug, kind_ffprobe, schedule_screens, publish_hours
        )
        logging.info("Выбран слот публикации: %s МСК", publish_dt.strftime("%d.%m.%Y %H:%M"))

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
            logging.error(
                "Не удалось выбрать дату/время (строгая проверка не прошла). Файл в карантин."
            )
            move_video_and_description(video, failed_dir)
            return EXIT_ERROR

        if not ensure_no_captcha(driver, debug, "после выбора даты"):
            return EXIT_CAPTCHA

        submit_ok = submit_publish(driver, wait_upload=True)
        if _CAPTCHA_BLOCKED:
            logging.error(
                "Капча не пройдена автоматически — требуется ручное прохождение. "
                "Файл остаётся на месте."
            )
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
            timeout=_UPLOAD_TIMEOUT if submit_ok else 90,
        ):
            logging.error(
                "Карточка с временем не найдена в «Ожидают публикации». Файл в карантин."
            )
            move_video_and_description(video, failed_dir)
            return EXIT_ERROR

        move_video_and_description(video, archive_dir)
        logging.info(
            "Итог: загружено одно видео — %s, тип %s, слот %s МСК.",
            video.name, kind_form, publish_dt.strftime("%d.%m.%Y %H:%M"),
        )
        if published_from_drafts:
            logging.info("Также из черновиков опубликовано: %d", published_from_drafts)
        return EXIT_SUCCESS

    except WebDriverException as exc:
        logging.error("Ошибка браузера (%s): %s", type(exc).__name__, _exc_msg(exc))
        if not auth_ok:
            logging.error(
                "Ошибка произошла до подтверждения авторизации — файл остаётся на месте."
            )
            return EXIT_NEED_AUTH
        return EXIT_ERROR
    finally:
        try:
            driver.quit()
        except Exception:
            pass
        logging.info("Браузер закрыт.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Загрузка одного видео в Яндекс.Дзен")
    parser.add_argument("--config", default="config.ini", help="Путь к config.ini")
    parser.add_argument("--debug", action="store_true", help="Открыть видимый браузер")
    parser.add_argument(
        "--login", action="store_true",
        help="Открыть браузер для ручного входа в Дзен-студию и сохранить сессию",
    )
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
    logging.info("=== Запуск dzen-uploader (v1.10) ===")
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