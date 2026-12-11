import json
import csv
import configparser
import os
import ctypes
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from tkinter import font as tkfont
import zipfile
import winreg
import stat
import webbrowser
from collections import Counter
from urllib.parse import urlsplit
from urllib.error import URLError
from queue import Empty, Queue
from threading import Event, Thread
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4
from datetime import datetime
from hashlib import file_digest, sha256
from functools import lru_cache
from http.client import HTTPException
from ctypes import wintypes
from urllib.request import Request, urlopen
from PIL import ImageTk
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app_preferences import AppPreferences, valid_breed_priorities, valid_interval
from catalog_tab import CatalogTab, catalog_art
from christmas_theme import ChristmasTheme
from color_tab import DRAWING_TOOLS, ColorTab
from favorite_notifications import APP_ID, DEFAULT_NOTIFICATION_SETTINGS, flash_taskbar, notify_favorites
from game_update_check import GameUpdateCheck, check_game_assets, game_startup_message
from ocean_ui import OCEAN, PANEL, RARITIES, RARITY_COLORS, TEXT, WATER, ocean_style, rounded_image, game_notebook_frame
from season_tab import GameData, SeasonTab, load_automation_icons, load_grade_icon, load_install_fish, load_season_art


BRIDGE = Path(os.environ["LOCALAPPDATA"]) / "PCFishHelper" / "internal"
APP_NAME = "PCfishMate"
RELEASE_PAGE = "https://github.com/nyung0/PCfishMate/releases/latest"
RELEASE_API = "https://api.github.com/repos/nyung0/PCfishMate/releases/latest"
RELEASE_TAG_PATH = "/nyung0/PCfishMate/releases/tag/"
RELEASE_DOWNLOAD = "https://github.com/nyung0/PCfishMate/releases/download"
STEAM_TERMS = "https://store.steampowered.com/subscriber_agreement/#4"
INSTALL_NOTICE_VERSION = 1
DEFAULT_GAME = Path(r"C:\Program Files (x86)\Steam\steamapps\common\PC FISH")
ASSETS = Path(__file__).resolve().parent
LOADER_FILES = ("BepInEx", "dotnet", ".doorstop_version", "doorstop_config.ini", "winhttp.dll")


def release_version(tag):
    if not isinstance(tag, str) or not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
        raise ValueError("릴리스 버전 형식을 확인할 수 없습니다.")
    return tuple(map(int, tag.lstrip("v").split(".")))


def certificate_error(error):
    reason = error.reason if isinstance(error, URLError) else error
    return isinstance(reason, ssl.SSLCertVerificationError)


