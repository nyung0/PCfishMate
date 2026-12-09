from collections import defaultdict
from io import BytesIO
import json
import logging
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

from PIL import Image, ImageOps

from app_preferences import valid_sort_order
from ocean_ui import CardGrid, RARITIES
from pc_fish_data import GameData, fish_asset_revision, fish_sprite_files, open_game_asset


SORT_LABELS = ("가나다순", "가나다 역순", "희귀도 낮은 순", "희귀도 높은 순",
               "별 등급 낮은 순", "별 등급 높은 순")


def catalog_capacity(status_path, install):
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
        capacity = status["FishCapacity"]
        if type(capacity) is int and capacity > 0 and Path(status["GameRoot"]).resolve() == install.resolve():
            return capacity
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    return None


def catalog_stock(state, game):
    discovered = {game.canonical_variant(variant) for variants in state.get("fishCollection", {}).values()
                  for variant in variants}
    totals = defaultdict(lambda: [0, 0, 0])
    for fish in state["fishList"]:
        variant = game.canonical_variant(fish["Fish"])
        count = totals[variant]
        count[0] += 1
        count[1] += max(0, fish.get("BreedCount", 0))
        count[2] += max(0, fish.get("BreedMaxCount", 0))
    return discovered | totals.keys(), dict(totals)


def catalog_art(install, variants, size=(65, 42)):
    wanted = set(variants)
    pictures = {}
    for path in fish_sprite_files(install):
        if not wanted:
            break
        with open_game_asset(path) as assets:
            for obj in assets.objects:
                if obj.type.name != "Sprite" or (variant := obj.peek_name()) not in wanted:
                    continue
                fish = obj.read().image.convert("RGBA")
                if not (bounds := fish.getbbox()):
                    continue
                fish = fish.crop(bounds)
                fish.thumbnail(size, Image.Resampling.NEAREST)
                gray = ImageOps.grayscale(fish).convert("RGBA")
                gray.putalpha(fish.getchannel("A"))
                for discovered, sprite in ((True, fish), (False, gray)):
                    with BytesIO() as output:
                        sprite.save(output, format="PNG")
                        pictures[variant, discovered] = output.getvalue()
                wanted.remove(variant)
                if not wanted:
                    break
    return pictures


def read_favorites(path):
    saved = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(saved, list):
        raise ValueError("즐겨찾기 파일 형식이 올바르지 않습니다.")
    return {variant for variant in saved if isinstance(variant, str) and variant}


