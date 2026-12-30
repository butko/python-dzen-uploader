#!/usr/bin/env python3
# Версия: v1.2
"""
Браузерная часть dzen-uploader.

Содержит создание WebDriver, разрешение симлинков и скриптов-обёрток
браузера, вспомогательные клики и ожидания, обнаружение и обработку
капчи «Подтвердите, что вы не робот», а также работу с Quill-описанием.
"""

import configparser
import logging
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    SessionNotCreatedException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

SCRIPT_DIR = Path(__file__).resolve().parent
DRIVER_NAMES = ("chromedriver", "yandexdriver")
DEFAULT_BROWSER_BINARY = "/usr/bin/chromium"
DEFAULT_PAGE_LOAD_TIMEOUT = 120
DEFAULT_WAIT_TIMEOUT = 60
DEFAULT_UPLOAD_TIMEOUT = 600
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

VER_RE = re.compile(r"\d+\.\d+\.\d+\.\d+")
PATH_RE = re.compile(r"(/[^\"'\s;]+)")

SEL_AVATAR = (By.CSS_SELECTOR, "button[data-testid='profile-avatar']")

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

SEL_DESC_EDITOR = (By.CSS_SELECTOR, "div.ql-editor[contenteditable='true']")

_WAIT_TIMEOUT = DEFAULT_WAIT_TIMEOUT
_UPLOAD_TIMEOUT = DEFAULT_UPLOAD_TIMEOUT
_DEBUG_MODE = False
_CAPTCHA_BLOCKED = False


def configure(
    wait_timeout: int | None = None,
    upload_timeout: int | None = None,
    debug: bool | None = None,
) -> None:
    """Задаёт таймауты и режим отладки, используемые модулем."""
    global _WAIT_TIMEOUT, _UPLOAD_TIMEOUT, _DEBUG_MODE
    if wait_timeout is not None:
        _WAIT_TIMEOUT = wait_timeout
    if upload_timeout is not None:
        _UPLOAD_TIMEOUT = upload_timeout
    if debug is not None:
        _DEBUG_MODE = debug


def captcha_blocked() -> bool:
    """Возвращает True, если капча не решена и работу нужно остановить."""
    return _CAPTCHA_BLOCKED


def reset_captcha_blocked() -> None:
    """Сбрасывает флаг блокировки капчей."""
    global _CAPTCHA_BLOCKED
    _CAPTCHA_BLOCKED = False


def exc_msg(exc: Exception) -> str:
    """Возвращает читаемое сообщение из исключения."""
    return getattr(exc, "msg", None) or str(exc) or type(exc).__name__


