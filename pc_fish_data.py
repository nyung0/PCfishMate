"""Read the local PC FISH catalog and save without changing either file."""
from contextlib import ExitStack, contextmanager
import ctypes as c
import csv
import hashlib
from io import StringIO
import json
import re
import struct
from pathlib import Path

import UnityPy
from fsspec.implementations.local import LocalFileSystem

INSTALL = Path(r"C:\Program Files (x86)\Steam\steamapps\common\PC FISH")
SAVE = Path.home() / "AppData/LocalLow/NANOO COMPANY Inc_/PCFish/SaveFile.es3"


def aes_decrypt(key, iv, data):
    dll = c.WinDLL("bcrypt")
    ptr = c.c_void_p
    num = c.c_ulong
    outnum = c.POINTER(num)
    outptr = c.POINTER(ptr)
    signatures = {
        "BCryptOpenAlgorithmProvider": [outptr, c.c_wchar_p, c.c_wchar_p, num],
        "BCryptSetProperty": [ptr, c.c_wchar_p, ptr, num, num],
        "BCryptGenerateSymmetricKey": [ptr, outptr, ptr, num, ptr, num, num],
        "BCryptDecrypt": [ptr, ptr, num, ptr, ptr, num, ptr, num, outnum, num],
        "BCryptDestroyKey": [ptr],
        "BCryptCloseAlgorithmProvider": [ptr, num],
    }
    for name, args in signatures.items():
        function = getattr(dll, name)
        function.argtypes = args
        function.restype = c.c_long

    def check(status):
        if status:
            raise ValueError("게임 저장 파일을 해석할 수 없습니다.")

    algorithm, handle = ptr(), ptr()
    check(dll.BCryptOpenAlgorithmProvider(c.byref(algorithm), "AES", None, 0))
    try:
        mode = c.create_unicode_buffer("ChainingModeCBC")
        check(dll.BCryptSetProperty(algorithm, "ChainingMode", mode, c.sizeof(mode), 0))
        check(dll.BCryptGenerateSymmetricKey(algorithm, c.byref(handle), None, 0, key, len(key), 0))
        try:
            output = c.create_string_buffer(len(data))
            iv_buffer = c.create_string_buffer(iv, len(iv))
            size = num()
            check(dll.BCryptDecrypt(handle, data, len(data), None, iv_buffer, len(iv),
                                    output, len(output), c.byref(size), 1))
            return output.raw[:size.value]
        finally:
            dll.BCryptDestroyKey(handle)
    finally:
        dll.BCryptCloseAlgorithmProvider(algorithm, 0)


def asset_string(data, offset):
    size, = struct.unpack_from("<I", data, offset)
    if size > 1024:
        raise ValueError("지원하지 않는 게임 리소스 형식입니다.")
    return data[offset + 4:offset + 4 + size].decode("utf-8"), offset + 4 + ((size + 3) & ~3)


def fish_sprite_files(install):
    folder = install / "PCFish_Data"
    return [*sorted(folder.glob("sharedassets*.assets")), folder / "resources.assets"]


def fish_asset_revision(install):
    folder = install / "PCFish_Data"
    paths = [*fish_sprite_files(install), *sorted(folder.glob("*.assets.resS")), *sorted(folder.glob("*.resource"))]
    revision = []
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        revision.append((path.name, info.st_size, info.st_mtime_ns))
    return tuple(revision)


class AssetFileSystem(LocalFileSystem):
    cachable = False

    def __init__(self, opened):
        super().__init__()
        self.opened = opened

    def open(self, *args, **kwargs):
        return self.opened.enter_context(super().open(*args, **kwargs))


@contextmanager
def open_game_asset(path):
    # Close both the asset and any texture files UnityPy opens while decoding sprites.
    with ExitStack() as opened:
        yield UnityPy.load(str(path), fs=AssetFileSystem(opened))


def available_fish_tables(assets):
    tables = {"fish_list": [], "fish_season_recipe": []}
    for obj in UnityPy.load(assets).objects:
        if obj.type.name != "TextAsset":
            continue
        match = re.fullmatch(r"(fish_list|fish_season_recipe)_v(\d+(?:\.\d+)*)", obj.peek_name() or "")
        if match:
            tables[match[1]].append((tuple(map(int, match[2].split("."))), obj))
    return {name: [obj for _, obj in sorted(found, key=lambda item: item[0], reverse=True)]
            for name, found in tables.items()}


def csv_asset(obj):
    return csv.DictReader(StringIO(obj.read().m_Script.lstrip("\ufeff")))


def season_recipe_rows(tables):
    # Historical recipe assets belong to earlier seasons. If two assets overlap,
    # keep the whole definition from the latest table for that season.
    seen = set()
    for table in tables:
        recipes = {}
        for row in csv_asset(table):
            season = int(row["season"])
            recipes.setdefault(season, []).append((season, row["seasonFishType"], int(row["seasonFishGrade"]),
                                                   row["recipeFishType"], int(row["recipeFishGrade"]),
                                                   int(row["recipeAmount"])))
        for season, rows in recipes.items():
            if season not in seen:
                yield from rows
        seen.update(recipes)