def write_favorites(path, favorites):
    temporary = path.with_name(f"favorites-{uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(sorted(favorites)), encoding="utf-8")
        temporary.replace(path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class CatalogTab(ttk.Frame):
    def __init__(self, parent, game_path, favorites_path, preferences):
        super().__init__(parent, padding=16)
        self.game_path = game_path
        self.result = Queue()
        self.install = self.game = self.stock = self.view = self.asset_revision = None
        self.images = {}
        self.loading = False
        self.preferences = preferences
        self.rarity = preferences.get("catalog.rarity", None, lambda rarity: (
            rarity is None or (type(rarity) is int and 1 <= rarity < len(RARITIES))
        ))
        self.favorites_only = preferences.checkbox("catalog.favorites_only", False)
        self.favorites_path = favorites_path
        self.favorites_backup = favorites_path.with_suffix(".json.bak")
        self.favorites_status = tk.StringVar(value="")
        self.favorites_pending = {}
        try:
            self.favorites = read_favorites(favorites_path)
        except (OSError, ValueError) as primary_error:
            try:
                self.favorites = read_favorites(self.favorites_backup)
                self.favorites_status.set("즐겨찾기 백업을 불러왔어요.")
            except (OSError, ValueError) as backup_error:
                self.favorites = set()
                if not all(isinstance(error, FileNotFoundError) for error in (primary_error, backup_error)):
                    self.favorites_status.set("저장된 즐겨찾기를 읽지 못했어요.")
        self.visible_variants = []

        filters = ttk.Frame(self)
        filters.pack(fill="x")
        self.filters = {}
        for column, (rarity, label) in enumerate([(None, "전체"), *enumerate(RARITIES[1:], 1)]):
            filters.columnconfigure(column, weight=1, uniform="rarity")
            button = ttk.Button(filters, text=label, width=5,
                                style="Primary.TButton" if rarity == self.rarity else "TButton",
                                command=lambda selected=rarity: self.select_rarity(selected))
            button.grid(row=0, column=column, sticky="ew", padx=2)
            self.filters[rarity] = button

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(8, 4))
        ttk.Label(controls, text="정렬", style="Section.TLabel").pack(side="left", padx=(0, 8))
        self.sort_order = preferences.get("catalog.sort_order", [0, 2, 4], valid_sort_order).copy()
        self.sort_boxes = []
        for position, choice in enumerate(self.sort_order):
            ttk.Label(controls, text=f"{position + 1}순위").pack(side="left", padx=(0, 4))
            box = ttk.Combobox(controls, state="readonly", width=15, values=SORT_LABELS)
            box.current(choice)
            box.bind("<<ComboboxSelected>>", lambda _, index=position: self.select_sort(index))
            box.pack(side="left", padx=(0, 8))
            self.sort_boxes.append(box)
        filters_row = ttk.Frame(self)
        filters_row.pack(fill="x", pady=(0, 4))
        ttk.Checkbutton(filters_row, text="즐겨찾기만", style="Ocean.TCheckbutton",
                        variable=self.favorites_only, command=self.draw).pack(side="left", padx=(0, 12))
        self.combine_colors = preferences.checkbox("catalog.combine_colors", False)
        self.color_filter = ttk.Checkbutton(
            filters_row, text="색상 합쳐 보기", style="Ocean.TCheckbutton",
            variable=self.combine_colors, command=self.draw,
        )
        self.color_filter.pack(side="left", padx=(0, 12))
        self.combine_species = preferences.checkbox("catalog.combine_species", False)
        ttk.Checkbutton(filters_row, text="종 합쳐보기", style="Ocean.TCheckbutton",
                        variable=self.combine_species, command=self.select_species_view).pack(side="left")
        search = ttk.Frame(self)
        search.pack(fill="x", pady=(0, 6))
        ttk.Label(search, text="이름 검색", style="Section.TLabel").pack(side="left", padx=(0, 8))
        self.query = tk.StringVar()
        ttk.Entry(search, textvariable=self.query).pack(side="left", fill="x", expand=True)
        ttk.Button(search, text="지우기", command=lambda: self.query.set("")).pack(side="left", padx=(6, 0))
        self.query.trace_add("write", lambda *_: self.draw())
        self.summary = tk.StringVar(value="도감 데이터를 읽는 중…")
        ttk.Label(self, textvariable=self.summary).pack(anchor="w", pady=(0, 6))
        self.favorites_notice = ttk.Label(self, textvariable=self.favorites_status)
        self.grid_view = CardGrid(self, card_width=124, toggle_favorite=self.toggle_favorite)
        self.grid_view.pack(fill="both", expand=True)
        self.favorites_status.trace_add("write", self.show_favorites_status)
        self.show_favorites_status()
        self.select_species_view()
        self.after(1800, self.refresh_periodically)

    def show_favorites_status(self, *_):
        if self.favorites_status.get():
            self.favorites_notice.pack(before=self.grid_view, anchor="w", pady=(0, 6))
        else:
            self.favorites_notice.pack_forget()

    def toggle_favorite(self, index):
        if not 0 <= index < len(self.visible_variants):
            return
        self.toggle_variants(self.visible_variants[index])

    def favorites_for(self, game):
        return {game.canonical_variant(variant) for variant in self.favorites}

    def toggle_variants(self, variants, game=None):
        variants = set(variants)
        if not variants:
            return
        game = game or self.game
        favorites = self.favorites_for(game)
        marked = not favorites.intersection(variants)
        updated = favorites | variants if marked else favorites - variants
        self.favorites_pending = {game.canonical_variant(key): marked
                                  for key, marked in self.favorites_pending.items()}
        self.favorites_pending.update(dict.fromkeys(variants, marked))
        try:
            try:
                stored = read_favorites(self.favorites_path)
            except (FileNotFoundError, ValueError):
                try:
                    stored = read_favorites(self.favorites_backup)
                except (FileNotFoundError, ValueError):
                    stored = set()
            persisted = {game.canonical_variant(key) for key in stored}
            persisted.update(key for key, marked in self.favorites_pending.items() if marked)
            persisted.difference_update(key for key, marked in self.favorites_pending.items() if not marked)
            write_favorites(self.favorites_path, persisted)
        except OSError as error:
            logging.warning("Could not save favorites: %s", error)
            self.favorites_status.set("즐겨찾기를 저장하지 못했어요. 이번 실행에만 적용돼요.")
        else:
            updated = persisted
            self.favorites_pending.clear()
            self.favorites_status.set("")
            try:
                write_favorites(self.favorites_backup, updated)
            except OSError as error:
                logging.warning("Could not update favorites backup: %s", error)
        self.favorites = updated
        self.draw()

    def select_rarity(self, rarity):
        if rarity == self.rarity:
            return
        self.filters[self.rarity].configure(style="TButton")
        self.rarity = rarity
        self.filters[rarity].configure(style="Primary.TButton")
        self.preferences.set("catalog.rarity", rarity)
        self.draw()

    def select_sort(self, position):
        chosen = self.sort_boxes[position].current()
        previous = self.sort_order[position]
        for other, value in enumerate(self.sort_order):
            if other != position and value // 2 == chosen // 2:
                self.sort_order[other] = previous
                self.sort_boxes[other].current(previous)
                break
        self.sort_order[position] = chosen
        self.preferences.set("catalog.sort_order", self.sort_order.copy())
        self.draw()

    def refresh_periodically(self):
        self.refresh()
        self.after(1800, self.refresh_periodically)

    def refresh(self):
        if self.loading or not self.winfo_viewable():
            return
        install = Path(self.game_path.get())
        game = self.game if install == self.install else None
        self.loading = True
        Thread(target=self.read, args=(install, game, self.asset_revision), daemon=True).start()
        self.after(100, self.poll)

    def read(self, install, game, previous_revision):
        try:
            revision = fish_asset_revision(install)
            art = None
            if game is None or revision != previous_revision:
                game = GameData(install=install)
                art = catalog_art(install, game.variants)
                if revision != fish_asset_revision(install):
                    raise OSError("게임 파일이 갱신 중이에요.")
            try:
                state = game.state()
                discovered, totals = catalog_stock(state, game)
                capacity = catalog_capacity(self.favorites_path.with_name("status.json"), install)
                stock = discovered, totals, len(state["fishList"]), capacity
            except (OSError, ValueError, KeyError, TypeError):
                stock = None
            self.result.put((install, revision, game, art, stock, None))
        except Exception as error:
            self.result.put((install, None, None, None, None, str(error)))

    def poll(self):
        try:
            install, revision, game, art, stock, error = self.result.get_nowait()
        except Empty:
            self.after(100, self.poll)
            return
        self.loading = False
        if install != Path(self.game_path.get()):
            self.refresh()
            return
        if error is not None:
            if install != self.install or self.game is None:
                self.stock = self.view = None
                self.grid_view.set_cards([])
                self.summary.set(f"도감 데이터를 읽을 수 없습니다 · {error}")
            return
        self.install, self.game, self.asset_revision = install, game, revision
        if art is not None:
            self.images = {key: tk.PhotoImage(master=self, data=png) for key, png in art.items()}
            self.view = None
        self.stock_available = stock is not None
        self.stock = stock if self.stock_available else (set(), {}, 0, None)
        self.draw()

    def select_species_view(self):
        self.color_filter.state(["disabled"] if self.combine_species.get() else ["!disabled"])
        self.draw()

    def draw(self):
        if self.stock is None:
            return
        discovered, totals, owned_count, capacity = self.stock
        query = "".join(self.query.get().casefold().split())
        combine_species = self.combine_species.get()
        combine_colors = self.combine_colors.get()
        favorites_only = self.favorites_only.get()
        favorites = self.favorites_for(self.game)
        options = self.rarity, tuple(self.sort_order), favorites_only, combine_colors, combine_species, query
        view = options, self.stock, favorites, self.stock_available
        if view == self.view:
            return
        reset = self.view is None or options != self.view[0]
        self.view = view
        groups = {}
        for variant, (species, rarity, stars) in self.game.variants.items():
            if not 1 <= rarity < len(RARITIES) or (self.rarity is not None and rarity != self.rarity):
                continue
            name = self.game.names.get(species, species)
            if query not in "".join(name.casefold().split()):
                continue
            key = (name, rarity, species, None if combine_species else stars,
                   "" if combine_species or combine_colors else variant)
            groups.setdefault(key, []).append(variant)
        entries = sorted(groups)
        star_ranges = {}
        for entry, variants in groups.items():
            grades = [self.game.variants[variant][2] for variant in variants]
            star_ranges[entry] = min(grades), max(grades)
        for choice in reversed(self.sort_order):
            field, descending = divmod(choice, 2)
            if field == 2:
                entries.sort(key=lambda entry: star_ranges[entry][descending], reverse=bool(descending))
            else:
                entries.sort(key=lambda entry: entry[field], reverse=bool(descending))
        cards = []
        favorite_cards = []
        found_count = 0
        self.visible_variants = []
        for entry in entries:
            name, rarity, _, stars, _ = entry
            variants = groups[entry]
            favorite = any(variant in favorites for variant in variants)
            if favorites_only and not favorite:
                continue
            found = any(variant in discovered for variant in variants)
            counts = [totals.get(variant, (0, 0, 0)) for variant in variants]
            count, remaining, maximum = map(sum, zip(*counts))
            representative = min(variants, key=lambda variant: (
                variant not in totals, variant not in discovered, variant))
            if count:
                state, detail = "owned", f"보유 {count} · 교배 {remaining}/{maximum}"
            elif found:
                state, detail = "discovered", "발견 · 미보유"
            else:
                state, detail = "undiscovered", "미발견"
            if not self.stock_available:
                state, detail = False, "보유 정보 확인 불가"
            cards.append((name, rarity, stars, detail, self.images.get((representative, found)), state))
            self.visible_variants.append(tuple(variants))
            favorite_cards.append(favorite)
            found_count += found
        item = "물고기" if combine_species else "등급 조합" if combine_colors else "변종"
        summary = f"발견한 {item} {found_count}/{len(cards)}종"
        if not self.stock_available:
            summary = f"{item} {len(cards)}종 · 게임 저장 데이터를 읽을 수 없어요."
        if query and not cards:
            summary = "검색 조건에 맞는 물고기가 없어요."
        elif favorites_only and not cards:
            summary = "표시할 즐겨찾기가 없어요."
        if self.stock_available:
            limit = f"{capacity:,}" if capacity is not None else "—"
            summary += f" · 현재 보유 {owned_count:,} / {limit}마리"
        self.summary.set(summary)
        self.grid_view.set_cards(cards, reset, favorites=favorite_cards)
