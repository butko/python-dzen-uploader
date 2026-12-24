#!/usr/bin/env python3
# Версия: v1.0
"""
Проверка окружения перед запуском dzen-uploader.py.

Проверяет:
  - доступность ffprobe;
  - наличие браузера;
  - доступность драйвера (в папке скрипта, по пути из конфига или через
    Selenium Manager);
  - наличие каталогов source_dir / archive_dir / failed_dir.

Запуск:
  python3 check_env.py [--config PATH]
"""

import argparse
import configparser
import os
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DRIVER_NAMES = ("chromedriver", "yandexdriver")
DEFAULT_BROWSER_BINARY = "/usr/bin/chromium"


def resolve_path(raw: str) -> Path:
    """Приводит путь из конфига к абсолютному относительно папки скрипта."""
    p = Path(raw)
    if not p.is_absolute():
        p = SCRIPT_DIR / p
    return p


def check_ffprobe(ffprobe_path: str | None) -> bool:
    """Проверяет доступность ffprobe."""
    exe = ffprobe_path or "ffprobe"
    found = shutil.which(exe) if not os.path.isabs(exe) else (exe if os.path.isfile(exe) else None)
    if found:
        print(f"[OK] ffprobe: {found}")
        return True
    print("[FAIL] ffprobe не найден. Установите ffmpeg или задайте ffprobe_path.")
    return False


def check_browser(binary: str) -> bool:
    """Проверяет наличие исполняемого файла браузера."""
    if os.path.isfile(binary) and os.access(binary, os.X_OK):
        print(f"[OK] Браузер: {binary}")
        return True
    print(f"[FAIL] Браузер не найден или не исполняемый: {binary}")
    return False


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
    ok &= check_browser(config.get("browser", "browser_binary", fallback=DEFAULT_BROWSER_BINARY).strip())

    driver = resolve_driver(config)
    if driver:
        print(f"[OK] Драйвер: {driver}")
    else:
        print("[WARN] Драйвер не найден локально — будет использован Selenium Manager.")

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