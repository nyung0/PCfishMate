import json
import logging
import msvcrt
import tkinter as tk
from uuid import uuid4


def valid_interval(value):
    return type(value) is int and 1 <= value <= 3600


def valid_sort_order(value, max_choice=5):
    return (type(value) is list and len(value) == 3
            and all(type(choice) is int and 0 <= choice <= max_choice for choice in value)
            and len({choice // 2 for choice in value}) == 3)


def valid_breed_priorities(value):
    return (type(value) is list and len(value) in (3, 4)
            and all(type(choice) is int and 0 <= choice <= 6 for choice in value)
            and len({choice // 2 for choice in value}) == len(value))


class AppPreferences:
    def __init__(self, root, path):
        self.root = root
        self.path = path
        self.pending = {}
        self.save_job = None
        self.status = tk.StringVar(root)
        try:
            self.values = self.read_file()
        except (OSError, ValueError) as error:
            self.values = {}
            self.status.set("저장한 설정을 읽지 못했어요. 기본값을 사용해요.")
            logging.warning("Could not read app preferences: %s", error)

    def read_file(self):
        try:
            values = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        if not isinstance(values, dict):
            raise ValueError("Invalid app preferences format")
        return values

    def get(self, key, default, valid=None):
        value = self.values.get(key, default)
        if valid is not None:
            return value if valid(value) else default
        return value if type(value) is type(default) else default

    def checkbox(self, key, default):
        flag = tk.BooleanVar(self.root, value=self.get(key, default))
        flag.trace_add("write", lambda *_: self.set(key, flag.get()))
        return flag

    def set(self, key, value):
        self.values[key] = value
        self.pending[key] = value
        if self.save_job is None:
            self.save_job = self.root.after(300, self.flush)

    def flush(self, *, retry=True):
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
            self.save_job = None
        if not self.pending:
            return
        temporary = self.path.with_name(f".{self.path.stem}-{uuid4().hex}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Read and replace under one lock so separate app windows preserve each other's changes.
            with self.path.with_suffix(".lock").open("a+b") as lock:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                try:
                    current = self.read_file()
                except ValueError:
                    current = {}
                temporary.write_text(json.dumps(current | self.pending), encoding="utf-8")
                temporary.replace(self.path)
        except OSError as error:
            if not self.status.get().startswith("설정을 저장하지 못했어요."):
                logging.warning("Could not save app preferences: %s", error)
            self.status.set("설정을 저장하지 못했어요. 잠시 후 다시 시도해요.")
            if retry:
                self.save_job = self.root.after(1500, self.flush)
        else:
            self.pending.clear()
            self.status.set("")
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
