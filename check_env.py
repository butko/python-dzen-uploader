#!/usr/bin/env python3
# Версия: v1.3
"""
Проверка окружения перед запуском dzen-uploader.py.
Исправлено разрешение скриптов-обёрток браузера.
"""

import argparse
import configparser
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DRIVER_NAMES = ("chromedriver", "yandexdriver")
DEFAULT_BROWSER_BINARY = "/usr/bin/chromium"
VER_RE = re.compile(r"\d+\.\d+\.\d+\.\d+")
PATH_RE = re.compile(r"(/[^\"'\s;]+)")


def resolve_path(raw: str) -> Path:
    """Приводит путь из конфига к абсолютному относительно папки скрипта."""
    p = Path(raw)
    if not p.is_absolute():
        p = SCRIPT_DIR / p
    return p


def get_cmd_version(cmd: list[str]) -> str:
    """Возвращает строку с версией из вывода команды."""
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
        res = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15)
        out = ((res.stdout or "") + (res.stderr or "")).lower()
        return "chromium" in out or "chrome" in out
    except Exception:
        return False


def resolve_browser_binary(browser_bin: str) -> str:
    """Если browser_bin — симлинк/скрипт-обёртка, находит реальный бинарник Chromium."""
    if not browser_bin or not os.path.exists(browser_bin):
        return browser_bin

    real = os.path.realpath(browser_bin)
    if real != browser_bin and _is_chrome_like(real):
        print(f"[INFO] {browser_bin} — симлинк; реальный бинарник: {real}")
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
        for m in re.finditer(r'(?:CHROME_WRAPPER|LIBDIR)\s*=\s*["\']?([^"\'\s]+)', content):
            candidates.append(m.group(1))
        for m in re.finditer(r'^\s*exec\s+(\S+)', content, flags=re.MULTILINE):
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
                print(f"[INFO] {browser_bin} — скрипт-обёртка; реальный бинарник: {cand}")
                return cand

        print(
            f"[WARN] {browser_bin} — скрипт-обёртка; не удалось найти реальный бинарник. "
            "Укажите реальный бинарник Chromium-Gost в config.ini (browser_binary)."
        )
    return browser_bin


def check_ffprobe(ffprobe_path: str | None) -> bool:
    """Проверяет доступность ffprobe."""
    exe = ffprobe_path or "ffprobe"
    found = shutil.which(exe) if not os.path.isabs(exe) else (exe if os.path.isfile(exe) else None)
    if found:
        print(f"[OK] ffprobe: {found}")
        return True
    print("[FAIL] ffprobe не найден. Установите ffmpeg или задайте ffprobe_path.")
    return False


def check_browser(binary: str) -> tuple[bool, str]:
    """Проверяет наличие исполняемого файла браузера и возвращает версию."""
    resolved = resolve_browser_binary(binary)
    if os.path.isfile(resolved) and os.access(resolved, os.X_OK):
        ver = get_cmd_version([resolved, "--version"])
        print(f"[OK] Браузер: {resolved} ({ver or 'версия не определена'})")
        return True, ver
    print(f"[FAIL] Браузер не найден или не исполняемый: {binary}")
    return False, ""


def resolve_driver(config: configparser.ConfigParser) -> str | None:
    """Ищет драйвер в папке скрипта, затем в конфиге, затем в PATH."""
    for name in DRIVER_NAMES:
        candidate = SCRIPT_DIR / name
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
    from_config = config.get("browser", "driver_path", fallback="").strip()
    if from_config and os.path.isfile(from_config):
        return from_config
    for name in DRIVER_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def check_driver(driver_path: str | None) -> tuple[bool, str]:
    """Проверяет драйвер и возвращает версию."""
    if not driver_path:
        print("[WARN] Драйвер не найден локально — будет использован Selenium Manager.")
        return False, ""
    ver = get_cmd_version([driver_path, "--version"])
    print(f"[OK] Драйвер: {driver_path} ({ver or 'версия не определена'})")
    return True, ver


def check_directories(source_dir: Path, archive_dir: Path, failed_dir: Path) -> bool:
    """Проверяет, что source_dir существует, а archive/failed можно создать."""
    ok = True
    if source_dir.is_dir():
        print(f"[OK] source_dir: {source_dir}")
    else:
        print(f"[FAIL] source_dir не найден: {source_dir}")
        ok = False
    for name, path in (("archive_dir", archive_dir), ("failed_dir", failed_dir)):
        try:
            path.mkdir(parents=True, exist_ok=True)
            print(f"[OK] {name}: {path}")
        except OSError as exc:
            print(f"[FAIL] {name} недоступен: {path} ({exc})")
            ok = False
    return ok


def main() -> int:
    """Точка входа."""
    parser = argparse.ArgumentParser(description="Проверка окружения dzen-uploader")
    parser.add_argument("--config", default="config.ini", help="Путь к config.ini")
    args = parser.parse_args()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = SCRIPT_DIR / config_path
    config = configparser.ConfigParser()
    if not config.read(str(config_path), encoding="utf-8"):
        print(f"[FAIL] Конфиг не найден: {config_path}")
        return 1
    print("=== Проверка окружения dzen-uploader ===\n")
    ok = True
    ok &= check_ffprobe(config.get("upload", "ffprobe_path", fallback="").strip() or None)
    browser_bin = config.get("browser", "browser_binary", fallback=DEFAULT_BROWSER_BINARY).strip()
    browser_ok, browser_ver = check_browser(browser_bin)
    ok &= browser_ok
    driver_path = resolve_driver(config)
    driver_ok, driver_ver = check_driver(driver_path)
    if browser_ver and driver_ver:
        bm = major_version(browser_ver)
        dm = major_version(driver_ver)
        if bm and dm:
            if bm == dm:
                print(f"[OK] Мажорные версии совпадают: браузер {bm}, драйвер {dm}")
            else:
                print(f"[FAIL] Мажорные версии НЕ совпадают: браузер {bm}, драйвер {dm}. "
                      "Нужен ChromeDriver той же мажорной версии.")
                ok = False
        else:
            print("[WARN] Не удалось определить мажорные версии — проверьте вручную.")
    else:
        print("[WARN] Версия браузера или драйвера не определена — проверьте вручную.")
    source_dir = resolve_path(config.get("upload", "source_dir", fallback="").strip() or ".")
    archive_dir = resolve_path(config.get("upload", "archive_dir", fallback="").strip() or ".")
    failed_dir = resolve_path(config.get("upload", "failed_dir", fallback="").strip() or ".")
    ok &= check_directories(source_dir, archive_dir, failed_dir)
    print()
    if ok:
        print("Окружение в порядке.")
        return 0
    print("Обнаружены проблемы — исправьте перед запуском.")
    return 1


if __name__ == "__main__":
    sys.exit(main())