class GameData:
    def __init__(self, install=INSTALL, save=SAVE):
        self.save = save
        assets = (install / "PCFish_Data/resources.assets").read_bytes()
        defaults = re.search(rb"ES3Defaults\x00.{0,128}?SaveFile\.es3.{1,24}?([!-~]{10,40})",
                             assets, re.DOTALL)
        if not defaults:
            raise ValueError("설치본에서 저장 형식 정보를 찾지 못했습니다.")
        self._key_material = defaults[1]
        self.names = {}
        for match in re.finditer(rb"Fish/(fs\d{5})\x00{0,3}\x00\x00\x00\x00\x0f\x00\x00\x00", assets):
            try:
                _, offset = asset_string(assets, match.end())
                korean, _ = asset_string(assets, offset)
                if korean:
                    self.names[match[1].decode().upper()] = korean
            except (UnicodeError, ValueError, struct.error):
                continue
        tables = available_fish_tables(assets)
        fish_tables = tables["fish_list"]
        if not fish_tables:
            raise ValueError("설치본에서 도감 데이터를 찾지 못했습니다.")
        current_rows = list(csv_asset(fish_tables[0]))
        self.variants = {row["fish"]: (row["type"], int(row["level"]), int(row["grade"]))
                         for row in current_rows}
        if not self.variants:
            raise ValueError("최신 도감 목록에 물고기가 없습니다.")
        by_index = {row["index"]: row for row in current_rows if row.get("index")}
        self.variant_aliases = {}
        if by_index:
            for table in fish_tables[1:]:
                for row in csv_asset(table):
                    current = by_index.get(row.get("index"))
                    old = row.get("fish")
                    if (current and old and old not in self.variants and row["type"] == current["type"]
                            and row["grade"] == current["grade"]
                            and old.rsplit("_", 1)[-1] == current["fish"].rsplit("_", 1)[-1]):
                        self.variant_aliases.setdefault(old, current["fish"])
        upgrade_tables = re.findall(
            rb"tank_level_v(\d+)\.(\d+)\x00.{4}level,requireExp,exp,[^\r\n]+\r?\n"
            rb"((?:[0-9][^\x00\r\n]+\r?\n?)+)", assets, re.DOTALL)
        upgrade_table = max(upgrade_tables, key=lambda table: (int(table[0]), int(table[1])),
                            default=(b"0", b"0", b""))[2]
        self.upgrades = {
            int(level): int(total) + int(cost)
            for level, cost, total in re.findall(
                rb"(?m)^(\d{1,2}),(\d+),(\d+),\d+,\d+,(?:BF\d+|none),DECO_00_\d+",
                upgrade_table)
            if int(cost) > 0 and int(level) < 10
        }
        self.recipes = {}
        self.recipe_rows = tuple(season_recipe_rows(tables["fish_season_recipe"]))
        for season, target, stars, material, grade, qty in self.recipe_rows:
            name = self.names.get(target, target)
            self.recipes.setdefault((season, name, stars), {})[(self.names.get(material, material), grade)] = qty
        self._stamp = None
        self._state = None

    def canonical_variant(self, variant):
        return self.variant_aliases.get(variant, variant)

    def state(self):
        stamp = self.save.stat().st_mtime_ns
        if stamp != self._stamp:
            data = self.save.read_bytes()
            iv = data[:16]
            key = hashlib.pbkdf2_hmac("sha1", self._key_material, iv, 100, 16)
            raw = aes_decrypt(key, iv, data[16:]).decode("utf-8")
            # ES3 emits unquoted integer keys in the achievement dictionary.
            raw = re.sub(r'("achievementCount"\s*:\s*\{)([^}]*)(\})',
                         lambda m: m[1] + re.sub(r'(\d+)\s*:', r'"\1":', m[2]) + m[3], raw)
            state = json.loads(raw)["Basic"]["value"]
            if not isinstance(state["fishList"], list):
                raise ValueError("지원하지 않는 보유 목록 형식입니다.")
            self._state, self._stamp = state, stamp
        return self._state

    def can_upgrade(self, state):
        target = self.upgrades.get(state["tankLevel"])
        return target is not None and state["tankExp"] >= target

    def rows(self):
        state = self.state()
        rows = {(self.names.get(species, species), rarity, stars): 0
                for species, rarity, stars in self.variants.values()}
        remaining = {}
        for fish in state["fishList"]:
            species, rarity, stars = self.variants.get(
                self.canonical_variant(fish["Fish"]), (fish["Type"], fish["Level"], fish["Grade"]))
            row = self.names.get(species, species), rarity, stars
            rows[row] = rows.get(row, 0) + 1
            left = max(0, fish.get("BreedCount", 0))
            remaining[row] = remaining.get(row, 0) + left
        return [list(row) + [amount] for row, amount in sorted(rows.items())], remaining