def windows_https(url, *, timeout, output=None, redirect_only=False):
    curl = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"
    command = [str(curl), "-q", "--fail", "--silent", "--show-error", "--location",
               "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "8",
               "--max-time", str(timeout), "--user-agent", APP_NAME]
    if redirect_only:
        command.extend(["--output", os.devnull, "--write-out", "%{url_effective}"])
    elif output is not None:
        command.extend(["--output", str(output)])
    else:
        command.extend(["--header", "Accept: application/vnd.github+json"])
    try:
        response = subprocess.run([*command, url], capture_output=True, check=True,
                                  timeout=timeout + 2, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.CalledProcessError as error:
        details = error.stderr.decode("utf-8", errors="replace").strip()
        raise OSError(f"Windows HTTPS 연결 실패 · {details or error.returncode}") from error
    except subprocess.TimeoutExpired as error:
        raise OSError("Windows HTTPS 연결 시간이 초과되었습니다.") from error
    return response.stdout


def latest_release():
    try:
        request = Request(RELEASE_API, headers={
            "Accept": "application/vnd.github+json", "User-Agent": APP_NAME,
        })
        try:
            with urlopen(request, timeout=10) as response:
                release = json.load(response)
        except OSError as error:
            if not certificate_error(error):
                raise
            release = json.loads(windows_https(RELEASE_API, timeout=10))
        tag = release["tag_name"]
        release_version(tag)
        asset = next((item for item in release["assets"] if item["name"] == "PCfishMate.exe"), None)
        return tag, asset
    except (OSError, ValueError, KeyError, TypeError, HTTPException) as api_error:
        try:
            try:
                with urlopen(RELEASE_PAGE, timeout=10) as response:
                    destination = urlsplit(response.geturl())
            except OSError as error:
                if not certificate_error(error):
                    raise
                destination = urlsplit(windows_https(RELEASE_PAGE, timeout=10, redirect_only=True).decode("ascii"))
            if destination.scheme != "https" or destination.netloc != "github.com" or not destination.path.startswith(RELEASE_TAG_PATH):
                raise ValueError("공식 최신 릴리스 주소를 확인할 수 없습니다.")
            tag = destination.path.removeprefix(RELEASE_TAG_PATH)
            release_version(tag)
            return tag, None
        except (OSError, ValueError, HTTPException) as page_error:
            raise ValueError(f"GitHub API: {api_error}\n최신 릴리스 페이지: {page_error}") from page_error


def verified_update_asset(tag, asset):
    expected = f"{RELEASE_DOWNLOAD}/{tag}/PCfishMate.exe"
    return (isinstance(asset, dict) and asset.get("browser_download_url") == expected
            and bool(re.fullmatch(r"sha256:[0-9a-f]{64}", str(asset.get("digest") or ""))))


def set_taskbar_icon(root, icon):
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.SendMessageW.restype = wintypes.LPARAM
    window = user32.GetAncestor(root.winfo_id(), 2)
    if not window:
        return
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    scale = ctypes.c_int()
    monitor = user32.MonitorFromWindow(window, 2)
    if ctypes.windll.shcore.GetScaleFactorForMonitor(ctypes.c_void_p(monitor), ctypes.byref(scale)) == 0:
        dpi = round(96 * scale.value / 100)
    else:
        dpi = user32.GetDpiForWindow(window) or 96
    for kind, width, height in ((0, 49, 50), (1, 11, 12)):
        handle = user32.LoadImageW(None, str(icon), 1,
                                   user32.GetSystemMetricsForDpi(width, dpi),
                                   user32.GetSystemMetricsForDpi(height, dpi), 0x0010)
        if handle:
            user32.SendMessageW(window, 0x0080, kind, handle)


def find_game():
    roots = [DEFAULT_GAME.parents[2]]
    for hive, key, value in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                roots.append(Path(winreg.QueryValueEx(handle, value)[0]))
        except OSError:
            continue
    libraries = list(roots)
    for root in roots:
        try:
            vdf = (root / "steamapps" / "libraryfolders.vdf").read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        libraries.extend(Path(path.replace("\\\\", "\\")) for path in re.findall(r'"path"\s+"([^"]+)"', vdf))
    for library in dict.fromkeys(libraries):
        steamapps = library / "steamapps"
        names = ["PC FISH"]
        try:
            manifest = (steamapps / "appmanifest_4842670.acf").read_text(encoding="utf-8-sig")
            match = re.search(r'"installdir"\s+"([^"]+)"', manifest)
            if match:
                names.insert(0, match[1])
        except (OSError, UnicodeError):
            pass
        for name in names:
            game = steamapps / "common" / name
            if (game / "PCFish.exe").is_file() and (game / "GameAssembly.dll").is_file():
                return game
    return DEFAULT_GAME


UNITY_LIBRARIES = "https://unity.bepinex.dev/libraries/"
DOORSTOP_CONFIG = "doorstop_config.ini"
MODULE_PATH = Path("BepInEx/plugins/PCFishInternal.dll")
GAME_ASSEMBLY = Path("GameAssembly.dll")
GAME_METADATA = Path("PCFish_Data/il2cpp_data/Metadata/global-metadata.dat")


def is_reparse_point(path):
    return bool(path.exists() and path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def unity_version(game):
    version = ctypes.windll.version
    dll = str(game / "UnityPlayer.dll")
    size = version.GetFileVersionInfoSizeW(dll, None)
    info = ctypes.create_string_buffer(size)
    data, length = ctypes.c_void_p(), wintypes.UINT()
    if not size or not version.GetFileVersionInfoW(dll, 0, size, info) or not version.VerQueryValueW(
            info, "\\", ctypes.byref(data), ctypes.byref(length)) or length.value < 16:
        raise ValueError("Unity 버전을 확인할 수 없습니다.")
    _, _, high, low = (wintypes.DWORD * 4).from_address(data.value)
    return f"{high >> 16}.{high & 0xffff}.{low >> 16}"


def uses_default_interop(game):
    bepinex = game / "BepInEx"
    config = bepinex / "config" / "BepInEx.cfg"
    if any(is_reparse_point(path) for path in (bepinex, config.parent, config)):
        return False
    settings = configparser.ConfigParser(interpolation=None, strict=False)
    if config.is_file():
        with config.open(encoding="utf-8-sig") as stream:
            settings.read_file(stream)
    defaults = {
        "UnityBaseLibrariesSource": UNITY_LIBRARIES + "{VERSION}.zip",
        "IL2CPPInteropAssembliesPath": "{BepInEx}",
        "GlobalMetadataPath": "{GameDataPath}/il2cpp_data/Metadata/global-metadata.dat",
    }
    return all(settings.get("IL2CPP", key, fallback=value) == value for key, value in defaults.items())


def unity_cache_archive(game):
    directory = game / "BepInEx/unity-libs"
    if not uses_default_interop(game) or is_reparse_point(directory):
        return None
    archive = directory / f"{unity_version(game)}.zip"
    return None if is_reparse_point(archive) else archive


def valid_unity_archive(path):
    try:
        with zipfile.ZipFile(path) as archive:
            return ("UnityEngine.CoreModule.dll" in archive.namelist() and archive.testzip() is None)
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        return False


def repair_unity_cache(game):
    archive = unity_cache_archive(game)
    if archive is not None:
        ensure_unity_archive(archive)


def ensure_unity_archive(archive, source=None):
    if valid_unity_archive(archive):
        return
    archive.parent.mkdir(parents=True, exist_ok=True)
    staged = archive.with_name(f"{archive.name}.{uuid4().hex}.tmp")
    bundled = source if source is not None and valid_unity_archive(source) else installer_asset(archive.name)
    try:
        if bundled.is_file():
            shutil.copyfile(bundled, staged)
        else:
            url = UNITY_LIBRARIES + archive.name
            request = Request(url, headers={"User-Agent": APP_NAME})
            try:
                try:
                    with urlopen(request, timeout=20) as response, staged.open("xb") as output:
                        shutil.copyfileobj(response, output)
                except OSError as error:
                    if not certificate_error(error):
                        raise
                    windows_https(url, timeout=20, output=staged)
            except PermissionError:
                raise
            except OSError as error:
                raise OSError(f"Unity {archive.stem} 라이브러리를 받지 못했어요 · {error}") from error
        if not valid_unity_archive(staged):
            raise ValueError("Unity 라이브러리 ZIP 검증에 실패했습니다. 잠시 후 다시 설치하세요.")
        if archive.exists():
            shutil.copy2(archive, archive.with_name(f"{archive.name}.{uuid4().hex}.bak"))
        staged.replace(archive)
    finally:
        staged.unlink(missing_ok=True)


def installer_asset(name):
    if not getattr(sys, "frozen", False):
        build = ASSETS.parent / "build"
        local = build / "plugin" / name if name == "PCFishInternal.dll" else build / name
        if local.is_file():
            return local
    return ASSETS / name


@lru_cache(maxsize=1)
def bundled_doorstop_digest():
    with zipfile.ZipFile(installer_asset("loader.zip")) as archive:
        return sha256(archive.read("winhttp.dll")).hexdigest()


def owned_doorstop_config(game):
    path = game / DOORSTOP_CONFIG
    proxy = game / "winhttp.dll"
    if not (game / MODULE_PATH).is_file() or not proxy.is_file() or not path.is_file():
        return None
    if any(is_reparse_point(item) for item in (game, path, proxy, game / "BepInEx",
                                               (game / MODULE_PATH).parent, game / MODULE_PATH)):
        return None
    if module_digest(proxy) != bundled_doorstop_digest():
        return None
    for folder in (game / "BepInEx/plugins", game / "BepInEx/patchers"):
        if is_reparse_point(folder) or any(dll != game / MODULE_PATH for dll in folder.rglob("*.dll")):
            return None
    return read_doorstop_config(path)


def read_doorstop_config(path):
    original = path.read_bytes()
    general = re.search(rb"(?im)^\[General\][ \t]*\r?$\n([^\[]*)", original)
    if general is None or not re.search(
            rb"(?im)^[ \t]*target_assembly[ \t]*=[ \t]*BepInEx[\\/]core[\\/]BepInEx\.Unity\.IL2CPP\.dll[ \t]*\r?$",
            general[1]):
        return None
    enabled = re.search(rb"(?im)^[ \t]*enabled[ \t]*=[ \t]*(true|false)[ \t]*\r?$", general[1])
    if enabled is None:
        return None
    return original, enabled[1].lower() == b"true", general.start(1) + enabled.start(1), general.start(1) + enabled.end(1)


def disable_doorstop_by_default(path, config):
    original, enabled, start, end = config
    if enabled:
        temporary = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(original[:start] + b"false" + original[end:])
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def steam_launch_state(game):
    steamapps = game.parent.parent
    manifest = steamapps / "appmanifest_4842670.acf"
    if not manifest.is_file():
        if steamapps.name.casefold() == "steamapps" and game.parent.name.casefold() == "common":
            raise ValueError("Steam에서 PC FISH 설치가 끝난 뒤 다시 실행해 주세요.")
        return {}
    keys = ("installdir", "StateFlags", "buildid", "TargetBuildID", "LauncherPath")
    values = dict(re.findall(r'"(' + "|".join(keys) + r')"\s+"([^"]*)"', manifest.read_text(encoding="utf-8-sig")))
    if values.get("installdir", "").casefold() != game.name.casefold():
        raise ValueError("Steam에서 현재 설치된 PC FISH 폴더를 선택해 주세요.")
    if (values.get("StateFlags") != "4" or not values.get("buildid", "").isdigit()
            or values.get("TargetBuildID", "0") not in ("0", values["buildid"])):
        raise ValueError("Steam에서 PC FISH 업데이트를 완료한 뒤 다시 실행해 주세요.")
    return values


def steam_executable():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            candidate = Path(winreg.QueryValueEx(key, "SteamExe")[0])
            if candidate.name.casefold() == "steam.exe" and candidate.is_file():
                return candidate
    except OSError:
        pass
    candidate = DEFAULT_GAME.parents[2] / "steam.exe"
    if candidate.is_file():
        return candidate
    raise ValueError("Steam 실행 파일을 찾을 수 없습니다. Steam을 먼저 실행해 주세요.")


def prepare_build_cache(game, state):
    version = unity_version(game)
    inputs = [str(game.resolve()).casefold(), state.get("buildid", ""), version,
              *(module_digest(game / name) for name in (GAME_ASSEMBLY, GAME_METADATA,
                                                        "BepInEx/core/BepInEx.Unity.IL2CPP.dll"))]
    key = sha256("\n".join(inputs).encode()).hexdigest()[:24]
    cache = BRIDGE / "game-interop" / key
    ensure_unity_archive(cache / "unity-libs" / f"{version}.zip", source=unity_cache_archive(game))
    return cache


def launch_game_with_module(game, cancelled):
    if game_is_running():
        raise ValueError("PC FISH를 종료한 뒤 PCfishMate에서 다시 실행해 주세요.")
    state = steam_launch_state(game)
    config = owned_doorstop_config(game)
    if config is None:
        if not cancelled.is_set():
            os.startfile("steam://rungameid/4842670")
        return
    if config[1]:
        raise ValueError("PCfishMate를 다시 열어 게임 모듈 설정을 갱신해 주세요.")
    arguments = ["-applaunch", "4842670", "--doorstop-enabled", "true"]
    if uses_default_interop(game):
        arguments.extend(("--unhollowed-path", str(prepare_build_cache(game, state))))
    if steam_launch_state(game) != state:
        raise ValueError("PC FISH 업데이트가 끝난 뒤 다시 실행해 주세요.")
    if cancelled.is_set():
        return
    if game_is_running():
        raise ValueError("PC FISH를 종료한 뒤 PCfishMate에서 다시 실행해 주세요.")
    os.startfile(str(steam_executable()), arguments=subprocess.list2cmdline(arguments))


def game_is_running():
    return bool(game_process_ids())


def game_process_ids():
    tasklist = Path(os.environ["SystemRoot"]) / "System32" / "tasklist.exe"
    output = subprocess.check_output(
        [str(tasklist), "/FI", "IMAGENAME eq PCFish.exe", "/FO", "CSV", "/NH"],
        timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
    ).decode(errors="replace")
    return {int(row[1]) for row in csv.reader(output.splitlines())
            if len(row) > 1 and row[0].lower() == "pcfish.exe" and row[1].isdigit()}


def game_windows():
    pids = game_process_ids()
    if not pids:
        return []
    windows = []
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)

    @callback_type
    def collect_window(window, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value in pids and user.IsWindowVisible(window):
            windows.append(window)
        return True

    if not user.EnumWindows(collect_window, 0):
        raise ctypes.WinError()
    return windows


def request_game_close():
    post = ctypes.windll.user32.PostMessageW
    post.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    for window in game_windows():
        post(window, 0x0010, 0, 0)  # WM_CLOSE


def focus_game_window():
    windows = game_windows()
    if not windows:
        return False
    window = windows[0]
    user = ctypes.windll.user32
    user.IsIconic.argtypes = user.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user.ShowWindowAsync.argtypes = user.FlashWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    if user.IsIconic(window):
        user.ShowWindowAsync(window, 9)  # SW_RESTORE
    if not user.SetForegroundWindow(window):
        user.FlashWindow(window, True)
    return True


def install_module(game, report=lambda step: None):
    if not (game / "PCFish.exe").is_file() or not (game / "GameAssembly.dll").is_file():
        raise ValueError("PCFish.exe가 있는 게임 폴더를 선택하세요.")
    steam_launch_state(game)
    if game_is_running():
        if ready_game(game, allow_legacy_doorstop=True):
            # Doorstop reads this setting at startup. The loaded module and its caches can stay in use.
            config = owned_doorstop_config(game)
            if config is not None:
                disable_doorstop_by_default(game / DOORSTOP_CONFIG, config)
            report(90)
            return
        raise ValueError("게임을 종료한 뒤 모듈을 설치하세요.")
    present = [name for name in LOADER_FILES if (game / name).exists()]
    if present and len(present) != len(LOADER_FILES):
        raise ValueError("기존 로더 파일 일부가 남아 있어 설치를 중지했습니다.")
    report(20)
    if not present:
        with tempfile.TemporaryDirectory() as folder:
            with zipfile.ZipFile(installer_asset("loader.zip")) as archive:
                archive.extractall(folder)
            doorstop = Path(folder) / DOORSTOP_CONFIG
            config = read_doorstop_config(doorstop)
            if config is None:
                raise ValueError("설치 파일의 게임 로더 설정을 확인할 수 없습니다.")
            disable_doorstop_by_default(doorstop, config)
            for name in LOADER_FILES:
                source = Path(folder) / name
                destination = game / name
                if source.is_dir():
                    shutil.copytree(source, destination)
                else:
                    shutil.copy2(source, destination)
    config = owned_doorstop_config(game)
    if config is not None:
        disable_doorstop_by_default(game / DOORSTOP_CONFIG, config)
    report(50)
    repair_unity_cache(game)
    report(70)
    if present and ready_game(game):
        return
    plugins = game / "BepInEx" / "plugins"
    plugins.mkdir(exist_ok=True)
    target = game / MODULE_PATH
    staged = plugins / f"PCFishInternal-{uuid4().hex}.tmp"
    try:
        shutil.copy2(installer_asset(target.name), staged)
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)
    config = owned_doorstop_config(game)
    if config is not None:
        disable_doorstop_by_default(game / DOORSTOP_CONFIG, config)
    report(90)
    config = game / "BepInEx" / "config" / "BepInEx.cfg"
    config.parent.mkdir(exist_ok=True)
    if config.exists():
        current = config.read_text(encoding="utf-8-sig")
        updated, count = re.subn(r"(?m)(^\[Logging\.Console\][^\[]*?^Enabled[ \t]*=[ \t]*)(true|false)",
                                 r"\g<1>false", current, count=1)
        if not count:
            updated = current.rstrip() + "\n\n[Logging.Console]\nEnabled = false\n"
        config.write_text(updated, encoding="utf-8")
    else:
        config.write_text("[Logging.Console]\nEnabled = false\n\n[Logging.Disk]\nEnabled = true\n",
                          encoding="utf-8")


def module_digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def ready_game(game, expected_module=None, *, allow_legacy_doorstop=False):
    try:
        if not all((game / name).exists() for name in (*LOADER_FILES, "PCFish.exe", "GameAssembly.dll")):
            return False
        if expected_module is None:
            expected_module = module_digest(installer_asset("PCFishInternal.dll"))
        if module_digest(game / MODULE_PATH) != expected_module:
            return False
        config = owned_doorstop_config(game)
        if config is not None and config[1] and not allow_legacy_doorstop:
            return False
        archive = unity_cache_archive(game)
        return archive is None or valid_unity_archive(archive)
    except (OSError, ValueError, configparser.Error, zipfile.BadZipFile):
        return False


def update_module_digest(executable):
    try:
        with tempfile.TemporaryDirectory(prefix="PCfishMate-module-") as directory:
            report = Path(directory) / "module.sha256"
            env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
            subprocess.run([str(executable), "--check-update-module", str(report)],
                           env=env, timeout=30, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            digest = report.read_text(encoding="ascii").strip()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def season_merge_exclusions(game):
    rows = GameData(install=game).recipe_rows
    if not rows:
        raise ValueError("게임에서 시즌 합성 재료 목록을 확인할 수 없습니다.")
    materials = {}
    for season, _, _, material, grade, _ in rows:
        materials.setdefault(season, set()).add(f"{material}:{grade}")
    return sorted({target for _, target, _, _, _, _ in rows}), {
        season: sorted(values) for season, values in materials.items()
    }


def active_merge_season(game):
    path = BRIDGE / "status.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - path.stat().st_mtime >= 5 or Path(state["GameRoot"]).resolve() != game.resolve():
            return None
        season = state["Season"]
        if (not isinstance(season, dict) or any(type(season.get(key)) is not int
                for key in ("Id", "Start", "Finish"))):
            return None
        return season["Id"] if season["Start"] <= time.time() < season["Finish"] else 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None


class ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("mask", wintypes.ULONG), ("window", wintypes.HWND),
        ("verb", wintypes.LPCWSTR), ("file", wintypes.LPCWSTR),
        ("params", wintypes.LPCWSTR), ("directory", wintypes.LPCWSTR),
        ("show", ctypes.c_int), ("instance", wintypes.HINSTANCE), ("id_list", ctypes.c_void_p),
        ("class_name", wintypes.LPCWSTR), ("class_key", wintypes.HKEY),
        ("hotkey", wintypes.DWORD), ("icon", wintypes.HANDLE), ("process", wintypes.HANDLE),
    ]


def elevated_install(game, progress_address=None):
    args = ["--install-module", str(game)]
    if progress_address is not None:
        args.extend((str(progress_address[0]), progress_address[1]))
    if not getattr(sys, "frozen", False):
        args.insert(0, str(Path(__file__).resolve()))
    info = ShellExecuteInfo(size=ctypes.sizeof(ShellExecuteInfo), mask=0x40,
                            verb="runas", file=sys.executable,
                            params=subprocess.list2cmdline(args), show=1)
    launch = ctypes.windll.shell32.ShellExecuteExW
    launch.argtypes = (ctypes.POINTER(ShellExecuteInfo),)
    launch.restype = wintypes.BOOL
    reset = os.environ.get("PYINSTALLER_RESET_ENVIRONMENT")
    if getattr(sys, "frozen", False):
        os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        launched = launch(ctypes.byref(info))
    finally:
        if reset is None:
            os.environ.pop("PYINSTALLER_RESET_ENVIRONMENT", None)
        else:
            os.environ["PYINSTALLER_RESET_ENVIRONMENT"] = reset
    if not launched or not info.process:
        raise OSError("관리자 권한 설치가 시작되지 않았습니다.")
    return info.process


def update_installed_module(root, game):
    window = tk.Toplevel(root)
    window.title(f"{APP_NAME} 업데이트")
    window.resizable(False, False)
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    panel = ttk.Frame(window, padding=24)
    panel.pack()
    label = tk.StringVar(value="게임 모듈을 업데이트하는 중…")
    ttk.Label(panel, textvariable=label, width=48).pack(anchor="w")
    progress = ttk.Progressbar(panel, mode="determinate", maximum=100, length=360)
    progress.pack(pady=(12, 0))
    progress_steps = Queue()
    results = Queue()
    finished = tk.BooleanVar(master=root, value=False)
    succeeded = False

    def install():
        try:
            try:
                install_module(game, progress_steps.put)
            except PermissionError:
                handle = elevated_install(game)
                kernel = ctypes.windll.kernel32
                kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
                kernel.WaitForSingleObject.restype = wintypes.DWORD
                kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
                try:
                    if kernel.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
                        raise OSError("모듈 업데이트 프로세스를 확인할 수 없습니다.")
                finally:
                    kernel.CloseHandle(handle)
            if not ready_game(game):
                raise OSError("모듈 업데이트를 완료하지 못했습니다. 다시 실행해 주세요.")
            results.put(None)
        except Exception as error:
            results.put(str(error))

    def poll():
        nonlocal succeeded
        while not progress_steps.empty():
            progress.configure(value=progress_steps.get_nowait())
        try:
            error = results.get_nowait()
        except Empty:
            window.after(200, poll)
            return
        if error:
            messagebox.showerror("모듈 업데이트 실패", error, parent=window)
        else:
            succeeded = True
            progress.configure(value=100)
        window.destroy()
        finished.set(True)

    def start():
        try:
            running = game_is_running()
        except (OSError, subprocess.SubprocessError):
            label.set("게임 실행 상태를 확인하는 중…")
            window.after(1000, start)
            return
        if running and not ready_game(game, allow_legacy_doorstop=True):
            label.set("게임 모듈을 갱신하려면 PC FISH를 종료해 주세요.")
            window.after(1000, start)
            return
        label.set("게임 모듈을 업데이트하는 중…")
        Thread(target=install, daemon=True).start()
        window.after(200, poll)

    window.after(100, start)
    root.wait_variable(finished)
    return succeeded


def setup_game(root):
    settings = BRIDGE / "setup.json"
    accepted = False
    try:
        saved = json.loads(settings.read_text(encoding="utf-8"))
        previous = Path(saved["Game"])
        accepted = saved.get("InstallNoticeVersion") == INSTALL_NOTICE_VERSION
    except (OSError, ValueError, KeyError, TypeError):
        previous = None
    if accepted and previous is not None:
        if ready_game(previous):
            return previous
        if (previous / "PCFish.exe").is_file() and (previous / "GameAssembly.dll").is_file():
            return previous if update_installed_module(root, previous) else None

    wizard = tk.Toplevel(root)
    wizard.title(f"{APP_NAME} 설치 마법사")
    wizard.resizable(False, False)
    if (ASSETS / "pcfish.ico").is_file():
        wizard.iconbitmap(str(ASSETS / "pcfish.ico"))
    header = ttk.Frame(wizard, padding=(24, 18, 24, 14))
    header.pack(fill="x")
    heading = tk.StringVar()
    subtitle = tk.StringVar()
    ttk.Label(header, textvariable=heading, font=("Malgun Gothic", 16, "bold")).pack(anchor="w")
    ttk.Label(header, textvariable=subtitle).pack(anchor="w", pady=(4, 0))
    ttk.Separator(wizard).pack(fill="x")
    content = ttk.Frame(wizard, padding=(24, 16))
    content.pack(fill="both", expand=True)
    terms = ttk.Frame(content)
    panel = ttk.Frame(content)
    terms.grid(row=0, column=0, sticky="nsew")
    panel.grid(row=0, column=0, sticky="nsew")
    content.columnconfigure(0, weight=1, minsize=510)
    content.rowconfigure(0, weight=1)
    ttk.Label(panel, text="PC FISH 설치 폴더", font=("Malgun Gothic", 10, "bold")).pack(anchor="w")
    path = tk.StringVar(value=str(previous or find_game()))
    row = ttk.Frame(panel)
    row.pack(fill="x", pady=10)
    path_entry = ttk.Entry(row, width=53, textvariable=path)
    path_entry.pack(side="left", fill="x", expand=True)

    def pick():
        chosen = filedialog.askdirectory(parent=wizard, initialdir=path.get())
        if chosen:
            path.set(chosen)

    browse = ttk.Button(row, text="찾아보기…", command=pick)
    browse.pack(side="left", padx=(8, 0))
    ttk.Label(panel, text="PC FISH를 종료한 뒤 설치를 진행하세요. Windows에서 관리자 권한을 요청할 수 있어요.",
              wraplength=510, justify="left").pack(anchor="w", pady=(2, 10))
    notices = (
        ("Steam 이용 약관", "PCfishMate는 비공식 도구입니다. Steam 약관 제4조는 진행이나 보상을 얻는 자동화를 금지하며, 위반 시 계정이나 구독이 제한될 수 있습니다. 설치 동의는 게임 폴더 변경에 적용됩니다."),
        ("게임 폴더 변경", "선택한 게임 폴더에 BepInEx와 모듈을 설치하거나 갱신합니다. 필요한 경우 로더 설정과 Unity 캐시를 변경하고 라이브러리를 다운로드합니다."),
        ("자동화와 데이터", "교배·수조 레벨업·합성을 자동으로 실행할 수 있고, 합성은 재료 물고기를 소비합니다. 도감은 게임 파일과 저장 데이터를 읽으며, 즐겨찾기·설정·기록은 이 PC에 보관합니다."),
        ("알림과 업데이트", "Windows 알림을 켜면 시작 메뉴 바로가기와 알림 발신자가 등록될 수 있습니다. 앱은 GitHub에서 업데이트를 확인합니다. 새 버전은 버전 옆의 업데이트 버튼으로 설치합니다. 게임 모듈 갱신이 필요하면 게임을 종료해야 합니다."),
    )
    ttk.Label(terms, wraplength=510, justify="left",
              text="선택한 PC FISH 폴더에 게임 모듈을 설치하거나 갱신해요. "
                   "자동화 사용 시 Steam 계정이나 구독이 제한될 수 있어요.").pack(anchor="w", pady=(0, 10))
    details = ttk.Frame(terms)
    for title, notice in notices:
        ttk.Label(details, text=title, font=("Malgun Gothic", 10, "bold")).pack(anchor="w")
        ttk.Label(details, text=notice, wraplength=510, justify="left").pack(anchor="w", pady=(2, 8))
    ttk.Button(details, text="Steam 이용 약관 제4조 보기",
               command=lambda: webbrowser.open(STEAM_TERMS)).pack(anchor="w", pady=(0, 8))

    def toggle_details():
        if details.winfo_manager():
            details.pack_forget()
            details_button.configure(text="설치 안내 및 약관 펼쳐보기 ▸")
        else:
            details.pack(before=consent_check, fill="x", pady=(0, 8))
            details_button.configure(text="설치 안내 및 약관 접기 ▾")

    details_button = ttk.Button(terms, text="설치 안내 및 약관 펼쳐보기 ▸", command=toggle_details)
    details_button.pack(anchor="w", pady=(0, 10))
    consent = tk.BooleanVar()
    consent_check = ttk.Checkbutton(terms, text="안내를 확인했고 모듈 설치·갱신에 동의합니다.",
                                    variable=consent)
    consent_check.pack(anchor="w")
    status = tk.StringVar()
    ttk.Label(panel, textvariable=status, wraplength=475).pack(anchor="w", pady=8)
    progress = tk.Canvas(panel, height=30, highlightthickness=0, bg=panel.winfo_toplevel().cget("bg"))
    progress_value = 0
    progress_fish = None
    progress_socket = None
    progress_token = ""
    stages = {
        0: "게임 폴더 확인 중…",
        20: "BepInEx 로더 준비 중…",
        50: "Unity 라이브러리 확인 중…",
        70: "게임 모듈 적용 중…",
        90: "설치 설정 마무리 중…",
        100: "설치 완료",
    }

    def draw_progress(_event=None):
        progress.delete("all")
        width = max(progress.winfo_width(), 40)
        x = 17 + (width - 34) * progress_value / 100
        progress.create_rectangle(2, 6, width - 2, 24, fill="#CDE7F2", outline="#96B8CC")
        progress.create_rectangle(3, 7, x, 23, fill="#2786AE", width=0)
        progress.create_line(3, 9, x, 9, fill="#64C3E0", width=2)
        if progress_fish is not None:
            progress.create_image(x, 15, image=progress_fish)

    def set_progress(value):
        nonlocal progress_value
        progress_value = max(progress_value, value)
        status.set(f"{stages[progress_value]}  {progress_value}%")
        draw_progress()

    progress.bind("<Configure>", draw_progress)
    ttk.Separator(wizard).pack(fill="x")
    footer = ttk.Frame(wizard, padding=(24, 10))
    footer.pack(fill="x")
    step = tk.StringVar()
    ttk.Label(footer, textvariable=step).pack(side="left")
    buttons = ttk.Frame(footer)
    buttons.pack(side="right")
    result = None
    handle = None

    def cancel():
        if handle is None:
            wizard.destroy()

    def finish(game):
        nonlocal result
        try:
            settings.parent.mkdir(parents=True, exist_ok=True)
            temporary = settings.with_name(f"setup-{uuid4().hex}.tmp")
            temporary.write_text(json.dumps({
                "Game": str(game), "InstallNoticeVersion": INSTALL_NOTICE_VERSION,
            }), encoding="utf-8")
            temporary.replace(settings)
        except OSError as error:
            status.set(f"설치 설정 저장 실패 · {error}")
            return
        result = game
        wizard.destroy()

    def poll(game):
        nonlocal handle, progress_socket
        while True:
            try:
                packet = progress_socket.recv(128).decode("ascii", errors="replace")
            except BlockingIOError:
                break
            token, _, step = packet.partition(":")
            if token == progress_token and step in ("20", "50", "70", "90"):
                set_progress(int(step))
        kernel = ctypes.windll.kernel32
        wait = kernel.WaitForSingleObject
        wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait.restype = wintypes.DWORD
        code = wait(handle, 0)
        if code == 258:
            wizard.after(250, poll, game)
            return
        exit_code = wintypes.DWORD(1)
        get_exit = kernel.GetExitCodeProcess
        get_exit.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        success = code == 0 and get_exit(handle, ctypes.byref(exit_code)) and exit_code.value == 0
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle(handle)
        handle = None
        progress_socket.close()
        progress_socket = None
        if success and ready_game(game):
            set_progress(100)
            wizard.after(350, finish, game)
        else:
            progress.pack_forget()
            set_installing(False)
            status.set("설치를 완료하지 못했습니다. 게임을 종료하고 다시 시도하세요.")

    def set_installing(active):
        for control in (install, back, cancel_button, browse, path_entry):
            control.state(["disabled" if active else "!disabled"])
        heading.set("모듈 설치 중" if active else "설치 위치 선택")
        subtitle.set("설치가 완료되면 PCfishMate가 열려요." if active else "PC FISH가 설치된 Steam 폴더를 선택하세요.")

    def begin():
        nonlocal handle, progress_socket, progress_token, progress_value, progress_fish
        if not consent.get():
            status.set("설치 안내를 읽고 확인란에 체크해 주세요.")
            return
        game = Path(path.get().strip()).resolve()
        if not all((game / name).is_file() for name in ("PCFish.exe", "GameAssembly.dll")):
            status.set("PCFish.exe가 있는 Steam 게임 폴더를 선택하세요.")
            return
        if ready_game(game):
            finish(game)
            return
        progress_fish = None
        try:
            image = load_install_fish(game)
            if image is not None:
                progress_fish = ImageTk.PhotoImage(image, master=wizard)
        except Exception:
            pass  # Installation can still show progress when the game artwork is unavailable.
        try:
            progress_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            progress_socket.bind(("127.0.0.1", 0))
            progress_socket.setblocking(False)
            progress_token = uuid4().hex
            handle = elevated_install(game, (progress_socket.getsockname()[1], progress_token))
        except OSError as error:
            if progress_socket is not None:
                progress_socket.close()
                progress_socket = None
            status.set(str(error))
            return
        set_installing(True)
        progress_value = 0
        progress.pack(fill="x", pady=(0, 10))
        set_progress(0)
        wizard.after(250, poll, game)

    def show_terms():
        panel.grid_remove()
        terms.grid()
        heading.set("PCfishMate 설치 안내")
        subtitle.set("설치 전에 아래 내용을 확인해 주세요.")
        step.set("1 / 2")
        back.state(["disabled"])
        install.configure(text="다음 >", command=show_location)
        update_next()

    def show_location():
        if consent.get():
            terms.grid_remove()
            panel.grid()
            step.set("2 / 2")
            set_installing(False)
            install.configure(text="설치 및 실행", command=begin)
            status.set("")

    def update_next(*_):
        if step.get() == "1 / 2":
            install.state(["!disabled" if consent.get() else "disabled"])

    back = ttk.Button(buttons, text="< 이전", command=show_terms)
    back.pack(side="left", padx=(0, 6))
    install = ttk.Button(buttons, width=14)
    install.pack(side="left", padx=(0, 6))
    cancel_button = ttk.Button(buttons, text="취소", command=cancel)
    cancel_button.pack(side="left")
    consent.trace_add("write", update_next)
    show_terms()
    wizard.protocol("WM_DELETE_WINDOW", cancel)
    root.wait_window(wizard)
    return result


class Controller:
    def __init__(self, root, game):
        self.root = root
        self.update_result = Queue()
        self.download_result = Queue()
        self.pending_update = None
        self.pending_module_digest = None
        self.update_game_close_requested = False
        self.update_restart_game = False
        self.next_auto_check = time.monotonic() + 5
        self.auto_update_notice = ""
        self.available_update = None
        self.command = None
        self.connection_deadline = None
        self.launch_pending = False
        self.launch_notice = ""
        self.launch_cancelled = Event()
        self.launch_results = Queue()
        self.game_check = GameUpdateCheck(game, steam_launch_state)
        self.connected = False
        self.incompatible = False
        self.run_id = uuid4().hex
        self.preferences = preferences = AppPreferences(root, BRIDGE / "app-settings.json")
        self.notification_settings_path = BRIDGE / "notification-settings.json"
        self.notification_settings = DEFAULT_NOTIFICATION_SETTINGS.copy()
        try:
            saved = json.loads(self.notification_settings_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.notification_settings.update({
                    key: saved[key] for key in self.notification_settings if isinstance(saved.get(key), bool)
                })
        except (OSError, ValueError):
            pass
        self.settings_window = None
        root.title(APP_NAME)
        icon = ASSETS / "pcfish.ico"
        if icon.is_file():
            root.iconbitmap(default=str(icon))
            root.bind("<Map>", lambda event: root.after_idle(
                lambda: set_taskbar_icon(root, icon)) if event.widget is root else None, add="+")
        root.geometry("820x650")
        root.minsize(670, 410)
        root.protocol("WM_DELETE_WINDOW", self.close)
        ocean_style(root)
        title_bar = tk.Frame(root, bg=WATER)
        title_bar.pack(fill="x")
        badge = ASSETS / "pcfish-badge.png"
        if badge.is_file():
            self.header_icon = tk.PhotoImage(master=root, file=str(badge))
            tk.Label(title_bar, image=self.header_icon, bg=WATER, borderwidth=0).pack(
                side="left", padx=(14, 14), pady=12,
            )
        title_text = tk.Frame(title_bar, bg=WATER)
        title_text.pack(side="left", padx=(0 if badge.is_file() else 20, 0), pady=12)
        title_font = ("Malgun Gothic", 17, "bold")
        version_font = ("Malgun Gothic", 9)
        title_descent = tkfont.Font(root=root, font=title_font).metrics("descent")
        version_descent = tkfont.Font(root=root, font=version_font).metrics("descent")
        tk.Label(title_text, text=APP_NAME, bg=WATER, fg=TEXT, font=title_font,
                 borderwidth=0, padx=0, pady=0).grid(row=0, column=0, sticky="s")
        try:
            current_version = (ASSETS / "release-version.txt").read_text(encoding="ascii").strip()
            release_version(current_version)
        except (OSError, ValueError):
            current_version = None
        self.current_version = current_version
        self.game_button = ttk.Button(title_bar, text="게임 실행", width=12, command=self.open_game_window)
        self.game_button.pack(side="right", padx=16)
        style = ttk.Style(root)
        style.layout("Settings.TButton", [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]}),
        ])
        style.configure("Settings.TButton", font=("Segoe UI Symbol", 18), padding=(8, 8), background=WATER)
        style.map("Settings.TButton", background=[("active", WATER), ("pressed", WATER)])
        self.settings_button = ttk.Button(title_bar, text="⚙", style="Settings.TButton",
                                          cursor="hand2", command=self.open_settings)
        self.settings_button.pack(side="right", padx=(0, 8))
        self.update_button = None
        self.update_busy = False
        self.update_action = self.check_update
        self.update_caption = "업데이트"
        self.update_status = tk.StringVar(value="설정을 열면 업데이트를 확인합니다.")
        self.game_path = tk.StringVar(value=str(game))
        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=12, pady=12)
        panel = ttk.Frame(tabs, padding=16)
        tabs.add(panel, text="자동화")
        self.catalog_tab = catalog = CatalogTab(tabs, self.game_path, BRIDGE / "favorites.json", preferences)
        season = SeasonTab(
            tabs, self.game_path, catalog, preferences, ready_enabled=self.notification_settings["season_ready"],
            save_ready=self.save_season_notification, notify_ready=self.send_season_notifications,
        )
        tabs.add(season, text="시즌합성")
        tabs.add(catalog, text="도감")
        self.color_tab = colors = ColorTab(tabs, game, BRIDGE)
        tabs.add(colors, text="색상")
        if colors.settings.is_file():
            colors.after_idle(colors.refresh)

        def refresh_tab(_event):
            active = tabs.select()
            root.minsize(670, colors.MIN_WINDOW_HEIGHT if active == str(colors) else 410)
            for tab in (season, catalog, colors):
                if active == str(tab):
                    tab.after_idle(tab.refresh)

        tabs.bind("<<NotebookTabChanged>>", refresh_tab, add="+")
        self.status = tk.StringVar(value="게임 플러그인 연결 대기 중")
        status_panel = tk.Frame(panel, bg=PANEL)
        status_panel.pack(fill="x", pady=(0, 10))
        for column in range(2):
            status_panel.columnconfigure(column, weight=1, uniform="status")
        status_panel.rowconfigure(0, weight=1)
        status_label = tk.Label(status_panel, textvariable=self.status, bg=PANEL, fg=TEXT,
                                anchor="w", justify="left", font=("Malgun Gothic", 10, "bold"),
                                padx=10, pady=8)
        status_label.grid(row=0, column=0, sticky="nsew")
        status_panel.bind("<Configure>", lambda event: status_label.configure(
            wraplength=max(1, event.width // 2 - 20),
        ))
        self.heart_row = tk.Frame(status_panel, bg=PANEL)
        self.heart_icons = tk.Frame(self.heart_row, bg=PANEL)
        self.heart_icons.pack(side="left", padx=(0, 6))
        self.heart_text = tk.StringVar()
        tk.Label(self.heart_row, textvariable=self.heart_text, bg=PANEL, fg=TEXT,
                 font=("Malgun Gothic", 9), padx=0).pack(side="left")
        self.game_check_text = tk.StringVar(value="게임 빌드 확인 중…")
        self.automation_images = {}
        self.heart_display = None
        try:
            self.automation_images = {name: tk.PhotoImage(master=root, data=png)
                                      for name, png in load_automation_icons(game).items()}
        except Exception:
            pass  # Use text when the installed game does not expose these sprites.
        if frame := self.automation_images.get("Frame_AquaWindow"):
            game_notebook_frame(root, frame, tabs)
        if settings_icon := self.automation_images.get("Icon_Config"):
            self.settings_button.configure(image=settings_icon, text="")
        self.christmas_theme = ChristmasTheme(tabs, title_bar, game)
        self.heart_images = {
            filled: self.automation_images.get(name)
            for filled, name in ((True, "Icon_BreedCountOn"), (False, "Icon_BreedCountOff"))
        }
        modes = ttk.Frame(panel)
        modes.pack(anchor="w", pady=(0, 6))

        def divider(major=False, parent=panel):
            line = tk.Frame(parent, bg=WATER if major else PANEL,
                            height=2 if major else 1, width=1 if major else 265)
            line.pack(anchor="w", fill="x" if major else "none", pady=(2, 4))
        self.breed_enabled = preferences.checkbox("breed.enabled", True)
        self.upgrade_enabled = preferences.checkbox("tank.enabled", True)
        self.merge_enabled = preferences.checkbox("merge.enabled", False)
        self.same_breed = preferences.checkbox("breed.same_rarity", False)
        self.same_breed_stars = preferences.checkbox("breed.same_stars", False)
        self.breed_star_flags = [preferences.checkbox(f"breed.stars.{grade}", True) for grade in range(6)]
        self.same_merge = preferences.checkbox("merge.same_rarity", True)
        self.same_merge_stars = preferences.checkbox("merge.same_stars", True)
        self.merge_filters = [preferences.checkbox(f"merge.{option}", True) for option in (
            "zero_breeds_only", "exclude_placed", "exclude_season", "exclude_season_materials",
        )]
        self.merge_rarities = [preferences.checkbox(f"merge.rarity.{rarity}", True) for rarity in range(1, 6)]
        self.merge_star_flags = [preferences.checkbox(f"merge.stars.{grade}", True) for grade in range(1, 6)]
        self.merge_exclusions = None
        self.merge_exclusions_key = None
        for label, flag, sprite in (("교배 자동화", self.breed_enabled, "Icon_BreedHeart"),
                                    ("수조 레벨업 자동화", self.upgrade_enabled, "Icon_LvUp"),
                                    ("합성 자동화", self.merge_enabled, "Icon_Merge")):
            ttk.Checkbutton(modes, text=label, variable=flag,
                            image=self.automation_images.get(sprite) or "", compound="left",
                            style="Ocean.TCheckbutton", command=self.update_modes).pack(side="left", padx=(0, 14))
        divider(major=True)
        options_row = ttk.Frame(panel)
        options_row.pack(fill="x")
        for column in range(2):
            options_row.columnconfigure(column, weight=1, uniform="options")

        breed_options = ttk.Frame(options_row)
        merge_options = ttk.Frame(options_row)
        sections = (("교배 옵션", breed_options), ("합성 옵션", merge_options))
        option_buttons = []

        def show_options(selected):
            opened = selected is not None and not selected.winfo_manager()
            for (title, body), button in zip(sections, option_buttons):
                active = opened and body is selected
                if active:
                    body.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
                else:
                    body.grid_remove()
                button.configure(
                    text=f"{title}  {'▾' if active else '▸'}",
                    style="Primary.TButton" if active else "TButton",
                )

        for column, (title, body) in enumerate(sections):
            button = ttk.Button(options_row, text=title, command=lambda section=body: show_options(section))
            button.grid(row=0, column=column, sticky="ew", padx=(0, 6) if column == 0 else (6, 0))
            option_buttons.append(button)
        show_options(breed_options)
        self.flags = [preferences.checkbox(f"breed.rarity.{rarity}", True) for rarity in range(len(RARITIES))]
        self.build_rarity_checks(
            self.option_section(breed_options, "교배 허용 희귀도 · 두 부모 모두 적용"), self.flags,
        )
        stars = self.option_section(breed_options, "교배 허용 별 등급 · 두 부모 모두 적용")
        try:
            icon = load_grade_icon(game)
        except Exception:
            icon = None
        self.star_images = []
        if icon:
            sprite = tk.PhotoImage(master=root, data=icon)
            for count in range(1, 6):
                width, height = sprite.width(), sprite.height()
                strip = tk.PhotoImage(master=root, width=count * (width + 1) - 1, height=height)
                for index in range(count):
                    strip.tk.call(strip, "copy", sprite, "-to", index * (width + 1), 0)
                self.star_images.append(strip)
        self.build_star_checks(stars, self.breed_star_flags)
        self.build_merge_options(merge_options)
        matching = self.option_section(breed_options, "부모 조합")
        for label, flag in (("같은 희귀도끼리만 교배", self.same_breed),
                            ("같은 별 등급끼리만 교배", self.same_breed_stars)):
            ttk.Checkbutton(matching, text=label, variable=flag, style="Ocean.TCheckbutton",
                            command=self.update_modes).pack(side="left", padx=(0, 8))
        priority = self.option_section(breed_options, "교배 우선순위")
        labels = ("희귀도 높은 순", "희귀도 낮은 순", "별 등급 높은 순", "별 등급 낮은 순",
                  "남은 교배 적은 순", "남은 교배 많은 순", "시즌합성 재료 우선", "선택 안 함")
        self.breed_priorities = preferences.get("breed.priorities", [0, 2, 4, 6], valid_breed_priorities).copy()
        priority.pack_configure(fill="x")
        priority_boxes = []

        def refresh_priorities():
            for index, box in enumerate(priority_boxes):
                box.current(self.breed_priorities[index] if index < len(self.breed_priorities) else 7)
                box.configure(state="readonly" if index <= len(self.breed_priorities) else "disabled")

        def select_priority(position):
            chosen = priority_boxes[position].current()
            if position > len(self.breed_priorities) or not 0 <= chosen < len(labels):
                refresh_priorities()
                return
            if chosen == 7:
                del self.breed_priorities[position:]
            elif position == len(self.breed_priorities):
                if any(value // 2 == chosen // 2 for value in self.breed_priorities):
                    refresh_priorities()
                    return
                self.breed_priorities.append(chosen)
            else:
                previous = self.breed_priorities[position]
                for other, value in enumerate(self.breed_priorities):
                    if other != position and value // 2 == chosen // 2:
                        self.breed_priorities[other] = previous
                        break
                self.breed_priorities[position] = chosen
            refresh_priorities()
            preferences.set("breed.priorities", self.breed_priorities.copy())
            self.update_modes()

        for position in range(4):
            priority.columnconfigure(position, weight=1, uniform="breed-priorities")
            group = ttk.Frame(priority)
            group.grid(row=0, column=position, sticky="ew", padx=(0, 8) if position < 3 else 0)
            group.columnconfigure(1, weight=1)
            ttk.Label(group, text=f"{position + 1}순위").grid(row=0, column=0, padx=(0, 4))
            box = ttk.Combobox(group, state="readonly", width=13, values=labels)
            box.bind("<<ComboboxSelected>>", lambda _, index=position: select_priority(index))
            box.grid(row=0, column=1, sticky="ew")
            priority_boxes.append(box)
        refresh_priorities()
        divider(major=True)
        controls = ttk.Frame(panel)
        controls.pack(anchor="w", pady=10)
        self.interval = tk.StringVar(value=str(preferences.get("automation.interval", 10, valid_interval)))
        ttk.Label(controls, text="교배·합성 간격 (초)", style="Section.TLabel").pack(side="left")
        interval_input = ttk.Spinbox(controls, textvariable=self.interval, width=5, from_=1, to=3600,
                                    command=self.remember_interval)
        interval_input.pack(side="left", padx=6)
        interval_input.bind("<FocusOut>", self.remember_interval, add="+")
        interval_input.bind("<Return>", self.remember_interval, add="+")
        self.start_button = ttk.Button(controls, text="자동화 시작", command=self.start,
                                       style="Primary.TButton")
        self.start_button.pack(side="left", padx=4)
        ttk.Button(controls, text="중지", command=self.stop, style="Stop.TButton").pack(side="left")
        ttk.Button(controls, text="로그 보기", command=self.open_log).pack(side="left", padx=6)
        divider(major=True)
        history_heading = ttk.Frame(panel)
        history_heading.pack(fill="x", pady=(6, 4))
        ttk.Label(history_heading, text="자동화 기록", style="Section.TLabel").pack(side="left")
        self.results_only = preferences.checkbox("history.results_only", False)
        ttk.Checkbutton(history_heading, text="교배·합성 결과만 보기", variable=self.results_only,
                        style="Ocean.TCheckbutton", command=lambda: self.refresh_log(force_history=True)).pack(
                            side="right",
                        )
        history_panel = ttk.Frame(panel)
        history_panel.pack(fill="both", expand=True)
        self.history = ttk.Treeview(history_panel, columns=("time", "kind", "detail"), show="headings")
        for column, label, width in (("time", "시간", 155), ("kind", "유형", 105), ("detail", "내용", 420)):
            self.history.heading(column, text=label)
            self.history.column(column, width=width, anchor="w", stretch=column == "detail")
        scrollbar = ttk.Scrollbar(history_panel, command=self.history.yview)
        self.history.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.history.pack(side="left", fill="both", expand=True)
        self.log_window = None
        self.last_log = ""
        self.last_history = ()
        self.notifications_started = datetime.now().astimezone()
        self.catalog_path = None
        self.catalog = None
        self.tick()

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            self.check_update(automatic=True)
            return
        window = self.settings_window = tk.Toplevel(self.root)
        window.title(f"{APP_NAME} · 설정")
        window.configure(bg=OCEAN)
        window.transient(self.root)
        window.resizable(False, False)
        panel = ttk.Frame(window, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="즐겨찾기 물고기 알림", font=("Malgun Gothic", 11, "bold")).pack(anchor="w")
        draft = {}

        def save():
            settings = dict(self.notification_settings, **{key: value.get() for key, value in draft.items()})
            if not self.save_notification_settings(settings, window):
                for key, value in draft.items():
                    value.set(self.notification_settings[key])

        for key, label in (("windows", "Windows 팝업 알림"), ("taskbar", "작업표시줄 아이콘 깜박임")):
            draft[key] = tk.BooleanVar(window, value=self.notification_settings[key])
            ttk.Checkbutton(panel, text=label, variable=draft[key], style="Ocean.TCheckbutton", command=save).pack(
                anchor="w", pady=(8, 0))
        ttk.Label(
            panel, wraplength=355, justify="left",
            text="방해 금지 중에도 팝업을 받으려면 Windows 알림 설정의 "
                 "‘우선 순위 알림 설정 → 앱 추가’에서 PCfishMate를 선택하세요. "
                 "앱이 목록에 없으면 첫 알림을 받은 뒤 다시 확인하세요.",
        ).pack(anchor="w", pady=(12, 6))

        def open_windows_notifications():
            try:
                os.startfile("ms-settings:notifications")
            except OSError:
                messagebox.showinfo("Windows 알림 설정",
                                    "Windows 설정 → 시스템 → 알림에서 열 수 있어요.", parent=window)

        ttk.Button(panel, text="Windows 알림 설정 열기",
                   command=open_windows_notifications).pack(anchor="w")
        ttk.Separator(panel).pack(fill="x", pady=(18, 12))
        ttk.Label(panel, text="게임 업데이트 점검", font=("Malgun Gothic", 11, "bold")).pack(anchor="w")
        ttk.Label(panel, textvariable=self.game_check_text, wraplength=355,
                  justify="left").pack(anchor="w", pady=(6, 8))
        ttk.Button(panel, text="다시 확인", command=self.game_check.retry).pack(anchor="w")
        ttk.Separator(panel).pack(fill="x", pady=(14, 12))
        update_card = tk.Frame(panel, bg=PANEL, highlightthickness=1, highlightbackground=WATER)
        update_card.pack(fill="x")
        update_row = tk.Frame(update_card, bg=PANEL)
        update_row.pack(fill="x", padx=10, pady=10)
        tk.Label(update_row, text=self.current_version or "버전 확인 불가", bg=WATER, fg=TEXT,
                 font=("Malgun Gothic", 9, "bold"), padx=6, pady=2).pack(side="left")
        ttk.Style(window).configure("SettingsUpdate.Primary.TButton", font=("Malgun Gothic", 9),
                                     padding=(6, 1))
        self.update_button = ttk.Button(update_row, text=self.update_caption, command=self.update_action,
                                        style="SettingsUpdate.Primary.TButton")
        status_label = tk.Label(update_row, textvariable=self.update_status, bg=PANEL, fg="#B5C8E3",
                                font=("Malgun Gothic", 9), anchor="w")
        status_label.pack(side="left", fill="x", expand=True, padx=(10, 8))
        self.show_update_button()
        self.check_update(automatic=True)
        if self.preferences.status.get():
            ttk.Label(panel, textvariable=self.preferences.status, wraplength=355).pack(anchor="w", pady=(6, 0))


    def save_notification_settings(self, settings, parent):
        path = self.notification_settings_path
        temporary = path.with_name(f"notification-settings-{uuid4().hex}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(settings), encoding="utf-8")
            temporary.replace(path)
        except OSError as error:
            messagebox.showerror("알림 설정 저장 실패", str(error), parent=parent)
            return False
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        if self.notification_settings["taskbar"] and not settings["taskbar"]:
            flash_taskbar(self.root, enabled=False)
        self.notification_settings = settings
        return True

    def build_rarity_checks(self, row, flags, first=0):
        style = ttk.Style(self.root)
        for index, flag in enumerate(flags, first):
            rarity_style = f"Rarity{index}.Ocean.TCheckbutton"
            style.configure(rarity_style, foreground=RARITY_COLORS[index])
            style.map(rarity_style, foreground=[("active", RARITY_COLORS[index])])
            ttk.Checkbutton(row, text=RARITIES[index], variable=flag, style=rarity_style,
                            command=self.update_modes).pack(side="left", padx=(0, 8))

    def build_star_checks(self, row, flags, first=0):
        for count, flag in enumerate(flags, first):
            label = "별 없음" if count == 0 else "★" * count
            appearance = {"image": self.star_images[count - 1]} if count and self.star_images else {}
            ttk.Checkbutton(row, text=label, variable=flag, style="Ocean.TCheckbutton", **appearance,
                            command=self.update_modes).pack(side="left", padx=(0, 8))

    def option_section(self, panel, heading):
        if panel.winfo_children():
            tk.Frame(panel, bg=PANEL, height=1).pack(fill="x", pady=(6, 5))
        ttk.Label(panel, text=heading, style="Section.TLabel").pack(anchor="w", pady=(0, 3))
        row = ttk.Frame(panel)
        row.pack(anchor="w")
        return row

    def build_merge_options(self, panel):
        conditions = self.option_section(panel, "자동 등록 조건")
        for label, flag in zip(("남은 교배 0회만", "수조 배치 제외", "시즌 물고기 제외", "시즌 재료 제외"),
                               self.merge_filters):
            ttk.Checkbutton(conditions, text=label, variable=flag, style="Ocean.TCheckbutton",
                            command=self.update_modes).pack(side="left", padx=(0, 8))
        self.build_rarity_checks(self.option_section(panel, "종 희귀도 조건"), self.merge_rarities, first=1)
        self.build_star_checks(self.option_section(panel, "별 등급 조건"), self.merge_star_flags, first=1)
        matching = self.option_section(panel, "재료 조합")
        for label, flag in (("같은 별 등급 10마리만 합성", self.same_merge_stars),
                            ("같은 희귀도 10마리만 합성", self.same_merge)):
            ttk.Checkbutton(matching, text=label, variable=flag, style="Ocean.TCheckbutton",
                            command=self.update_modes).pack(side="left", padx=(0, 8))

    def mode_settings(self):
        zero, placed, season, materials = (flag.get() for flag in self.merge_filters)
        game = Path(self.game_path.get())
        season_ids, material_ids = [], None
        material_season = None
        if (self.merge_enabled.get() and (season or materials)) or 6 in self.breed_priorities:
            info = (game / "PCFish_Data/resources.assets").stat()
            key = game, info.st_mtime_ns, info.st_size
            if key != self.merge_exclusions_key:
                self.merge_exclusions = season_merge_exclusions(game)
                self.merge_exclusions_key = key
            season_ids, by_season = self.merge_exclusions
            current = active_merge_season(game)
            if current is not None:
                material_ids = by_season.get(current) if current else []
                material_season = current
        return {
            "Breed": self.breed_enabled.get(), "TankUpgrade": self.upgrade_enabled.get(),
            "AutoMerge": self.merge_enabled.get(), "SameBreedRarity": self.same_breed.get(),
            "SameBreedStars": self.same_breed_stars.get(),
            "BreedStars": [i for i, flag in enumerate(self.breed_star_flags) if flag.get()],
            "StarsFirst": bool(self.breed_priorities) and self.breed_priorities[0] // 2 == 1,
            "BreedPriorities": self.breed_priorities.copy(),
            "BreedMaterialSeason": material_season,
            "BreedSeasonMaterials": material_ids if 6 in self.breed_priorities else None,
            "Rarities": [i for i, flag in enumerate(self.flags) if flag.get()],
            "Merge": {"SameRarity": self.same_merge.get(), "SameStars": self.same_merge_stars.get(),
                      "ZeroBreeds": zero,
                      "ExcludePlaced": placed, "ExcludeSeason": season, "ExcludeSeasonMaterials": materials,
                      "Rarities": [i for i, flag in enumerate(self.merge_rarities, 1) if flag.get()],
                      "Stars": [i for i, flag in enumerate(self.merge_star_flags, 1) if flag.get()],
                      "SeasonIds": season_ids, "SeasonMaterials": material_ids},
        }

    def set_update_busy(self, busy):
        self.update_busy = busy
        self.show_update_button()

    def show_update_button(self, label=None):
        if label is not None:
            self.update_caption = label
        button = self.update_button
        if button is None or not button.winfo_exists():
            return
        button.configure(text=self.update_caption, command=self.update_action)
        button.state(["disabled"] if self.update_busy else ["!disabled"])
        if self.available_update is None:
            button.pack_forget()
        elif not button.winfo_manager():
            button.pack(side="right", before=button.master.winfo_children()[-1])

    def check_update(self, automatic=False):
        if self.update_busy:
            return
        self.set_update_busy(True)
        self.update_status.set("업데이트 확인 중…")

        def fetch():
            try:
                current = self.current_version
                latest, asset = latest_release()
                self.update_result.put((current, latest, release_version(latest) > release_version(current),
                                        asset, None, automatic))
            except (OSError, ValueError, HTTPException) as error:
                self.update_result.put((None, None, False, None, str(error), automatic))

        Thread(target=fetch, daemon=True).start()

    def show_update_result(self):
        try:
            current, latest, newer, asset, error, automatic = self.update_result.get_nowait()
        except Empty:
            return
        self.set_update_busy(False)
        if error:
            self.update_status.set(f"업데이트 확인 실패 · {error}")
            if automatic:
                self.next_auto_check = time.monotonic() + 60
            else:
                messagebox.showerror("업데이트 확인", f"GitHub 릴리스를 확인하지 못했습니다.\n{error}",
                                     parent=self.root)
            return

        self.auto_update_notice = ""
        self.available_update = latest if newer else None
        self.update_caption = "업데이트"
        self.update_status.set(f"새 버전 {latest}이 있어요." if newer else "최신 버전입니다.")
        self.show_update_button()
        if not newer:
            if not automatic:
                messagebox.showinfo("업데이트 확인", f"최신 버전입니다.\n\n현재 버전 {current}",
                                    parent=self.root)
            return
        if automatic:
            return
        if getattr(sys, "frozen", False) and verified_update_asset(latest, asset):
            self.download_update(latest, asset)
        else:
            webbrowser.open(RELEASE_PAGE)

    def download_update(self, tag, asset):
        self.set_update_busy(True)
        self.show_update_button("받는 중…")
        self.update_status.set("업데이트를 다운로드하고 있습니다.")

        def fetch():
            staged = None
            try:
                url = f"{RELEASE_DOWNLOAD}/{tag}/PCfishMate.exe"
                if not verified_update_asset(tag, asset):
                    raise ValueError("업데이트 파일의 SHA-256을 확인할 수 없습니다.")
                digest = asset["digest"]
                with tempfile.NamedTemporaryFile(prefix="PCfishMate-update-", suffix=".exe", delete=False) as output:
                    staged = Path(output.name)
                try:
                    with urlopen(url, timeout=30) as response, staged.open("wb") as output:
                        if urlsplit(response.url).scheme != "https":
                            raise ValueError("업데이트 다운로드 연결을 확인할 수 없습니다.")
                        shutil.copyfileobj(response, output)
                except OSError as error:
                    if not certificate_error(error):
                        raise
                    windows_https(url, timeout=180, output=staged)
                with staged.open("rb") as stream:
                    if file_digest(stream, "sha256").hexdigest() != digest[7:]:
                        raise ValueError("업데이트 파일 검증에 실패했습니다.")
                self.download_result.put((staged, update_module_digest(staged), None))
            except (OSError, ValueError, HTTPException) as error:
                if staged:
                    try:
                        staged.unlink(missing_ok=True)
                    except OSError:
                        pass
                self.download_result.put((None, None, str(error)))

        Thread(target=fetch, daemon=True).start()

    def finish_update_download(self):
        try:
            staged, digest, error = self.download_result.get_nowait()
        except Empty:
            return

        if error:
            self.set_update_busy(False)
            self.show_update_button()
            self.auto_update_notice = "업데이트 다운로드 실패 · 업데이트 버튼에서 다시 시도할 수 있어요."
            messagebox.showerror("업데이트 실패", error, parent=self.root)
            return
        self.pending_update = staged
        self.pending_module_digest = digest
        self.show_update_button("설치 대기 중…")

    def install_pending_update(self):
        staged = self.pending_update
        if staged is None:
            return

        if self.pending_module_digest is None or not ready_game(
                Path(self.game_path.get()), self.pending_module_digest, allow_legacy_doorstop=True):
            try:
                if game_is_running():
                    self.show_update_button("게임 재시작 준비 중")
                    self.auto_update_notice = "모듈 업데이트를 위해 게임을 종료하는 중 · 완료 후 다시 실행해요."
                    if not self.update_game_close_requested:
                        self.stop()
                        request_game_close()
                        self.update_game_close_requested = True
                        self.update_restart_game = True
                    return
            except (OSError, subprocess.SubprocessError):
                self.auto_update_notice = "게임 실행 상태를 확인하는 중이에요."
                return

        self.set_update_busy(True)
        try:
            target = Path(sys.executable)
            if target.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                raise PermissionError("PCfishMate.exe가 읽기 전용으로 설정되어 있습니다.")
            with tempfile.NamedTemporaryFile(dir=target.parent):
                pass
            env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
            if self.update_restart_game:
                env["PCFISHMATE_RESTART_GAME"] = "1"
            subprocess.Popen([str(staged), "--apply-update", str(os.getpid()), sys.executable], env=env)
        except OSError as error:
            self.auto_update_notice = ""
            self.update_action = self.retry_pending_update
            self.show_update_button("설치 다시 시도")
            self.set_update_busy(False)
            messagebox.showerror(
                "업데이트 실패", f"실행 파일을 교체할 준비를 하지 못했어요.\n{error}", parent=self.root,
            )
            return

        self.pending_update = None
        self.close()
        return True

    def retry_pending_update(self):
        self.set_update_busy(True)
        self.show_update_button("설치 대기 중…")

    def open_log(self):
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.lift()
            return
        self.log_window = tk.Toplevel(self.root)
        self.log_window.title(f"{APP_NAME} · 자동화 로그")
        self.log_window.geometry("740x420")
        logs = ttk.Frame(self.log_window, padding=12)
        logs.pack(fill="both", expand=True)
        self.log_module_version = tk.StringVar(master=logs)
        ttk.Label(logs, textvariable=self.log_module_version).pack(anchor="w", pady=(0, 8))
        body = ttk.Frame(logs)
        body.pack(fill="both", expand=True)
        self.log = tk.Text(body, height=12, wrap="word", state="disabled",
                           background=PANEL, foreground=TEXT, relief="flat")
        scrollbar = ttk.Scrollbar(body, command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        self.show_log(self.last_log)
        self.refresh_log_version()

    def refresh_log_version(self):
        if self.log_window is None or not self.log_window.winfo_exists():
            return
        label = "모듈 버전 · 게임 연결 대기 중"
        if self.connected:
            log = Path(self.game_path.get()) / "BepInEx/LogOutput.log"
            try:
                with log.open("rb") as stream:
                    startup = stream.read(131072)
                versions = re.findall(rb"Loading \[PC Fish Internal Breeding ([^\]\r\n]+)\]", startup)
            except OSError:
                versions = []
            label = "모듈 버전 · " + (versions[-1].decode("ascii", errors="replace") if versions else "확인할 수 없음")
        self.log_module_version.set(label)

    def show_log(self, text):
        if self.log_window is None or not self.log_window.winfo_exists():
            return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def fish_label(self, variant):
        if not variant:
            return "확인되지 않음"
        found = self.catalog.variants.get(self.catalog.canonical_variant(variant)) if self.catalog else None
        if found:
            species, rarity, stars = found
            name = self.catalog.names.get(species, species)
            grade = f" · {stars}성" if stars else ""
            return f"{name} · {RARITIES[rarity]}{grade}"
        return variant

    def refresh_log(self, force_history=False):
        game = Path(self.game_path.get())
        path = game / "BepInEx" / "LogOutput.log"
        try:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 48_000))
                lines = stream.read().decode("utf-8", errors="replace").splitlines()
            useful = [line for line in lines if "PC Fish Internal Breeding" in line
                      or line.startswith(("[Error", "[Fatal"))]
            text = "\n".join(useful[-100:])
        except OSError:
            useful = []
            text = ""
        if text != self.last_log:
            self.last_log = text
            self.show_log(text)
        event_path = BRIDGE / "events.jsonl"
        try:
            with event_path.open("rb") as stream:
                stream.seek(max(0, event_path.stat().st_size - 96_000))
                records = tuple(stream.read().decode("utf-8", errors="replace").splitlines()[-250:])
        except OSError:
            return
        try:
            info = (game / "PCFish_Data/resources.assets").stat()
            catalog_key = game, info.st_mtime_ns, info.st_size
        except OSError:
            catalog_key = game, None, None
        if not force_history and records == self.last_history and catalog_key == self.catalog_path:
            return
        new_records = Counter(records) - Counter(self.last_history)
        self.last_history = records
        if catalog_key != self.catalog_path:
            self.catalog = None
        if records and self.catalog is None:
            try:
                self.catalog = GameData(install=game)
            except (OSError, ValueError, KeyError):
                pass
            else:
                self.catalog_path = catalog_key
        else:
            self.catalog_path = catalog_key
        self.history.delete(*self.history.get_children())
        notifications = []
        favorites = self.catalog_tab.favorites_for(self.catalog) if self.catalog else set()
        results_only = self.results_only.get()
        for line in reversed(records):
            try:
                event = json.loads(line)
                occurred = datetime.fromisoformat(event["Time"]).astimezone()
                stamp = occurred.strftime("%Y-%m-%d %H:%M:%S")
                kind, detail = event["Kind"], event["Message"]
                child = event.get("Child")
                if isinstance(child, str) and self.catalog:
                    child = self.catalog.canonical_variant(child)
                if (new_records[line] and occurred >= self.notifications_started
                        and kind in ("교배 완료", "합성 완료") and isinstance(child, str)
                        and child in favorites and self.catalog
                        and child in self.catalog.variants):
                    species, _, stars = self.catalog.variants[child]
                    notifications.append((child, self.catalog.names.get(species, species), stars))
                    new_records[line] -= 1
                if results_only:
                    if kind not in ("교배 완료", "합성 완료"):
                        continue
                    detail = self.fish_label(child)
                elif kind == "교배 요청":
                    continue
                elif kind == "교배 완료":
                    first, second = map(self.fish_label, event["Parents"])
                    detail = f"{first} + {second} → {self.fish_label(event['Child'])}"
                elif kind == "합성 완료" and "Child" in event:
                    detail = f"{detail} → {self.fish_label(event['Child'])}"
            except (KeyError, TypeError, ValueError):
                continue
            self.history.insert("", "end", values=(stamp, kind, detail))
        if notifications:
            self.send_favorite_notifications(game, list(reversed(notifications)))

    def save_season_notification(self, enabled):
        settings = dict(self.notification_settings, season_ready=enabled)
        return self.save_notification_settings(settings, self.root)

    def send_season_notifications(self, game, notifications):
        if self.notification_settings["taskbar"]:
            flash_taskbar(self.root)
        Thread(target=notify_favorites, args=(
            game, BRIDGE / "notification-art", notifications,
            lambda: self.notification_settings["season_ready"],
        ), kwargs={"ending": "합성이 가능합니다!"}, daemon=True).start()

    def send_favorite_notifications(self, game, notifications):
        if self.notification_settings["taskbar"]:
            flash_taskbar(self.root)
        if self.notification_settings["windows"]:
            Thread(target=notify_favorites, args=(game, BRIDGE / "notification-art",
                                                  notifications, lambda: self.notification_settings["windows"]),
                   daemon=True).start()

    def write(self, command):
        BRIDGE.mkdir(parents=True, exist_ok=True)
        temporary = BRIDGE / f"{self.run_id}.tmp"
        temporary.write_text(json.dumps(command), encoding="utf-8")
        target = BRIDGE / "command.json"
        for delay in (0.015, 0.030, 0.060, None):
            try:
                temporary.replace(target)
                return
            except OSError as error:
                if delay is None or getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)

    def remember_interval(self, _event=None):
        try:
            interval = int(self.interval.get())
        except ValueError:
            return
        if valid_interval(interval) and interval != self.preferences.get("automation.interval", 10, valid_interval):
            self.preferences.set("automation.interval", interval)

    def start(self):
        try:
            modes = self.mode_settings()
        except (OSError, ValueError) as error:
            self.status.set(f"합성 설정 오류 · {error}")
            return
        if not any(modes[key] for key in ("Breed", "TankUpgrade", "AutoMerge")):
            self.status.set("실행할 자동화 기능을 하나 이상 선택하세요.")
            return
        try:
            interval = int(self.interval.get()) if modes["Breed"] or modes["AutoMerge"] else 10
            if not valid_interval(interval):
                raise ValueError
        except ValueError:
            self.status.set("1~3600초 사이의 간격을 입력하세요.")
            return
        self.remember_interval()
        self.run_id = uuid4().hex
        self.command = {"RunId": self.run_id, "Enabled": True, "Interval": interval, **modes}
        self.tick_status()
        if self.connected:
            return
        if self.incompatible:
            self.command = None
            return
        self.launch_game()

    def open_game_window(self):
        try:
            if focus_game_window():
                if not self.connected and not self.launch_pending and self.connection_deadline is None:
                    self.launch_notice = "게임이 실행 중이에요 · 모듈 연결이 필요하면 게임을 종료한 뒤 다시 실행하세요."
                    self.tick_status()
                return
        except (OSError, subprocess.SubprocessError):
            pass
        self.launch_game()

    def launch_game(self):
        if self.connected or self.launch_pending or self.connection_deadline is not None:
            return
        self.launch_pending = True
        self.launch_notice = ""
        game = Path(self.game_path.get())
        self.game_check.begin_launch()

        def launch():
            try:
                launch_game_with_module(game, self.launch_cancelled)
            except (OSError, ValueError, configparser.Error, subprocess.SubprocessError) as error:
                self.launch_results.put(f"게임 실행 대기 · {error}")
            else:
                self.launch_results.put("")

        Thread(target=launch, daemon=True).start()
        self.tick_status()

    def finish_game_launch(self):
        try:
            self.launch_notice = self.launch_results.get_nowait()
        except Empty:
            return
        self.launch_pending = False
        if self.launch_notice:
            self.command = None
        elif not self.connected:
            self.connection_deadline = time.monotonic() + 180

    def stop(self):
        self.command = None
        self.connection_deadline = None
        self.start_button.state(["!disabled"])
        try:
            self.write({"RunId": self.run_id, "Enabled": False, "Interval": 10, "Rarities": []})
        except OSError as error:
            self.status.set(f"중지 요청 전달 실패 · {error}")

    def update_modes(self):
        if self.command is None:
            return
        try:
            modes = self.mode_settings()
        except (OSError, ValueError) as error:
            self.stop()
            self.status.set(f"합성 설정 오류 · {error}")
            return
        if not any(modes[key] for key in ("Breed", "TankUpgrade", "AutoMerge")):
            self.stop()
            return
        self.command.update(modes)
        self.tick_status()

    def close(self):
        self.remember_interval()
        self.preferences.flush(retry=False)
        self.launch_cancelled.set()
        if self.pending_update is not None:
            staged = self.pending_update
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass
            self.pending_update = None
        if self.command is not None:
            self.stop()
        self.root.destroy()

    def update_heart_status(self, state):
        count = state.get("HeartCount")
        maximum = state.get("HeartMax")
        if type(count) is not int or count < 0:
            self.heart_row.grid_remove()
            return
        known_max = type(maximum) is int and maximum > 0
        display = (count, maximum if known_max else None)
        if display != self.heart_display:
            for icon in self.heart_icons.winfo_children():
                icon.destroy()
            if known_max:
                for index in range(maximum if maximum <= 5 else 1):
                    filled = index < count
                    image = self.heart_images.get(filled)
                    tk.Label(self.heart_icons, bg=PANEL, fg=TEXT, image=image or "",
                             text="" if image else ("♥" if filled else "♡")).pack(side="left", padx=1)
            self.heart_display = display
        label = f"교배 하트 {count}/{maximum}" if known_max else f"교배 하트 {count}개"
        next_at = state.get("NextHeartAt")
        if known_max and count >= maximum:
            label += " · 가득 참"
        elif type(next_at) is int and next_at > 0:
            seconds = max(0, next_at - int(time.time()))
            minutes, seconds = divmod(seconds, 60)
            label += f" · 다음 {minutes}분 {seconds:02d}초"
        self.heart_text.set(label)
        self.heart_row.grid(row=0, column=1, padx=8, pady=8)

    def tick_status(self):
        self.connected = False
        self.incompatible = False
        heart_state = {}
        status_written = 0
        try:
            path = BRIDGE / "status.json"
            stamp = path.stat()
            connected = time.time() - stamp.st_mtime < 5
            if connected:
                state = json.loads(path.read_text(encoding="utf-8"))
                connected = Path(state["GameRoot"]).resolve() == Path(self.game_path.get()).resolve()
            if connected:
                status = ("실행 중 · " if state["Running"] else "") + state["Message"]
                if state.get("MergeMessage"):
                    status += "\n합성 · " + state["MergeMessage"]
                for error in state.get("FeatureErrors", []):
                    status += "\n" + error
                self.status.set(status)
                connected = state.get("Version") == 3
                if not connected:
                    self.incompatible = True
                    self.command = None
                    self.connection_deadline = None
                    self.status.set("새 모듈을 적용하려면 게임을 다시 시작하세요.")
                else:
                    self.connected = True
                    heart_state = state
                    status_written = stamp.st_mtime_ns
                    self.connection_deadline = None
                    self.launch_notice = ""
                    if self.command:
                        if (6 in self.command.get("BreedPriorities", [])
                                or (self.command.get("AutoMerge")
                                    and self.command.get("Merge", {}).get("ExcludeSeasonMaterials"))):
                            try:
                                self.command.update(self.mode_settings())
                            except (OSError, ValueError):
                                self.command["Merge"]["SeasonMaterials"] = None
                                self.command["BreedMaterialSeason"] = None
                                self.command["BreedSeasonMaterials"] = None
                        try:
                            self.write(self.command)
                        except OSError:
                            self.status.set("자동화 명령 전달 대기 중 · 잠시 후 다시 시도합니다")
            else:
                self.status.set("게임 플러그인 연결 대기 중")
        except (OSError, ValueError, KeyError, TypeError):
            self.status.set("게임 플러그인 연결 대기 중")
        self.update_heart_status(heart_state)
        self.color_tab.update_connection(heart_state)
        if self.launch_pending:
            self.status.set("게임 업데이트 상태와 모듈 캐시를 확인하는 중…")
            button_text = "게임 준비 중…"
        elif self.connection_deadline is not None:
            if time.monotonic() < self.connection_deadline:
                self.status.set(game_startup_message(self.game_check.game, self.game_check.launch_started_at))
                button_text = "게임 시작 중…"
            else:
                self.command = None
                self.connection_deadline = None
                self.launch_notice = "게임 모듈 연결 시간 초과 · Steam에서 기본 실행하거나 로그를 확인해 주세요."
                button_text = "게임 실행"
        else:
            button_text = "게임 열기" if self.connected else "게임 실행"
        self.game_button.configure(text=button_text)
        if self.launch_notice:
            self.status.set(self.launch_notice)
        self.start_button.state(["disabled"] if self.launch_pending or self.connection_deadline is not None else ["!disabled"])
        return heart_state, status_written

    def tick(self):
        self.finish_game_launch()
        module_status, status_written = self.tick_status()
        self.game_check_text.set(self.game_check.poll(
            module_status, status_written,
            connecting=self.launch_pending or self.connection_deadline is not None,
            launch_issue=self.launch_notice or self.incompatible,
        ))
        self.refresh_log()
        self.refresh_log_version()
        self.show_update_result()
        self.finish_update_download()
        if self.pending_update is not None and self.update_busy:
            if self.install_pending_update():
                return
        if self.auto_update_notice:
            self.status.set(f"{self.status.get()}\n{self.auto_update_notice}")
        self.root.after(1000, self.tick)


def apply_update(parent_pid, target):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    parent = kernel.OpenProcess(0x00100000, False, parent_pid)
    if parent:
        try:
            if kernel.WaitForSingleObject(parent, 30000) != 0:
                raise OSError("이전 PCfishMate가 종료되지 않았습니다.")
        finally:
            kernel.CloseHandle(parent)
    elif ctypes.get_last_error() != 87:
        raise ctypes.WinError(ctypes.get_last_error())

    if target.suffix.lower() != ".exe" or not target.is_file():
        raise ValueError("기존 PCfishMate 실행 파일을 찾을 수 없습니다.")
    staged = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    backup = staged.with_suffix(".bak")
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    try:
        shutil.copyfile(sys.executable, staged)
        shutil.copyfile(target, backup)
        deadline = time.monotonic() + 10
        while True:
            try:
                staged.replace(target)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)
        try:
            subprocess.Popen([str(target)], env=env)
        except OSError:
            try:
                backup.replace(target)
            except OSError as error:
                raise OSError(f"이전 버전 백업을 복원하지 못했습니다. 백업 파일: {backup}") from error
            raise
        else:
            backup.unlink(missing_ok=True)
    finally:
        staged.unlink(missing_ok=True)


