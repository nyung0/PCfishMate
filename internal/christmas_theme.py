from io import BytesIO
import logging
from queue import Empty, Queue
import re
from threading import Thread
from time import monotonic
import tkinter as tk

from PIL import Image, ImageOps, ImageTk

from ocean_ui import OCEAN, WATER, game_tab_metrics
from pc_fish_data import fish_sprite_files, open_game_asset


DECORATIONS = {"Snow_0001", "Christmas_Ribbon_Upper_Left", "Christmas_Ribbon_Bottom_Right"}
SANTA_FRAME = re.compile(r"Santa_Rudolph_(\d+)")


def load_christmas_art(install):
    pictures = {}
    paths = sorted(fish_sprite_files(install), key=lambda path: path.name != "sharedassets1.assets")
    for path in paths:
        if not path.is_file():
            continue
        with open_game_asset(path) as assets:
            for obj in assets.objects:
                if obj.type.name != "Sprite":
                    continue
                name = obj.peek_name() or ""
                if name in pictures or (name not in DECORATIONS and not SANTA_FRAME.fullmatch(name)):
                    continue
                data = obj.read()
                sprite = data.image.convert("RGBA")
                if not sprite.getbbox():
                    continue
                if name == "Snow_0001":
                    offset = data.m_RD.textureRectOffset.x
                    left = round(data.m_Border.x - offset)
                    right = round(sprite.width - (data.m_Rect.width - data.m_Border.z - offset))
                    pictures["_snow_caps"] = (max(0, left), max(0, right))
                with BytesIO() as output:
                    sprite.save(output, format="PNG")
                    pictures[name] = output.getvalue()
        if DECORATIONS <= pictures.keys() and any(SANTA_FRAME.fullmatch(name) for name in pictures):
            break
    return pictures


def make_snow_strip(picture, width, caps):
    """Keep the two end caps once and tile only the snow's interior."""
    left, right = caps
    middle = picture.width - left - right
    if middle < 1 or width <= left + right:
        return picture.resize((max(1, width), picture.height), Image.Resampling.NEAREST)
    available = width - left - right
    repeats = max(1, round(available / middle))
    if repeats % 2 == 0:
        repeats += 1
    core = picture.crop((left, 0, picture.width - right, picture.height))
    tiles = Image.new("RGBA", (middle * repeats, picture.height))
    for index in range(repeats):
        # Mirroring adjacent tiles matches their edge pixels without blurring
        # the game's pixel art or repeating the sloping outer caps.
        tiles.paste(core if index % 2 == 0 else ImageOps.mirror(core), (index * middle, 0))
    result = Image.new("RGBA", (width, picture.height))
    result.paste(picture.crop((0, 0, left, picture.height)), (0, 0))
    result.paste(tiles.resize((available, picture.height), Image.Resampling.NEAREST), (left, 0))
    result.paste(picture.crop((picture.width - right, 0, picture.width, picture.height)), (width - right, 0))
    return result