def get_cmd_version(cmd: list[str]) -> str:
    """Возвращает строку с версией из вывода команды.

    Обёртки (например, /usr/bin/chromium в Astra) могут печатать несколько
    строк: сначала путь, потом строку версии. Берём последнюю строку
    с шаблоном X.Y.Z.W.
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


def major_version(ver: str) -> str:
    """Возвращает мажорную версию из строки вида '143.0.7499.146'."""
    m = re.search(r"(\d+)\.", ver or "")
    return m.group(1) if m else ""


def _is_chrome_like(path: str) -> bool:
    """Проверяет, что файл — исполняемый бинарник Chromium/Chrome."""
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return False
    try:
        res = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=15
        )
        out = ((res.stdout or "") + (res.stderr or "")).lower()
        return "chromium" in out or "chrome" in out
    except Exception:
        return False


def resolve_browser_binary(browser_bin: str) -> str:
    """Если browser_bin — симлинк или скрипт-обёртка, находит реальный бинарник."""
    if not browser_bin or not os.path.exists(browser_bin):
        return browser_bin

    real = os.path.realpath(browser_bin)
    if real != browser_bin and _is_chrome_like(real):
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
                content = f.read(8192)
        except OSError:
            return browser_bin

        candidates: list[str] = []

        for m in re.finditer(
            r'(?:CHROME_WRAPPER|LIBDIR)\s*=\s*["\']?([^"\'\s]+)',
            content,
        ):
            candidates.append(m.group(1))

        for m in re.finditer(
            r'^\s*exec\s+(\S+)',
            content,
            flags=re.MULTILINE,
        ):
            candidates.append(m.group(1))

        for cand in PATH_RE.findall(content):
            low = cand.lower()
            if "chrom" in low or "gost" in low:
                candidates.append(cand)

        seen = set()
        for cand in candidates:
            cand = cand.strip().strip("\"'")
            if not cand or cand in seen:
                continue
            seen.add(cand)
            if _is_chrome_like(cand):
                logging.info(
                    "browser_binary %s — скрипт-обёртка; использую %s",
                    browser_bin, cand,
                )
                return cand

        logging.warning(
            "browser_binary %s — скрипт-обёртка; не удалось найти реальный "
            "бинарник Chromium-Gost. Укажите его в config.ini (browser_binary).",
            browser_bin,
        )
    return browser_bin


def _resolve_path(raw: str) -> Path:
    """Приводит путь из конфига к абсолютному относительно папки модуля."""
    p = Path(raw)
    if not p.is_absolute():
        p = SCRIPT_DIR / p
    return p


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
    browser_bin = resolve_browser_binary(browser_bin_raw)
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
    profile_path = _resolve_path(profile_raw)
    profile_path.mkdir(parents=True, exist_ok=True)
    options.add_argument(f"--user-data-dir={profile_path}")
    logging.info("Профиль браузера: %s", profile_path)

    driver_path = resolve_driver_path(config)
    browser_ver = get_cmd_version([browser_bin, "--version"])
    if driver_path:
        driver_ver = get_cmd_version([driver_path, "--version"])
    else:
        driver_ver = "(Selenium Manager)"
    logging.info("Версия браузера: %s", browser_ver or "не определена")
    logging.info("Версия драйвера: %s", driver_ver or "не определена")
    if browser_ver and driver_ver and driver_ver != "(Selenium Manager)":
        bm = major_version(browser_ver)
        dm = major_version(driver_ver)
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
        msg = exc_msg(exc)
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
                logging.error("Повторная попытка не удалась: %s", exc_msg(exc2))
        logging.warning("Пробую Selenium Manager (без executable_path)")
        try:
            driver = _create_driver(options, None)
            logging.info("Драйвер Chrome создан через Selenium Manager")
            return driver
        except WebDriverException as exc3:
            logging.error("Selenium Manager не помог: %s", exc_msg(exc3))
            raise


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
            logging.debug("Не удалось проверить вкладку %r: %s", label, exc_msg(exc))
        time.sleep(0.5)
    logging.warning("Не удалось активировать вкладку %r", label)
    return False


# ---------------------------------------------------------------------------
# Описание (Quill)
# ---------------------------------------------------------------------------

def _compact_text(text: str) -> str:
    """Нормализует текст для сравнения (NBSP, переводы строк, пробелы)."""
    s = (text or "").replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _desc_matches(actual: str, expected: str) -> bool:
    """Проверяет соответствие установленного описания ожидаемому."""
    exp = _compact_text(expected)
    act = _compact_text(actual)
    if not exp:
        return not act
    if act == exp:
        return True
    if len(exp) >= 20 and exp[:40] in act and exp[-40:] in act and len(act) >= len(exp) * 0.7:
        return True
    return False


def get_quill_text(driver: webdriver.Chrome) -> str:
    """Читает текущее значение Quill-описания; пустой редактор -> ''."""
    try:
        el = driver.find_element(*SEL_DESC_EDITOR)
        raw = driver.execute_script("return arguments[0].innerText || '';", el) or ""
    except (NoSuchElementException, WebDriverException):
        return ""
    raw = raw.replace("\u200b", "").replace("\ufeff", "")
    if not raw.strip():
        return ""
    return raw


def set_quill_text(driver: webdriver.Chrome, text: str) -> bool:
    """Устанавливает описание в Quill contenteditable (поддерживает эмодзи)."""
    try:
        el = wait_any(driver, SEL_DESC_EDITOR, timeout=15)
    except TimeoutException:
        logging.error("Поле описания (Quill) не найдено")
        return False

    for attempt in range(2):
        if attempt > 0:
            logging.info("Повторная попытка установки описания")
            time.sleep(0.5)
        try:
            method = driver.execute_script(
                r"""
                var el = arguments[0];
                var val = arguments[1];
                if (!el) return 'no_el';
                try { el.focus(); } catch (e) {}

                function getQuill() {
                    try {
                        if (typeof Quill !== 'undefined' && Quill.find) {
                            var q = Quill.find(el);
                            if (q && q.setText) return q;
                        }
                    } catch (e) {}
                    try {
                        if (el.__quill && el.__quill.setText) return el.__quill;
                    } catch (e) {}
                    try {
                        var parent = el.parentElement;
                        if (parent && parent.__quill && parent.__quill.setText) return parent.__quill;
                    } catch (e) {}
                    try {
                        var cont = el.closest ? el.closest('.ql-container') : null;
                        if (cont && cont.__quill && cont.__quill.setText) return cont.__quill;
                    } catch (e) {}
                    return null;
                }

                var q = getQuill();
                if (q) {
                    try {
                        q.setText(val, 'user');
                        return 'quill_setText';
                    } catch (e) {}
                    try {
                        var lines = val.split('\n');
                        var html = lines.map(function(line) {
                            var esc = line.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
                            return esc ? '<p>' + esc + '</p>' : '<p><br></p>';
                        }).join('');
                        q.clipboard.dangerouslyPasteHTML(0, html, 'user');
                        return 'quill_pasteHTML';
                    } catch (e) {}
                }

                try {
                    var sel = window.getSelection();
                    var range = document.createRange();
                    range.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.execCommand('delete', false, null);
                } catch (e) {}

                try {
                    var dt = new DataTransfer();
                    dt.setData('text/plain', val);
                    var evt = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
                    el.dispatchEvent(evt);
                    return 'paste_event';
                } catch (e) {}

                try {
                    el.focus();
                    document.execCommand('insertText', false, val);
                    return 'exec_insertText';
                } catch (e) {}

                try {
                    var esc = val.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
                    el.innerHTML = '<p>' + esc.replace(/\n/g, '</p><p>') + '</p>';
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    return 'innerHTML_fallback';
                } catch (e) {}
                return 'failed';
                """,
                el, text,
            )
        except WebDriverException as exc:
            logging.warning("JS-установка описания не сработала: %s", exc_msg(exc))
            method = "js_exc"

        time.sleep(0.4)
        actual = get_quill_text(driver)
        if _desc_matches(actual, text):
            logging.info("Описание установлено (%s): %d символов (получено %d)",
                         method, len(text), len(actual))
            return True
        logging.warning(
            "Установка описания методом %s не подтвердилась (ожидалось %d, получено %d)",
            method, len(text), len(actual),
        )

    if any(ord(ch) > 0xFFFF for ch in text):
        logging.warning("send_keys пропущен: в описании есть символы вне BMP (эмодзи)")
        return False
    try:
        el = wait_any(driver, SEL_DESC_EDITOR, timeout=10)
        safe_click(driver, el)
        time.sleep(0.2)
        el.send_keys(Keys.CONTROL, "a")
        time.sleep(0.2)
        el.send_keys(Keys.DELETE)
        time.sleep(0.2)
        el.send_keys(text)
        time.sleep(0.5)
        actual = get_quill_text(driver)
        if _desc_matches(actual, text):
            logging.info("Описание установлено через send_keys (%d символов)", len(text))
            return True
        logging.warning("send_keys-установка описания не подтвердилась")
    except WebDriverException as exc:
        logging.error("send_keys-установка описания не сработала: %s", exc_msg(exc))
    return False


# ---------------------------------------------------------------------------
# Капча
# ---------------------------------------------------------------------------

def _captcha_visible_here(driver: webdriver.Chrome) -> bool:
    """Проверяет капчу в текущем контексте (документ, фрейм или окно)."""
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


def _find_captcha_context(driver: webdriver.Chrome):
    """Ищет капчу в основном документе, iframe и других окнах."""
    if _captcha_visible_here(driver):
        return ("main", None)

    try:
        frame_count = len(driver.find_elements(By.TAG_NAME, "iframe"))
    except WebDriverException:
        frame_count = 0
    for idx in range(frame_count):
        try:
            frames = driver.find_elements(By.TAG_NAME, "iframe")
            driver.switch_to.frame(frames[idx])
        except (IndexError, WebDriverException):
            continue
        try:
            if _captcha_visible_here(driver):
                return ("frame", idx)
        finally:
            try:
                driver.switch_to.default_content()
            except WebDriverException:
                pass

    try:
        handles = list(driver.window_handles)
        current = driver.current_window_handle
    except WebDriverException:
        handles = []
        current = None
    for h in handles:
        if h == current:
            continue
        try:
            driver.switch_to.window(h)
        except WebDriverException:
            continue
        try:
            if _captcha_visible_here(driver):
                return ("window", h)
            try:
                inner_count = len(driver.find_elements(By.TAG_NAME, "iframe"))
            except WebDriverException:
                inner_count = 0
            for idx in range(inner_count):
                try:
                    inner = driver.find_elements(By.TAG_NAME, "iframe")
                    driver.switch_to.frame(inner[idx])
                except (IndexError, WebDriverException):
                    continue
                try:
                    if _captcha_visible_here(driver):
                        return ("window_frame", (h, idx))
                finally:
                    try:
                        driver.switch_to.default_content()
                    except WebDriverException:
                        pass
        finally:
            if current:
                try:
                    driver.switch_to.window(current)
                except WebDriverException:
                    pass
    return None


def _switch_to_context(driver: webdriver.Chrome, loc) -> None:
    """Переходит в контекст, где найдена капча."""
    kind, payload = loc
    if kind == "main":
        driver.switch_to.default_content()
    elif kind == "frame":
        driver.switch_to.default_content()
        frames = driver.find_elements(By.TAG_NAME, "iframe")
        driver.switch_to.frame(frames[payload])
    elif kind == "window":
        driver.switch_to.window(payload)
    elif kind == "window_frame":
        handle, idx = payload
        driver.switch_to.window(handle)
        driver.switch_to.default_content()
        frames = driver.find_elements(By.TAG_NAME, "iframe")
        driver.switch_to.frame(frames[idx])


def _simulate_mouse_move(driver: webdriver.Chrome, elem) -> None:
    """Имитирует движение мыши к элементу перед кликом."""
    try:
        actions = ActionChains(driver)
        actions.move_to_element(elem).pause(0.15)
        actions.move_by_offset(4, 3).pause(0.1)
        actions.move_by_offset(-3, -2).pause(0.1)
        actions.move_to_element(elem).pause(0.1)
        actions.perform()
    except WebDriverException:
        pass
    try:
        driver.execute_script(
            """
            var el = arguments[0];
            var r = el.getBoundingClientRect();
            var cx = r.left + r.width / 2;
            var cy = r.top + r.height / 2;
            var pts = [[cx - 30, cy - 20], [cx - 10, cy - 5], [cx, cy]];
            for (var i = 0; i < pts.length; i++) {
                el.dispatchEvent(new MouseEvent('mousemove', {
                    bubbles: true, clientX: pts[i][0], clientY: pts[i][1]
                }));
            }
            el.dispatchEvent(new MouseEvent('mouseover', {
                bubbles: true, clientX: cx, clientY: cy
            }));
            """,
            elem,
        )
    except WebDriverException:
        pass


def _click_captcha_checkbox(driver: webdriver.Chrome, loc) -> bool:
    """Переходит в контекст капчи, имитирует движение мыши и кликает чекбокс."""
    orig_handle = None
    try:
        orig_handle = driver.current_window_handle
    except WebDriverException:
        pass
    clicked = False
    try:
        _switch_to_context(driver, loc)
        for sel in (
            SEL_CAPTCHA_CHECKBOX_LABEL,
            SEL_CAPTCHA_CHECKBOX_CONTROL,
            SEL_CAPTCHA_CHECKBOX_INPUT,
        ):
            try:
                elems = driver.find_elements(*sel)
            except WebDriverException:
                elems = []
            for el in elems:
                try:
                    if not el.is_displayed():
                        continue
                except WebDriverException:
                    continue
                _simulate_mouse_move(driver, el)
                time.sleep(0.2)
                safe_click(driver, el)
                clicked = True
                break
            if clicked:
                break
    except WebDriverException as exc:
        logging.debug("Клик по чекбоксу капчи не удался: %s", exc_msg(exc))
    finally:
        try:
            driver.switch_to.default_content()
        except WebDriverException:
            pass
        if orig_handle:
            try:
                driver.switch_to.window(orig_handle)
            except WebDriverException:
                pass
    return clicked


def is_captcha_visible(driver: webdriver.Chrome) -> bool:
    """Проверяет, отображается ли капча в любом контексте."""
    return _find_captcha_context(driver) is not None


def handle_captcha(
    driver: webdriver.Chrome,
    debug: bool | None = None,
    context: str = "",
) -> str:
    """Обнаруживает капчу в любом контексте и пытается решить её."""
    if debug is None:
        debug = _DEBUG_MODE
    loc = _find_captcha_context(driver)
    if loc is None:
        return "none"

    kind, payload = loc
    if kind == "main":
        desc = "основной документ"
    elif kind == "frame":
        desc = f"iframe #{payload}"
    elif kind == "window":
        desc = f"окно {payload}"
    elif kind == "window_frame":
        desc = f"окно {payload[0]}, iframe #{payload[1]}"
    else:
        desc = str(kind)
    logging.warning(
        "Обнаружена капча «Подтвердите, что вы не робот» (%s)%s",
        desc, f" ({context})" if context else "",
    )

    clicked = _click_captcha_checkbox(driver, loc)
    if clicked:
        logging.info("Нажат чекбокс капчи «Я не робот» (%s)", desc)
    else:
        logging.warning("Не удалось найти чекбокс капчи для нажатия (%s)", desc)

    deadline = time.time() + 8
    while time.time() < deadline:
        if _find_captcha_context(driver) is None:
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
            if _find_captcha_context(driver) is None:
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


def ensure_no_captcha(
    driver: webdriver.Chrome,
    debug: bool | None = None,
    context: str = "",
) -> bool:
    """Проверяет капчу; если не решена — ставит флаг блокировки."""
    global _CAPTCHA_BLOCKED
    status = handle_captcha(driver, debug, context)
    if status == "unresolved":
        _CAPTCHA_BLOCKED = True
        return False
    return True