if __name__ == "__main__":
    if getattr(sys, "frozen", False) and len(sys.argv) == 3 and sys.argv[1] == "--check-update-module":
        try:
            Path(sys.argv[2]).write_text(module_digest(installer_asset("PCFishInternal.dll")), encoding="ascii")
        except OSError:
            raise SystemExit(1)
        raise SystemExit(0)
    if sys.argv[1:] == ["--check-image-runtime"]:
        from PIL import Image
        from UnityPy.export import SpriteHelper
        from fish_color_assets import TextureRegion

        region = TextureRegion("check", 2, 2, 0, 0, 2, 2)
        image = Image.frombytes("RGBA", (2, 2), bytes(range(16)))
        round_trip = region.decode(region.encode(image)).tobytes() == image.tobytes()
        for name in DRAWING_TOOLS:
            with Image.open(ASSETS / "color-tools" / f"{name}.png") as icon:
                icon.verify()
        raise SystemExit(0 if callable(SpriteHelper.get_image_from_sprite) and round_trip else 1)
    if getattr(sys, "frozen", False) and len(sys.argv) == 4 and sys.argv[1] == "--apply-update":
        try:
            apply_update(int(sys.argv[2]), Path(sys.argv[3]))
        except (OSError, ValueError) as error:
            ctypes.windll.user32.MessageBoxW(None, str(error), "PCfishMate 업데이트 실패", 0x10)
            raise SystemExit(1)
        raise SystemExit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--check-season":
        report = Path(sys.argv[2])
        try:
            game_path = find_game()
            check_game_assets(game_path)
            game = GameData(install=game_path)
            rows, _ = game.rows()
            variants, images = load_season_art(game, game_path)
            catalog_images = catalog_art(game_path, game.variants)
            if not images or not catalog_images:
                raise ValueError("시즌 또는 도감 이미지를 읽지 못했습니다.")
            result = {"recipes": len(game.recipes), "owned": sum(row[3] for row in rows),
                      "variants": len(variants), "images": len(images),
                      "catalog_images": len(catalog_images)}
        except Exception as error:
            report.write_text(str(error), encoding="utf-8")
            raise SystemExit(1)
        report.write_text(json.dumps(result), encoding="utf-8")
        raise SystemExit(0)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    root = tk.Tk()
    root.withdraw()
    if len(sys.argv) in (3, 5) and sys.argv[1] == "--install-module":
        try:
            if len(sys.argv) == 5:
                port, token = int(sys.argv[3]), sys.argv[4]
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reporter:
                    def report(step):
                        try:
                            reporter.sendto(f"{token}:{step}".encode("ascii"), ("127.0.0.1", port))
                        except OSError:
                            pass

                    install_module(Path(sys.argv[2]), report)
            else:
                install_module(Path(sys.argv[2]))
        except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
            messagebox.showerror("모듈 설치 실패", str(error), parent=root)
            raise SystemExit(1)
        finally:
            root.destroy()
    else:
        game = setup_game(root)
        if game is None:
            root.destroy()
        else:
            controller = Controller(root, game)
            if os.environ.pop("PCFISHMATE_RESTART_GAME", None) == "1":
                controller.launch_game()
            root.deiconify()
            root.mainloop()