class ChristmasTheme(tk.Canvas):
    def __init__(self, notebook, header, install):
        super().__init__(notebook, bg=OCEAN, highlightthickness=0, borderwidth=0, takefocus=False)
        self.notebook = notebook
        self.header = header
        self.artwork = Queue()
        self.frames = {}
        self.decorations = {}
        self.snow_source = None
        self.snow_caps = (0, 0)
        self.snow_strip = None
        self.snow_width = None
        self.header_canvas = None
        self.header_job = None
        self.corner_windows = []
        self.corner_job = None
        self.root = notebook.winfo_toplevel()
        self.root_bindings = []
        self.position = 0.0
        self.direction = 1
        self.last_step = monotonic()
        self.santa = None
        self.poll_job = None
        self.layout_job = None
        self.animation_job = None
        self.notebook_binding = notebook.bind("<Configure>", self.queue_layout, add="+")
        self.header_binding = None
        self.bind("<Destroy>", self.stop, add="+")

        def read():
            try:
                self.artwork.put(load_christmas_art(install))
            except Exception:
                logging.exception("Could not load Christmas artwork from the game")
                self.artwork.put({})

        Thread(target=read, daemon=True).start()
        self.poll_job = self.after(100, self.finish_loading)

    def finish_loading(self):
        self.poll_job = None
        try:
            pictures = self.artwork.get_nowait()
        except Empty:
            self.poll_job = self.after(100, self.finish_loading)
            return
        frame_names = sorted((name for name in pictures if SANTA_FRAME.fullmatch(name)),
                             key=lambda name: int(SANTA_FRAME.fullmatch(name)[1]))
        for name in DECORATIONS & pictures.keys():
            with Image.open(BytesIO(pictures[name])) as original:
                picture = original.convert("RGBA")
                if name == "Snow_0001":
                    bounds = picture.getbbox()
                    left, right = pictures.get("_snow_caps", (picture.width // 4, picture.width // 4))
                    self.snow_caps = (max(0, left - bounds[0]),
                                      max(0, right - (picture.width - bounds[2])))
                    picture = picture.crop(bounds)
                    self.snow_source = picture.copy()
                elif name == "Christmas_Ribbon_Upper_Left":
                    # Trim only the upper bend; retain the full width and bow.
                    picture = picture.crop((0, round(picture.height * 8 / 59), picture.width, picture.height))
                self.decorations[name] = ImageTk.PhotoImage(picture, master=self)
        for direction in (1, -1):
            frames = []
            for name in frame_names:
                with Image.open(BytesIO(pictures[name])) as original:
                    frame = original.convert("RGBA")
                frame = frame.crop((0, 0, frame.width, frame.getbbox()[3]))
                if direction < 0:
                    frame = ImageOps.mirror(frame)
                frames.append(ImageTk.PhotoImage(frame, master=self))
            self.frames[direction] = frames
        if self.decorations:
            self.header_canvas = tk.Canvas(self.header, bg=WATER, highlightthickness=0,
                                           borderwidth=0, takefocus=False)
            self.header_canvas.place(x=0, y=0, relwidth=1, relheight=1)
            self.header_canvas.tk.call("lower", self.header_canvas)
            self.header_binding = self.header.bind("<Configure>", self.queue_header_layout, add="+")
            self.decorate_header()
            self.create_corner_ribbons()
        if frame_names:
            self.santa = self.create_image(4, 0, image=self.frames[1][0], anchor="nw")
            self.queue_layout()
            self.animation_job = self.after(33, self.animate)

    def queue_header_layout(self, _event=None):
        if self.header_job is None:
            self.header_job = self.after(16, self.decorate_header)

    def decorate_header(self):
        self.header_job = None
        canvas = self.header_canvas
        if canvas is None:
            return
        width, height = self.header.winfo_width(), self.header.winfo_height()
        canvas.delete("decoration")
        if self.snow_source is not None:
            if self.snow_width != width:
                self.snow_strip = ImageTk.PhotoImage(
                    make_snow_strip(self.snow_source, max(1, width), self.snow_caps), master=self)
                self.snow_width = width
            canvas.create_image(0, height, image=self.snow_strip, anchor="sw", tags="decoration")

    def create_corner_ribbons(self):
        # Owned, transparent windows let the ribbons cover existing widgets
        # without a rectangular background, keyboard focus, or taskbar entry.
        transparent = "#ff00ff"
        try:
            for name in ("Christmas_Ribbon_Upper_Left", "Christmas_Ribbon_Bottom_Right"):
                picture = self.decorations.get(name)
                if picture is None:
                    continue
                window = tk.Toplevel(self.root, bg=transparent, takefocus=False)
                window.withdraw()
                self.corner_windows.append((window, picture, name))
                window.overrideredirect(True)
                window.attributes("-transparentcolor", transparent)
                window.attributes("-toolwindow", True)
                window.attributes("-disabled", True)
                window.transient(self.root)
                tk.Label(window, image=picture, bg=transparent, borderwidth=0,
                         highlightthickness=0, takefocus=False).pack()
        except tk.TclError:
            for window, _, _ in self.corner_windows:
                window.destroy()
            self.corner_windows.clear()
            logging.exception("Could not display Christmas corner ribbons")
            return
        for sequence in ("<Configure>", "<Map>", "<Unmap>", "<FocusIn>"):
            binding = self.root.bind(sequence, self.queue_corner_layout, add="+")
            self.root_bindings.append((sequence, binding))
        self.queue_corner_layout()

    def queue_corner_layout(self, event=None):
        if event is not None and event.widget is not self.root and event.type != tk.EventType.FocusIn:
            return
        if self.corner_job is None:
            self.corner_job = self.after(16, self.layout_corners)

    def layout_corners(self):
        self.corner_job = None
        visible = self.root.winfo_viewable() and self.root.state() != "iconic"
        x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
        width, height = self.root.winfo_width(), self.root.winfo_height()
        for window, picture, name in self.corner_windows:
            if not visible:
                window.withdraw()
                continue
            left, top = x, y
            if name.endswith("Bottom_Right"):
                left += width - picture.width()
                top += height - picture.height()
            if (window.winfo_rootx(), window.winfo_rooty(), window.winfo_width(), window.winfo_height()) != (
                    left, top, picture.width(), picture.height()):
                window.geometry(f"{picture.width()}x{picture.height()}+{left}+{top}")
            if window.state() != "normal":
                window.deiconify()
            if not window.winfo_ismapped() or not self.root.tk.getboolean(
                    self.root.tk.call("wm", "stackorder", window, "isabove", self.root)):
                window.lift(self.root)

    def queue_layout(self, _event=None):
        if self.santa is not None and self.layout_job is None:
            self.layout_job = self.after_idle(self.layout_strip)

    def layout_strip(self):
        self.layout_job = None
        width = self.notebook.winfo_width()
        bounds = game_tab_metrics(self.notebook)
        if not bounds:
            self.place_forget()
            return
        right = max(bound[1] for bound in bounds.values())
        height = max(bound[2] for bound in bounds.values()) - 2
        available = width - right - 12
        if available < self.frames[1][0].width() + 8:
            self.place_forget()
            return
        self.position = min(self.position, max(0, available - self.frames[1][0].width() - 8))
        selected = self.notebook.select()
        if selected:
            # The frame's first visible border pixels sit two pixels inside
            # its eight-pixel client inset. Align the sleigh with that line.
            height = max(height, self.notebook.nametowidget(selected).winfo_y() - 6)
        self.place(x=right + 6, y=0, width=available, height=max(1, height))
        self.draw_santa()

    def draw_santa(self):
        if self.santa is None:
            return
        frames = self.frames[self.direction]
        image = frames[int(monotonic() * 6) % len(frames)]
        self.coords(self.santa, round(self.position) + 4, max(0, self.winfo_height() - image.height()))
        self.itemconfigure(self.santa, image=image)

    def animate(self):
        self.animation_job = None
        now = monotonic()
        elapsed = min(now - self.last_step, 0.1)
        self.last_step = now
        visible = self.winfo_viewable()
        if visible:
            limit = max(0, self.winfo_width() - self.frames[1][0].width() - 8)
            self.position += self.direction * elapsed * 38
            if self.position >= limit:
                self.position, self.direction = limit, -1
            elif self.position <= 0:
                self.position, self.direction = 0, 1
            self.draw_santa()
        self.animation_job = self.after(33 if visible else 250, self.animate)

    def stop(self, event):
        if event.widget is not self:
            return
        for job in (self.poll_job, self.layout_job, self.animation_job, self.corner_job, self.header_job):
            if job is not None:
                self.after_cancel(job)
        if self.notebook.winfo_exists():
            self.notebook.unbind("<Configure>", self.notebook_binding)
        if self.header_binding and self.header.winfo_exists():
            self.header.unbind("<Configure>", self.header_binding)
        if self.header_canvas is not None and self.header_canvas.winfo_exists():
            self.header_canvas.destroy()
        if self.root.winfo_exists():
            for sequence, binding in self.root_bindings:
                self.root.unbind(sequence, binding)
        for window, _, _ in self.corner_windows:
            if window.winfo_exists():
                window.destroy()
