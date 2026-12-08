from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic, time_ns

from fish_color_assets import FishColorLibrary
from pc_fish_data import GameData


CHECKED_FILES = (
    "GameAssembly.dll",
    "PCFish_Data/il2cpp_data/Metadata/global-metadata.dat",
    "PCFish_Data/resources.assets",
    "PCFish_Data/sharedassets0.assets",
    "PCFish_Data/sharedassets0.assets.resS",
)


def check_game_assets(game):
    data = GameData(install=game)
    # Sample the textures with short reads so the check does not keep Steam files open.
    library = FishColorLibrary(game)
    library.image(next(iter(library.species.values()))[0].sprite_id)
    if data.recipes:
        targets = {(name, grade) for _, name, grade in data.recipes}
        sprite = next((variant.sprite_id for species, variants in library.species.items()
                       for variant in variants if (library.name(species), variant.grade) in targets), None)
        if sprite is None:
            raise ValueError("시즌합성 물고기 이미지를 찾지 못했어요.")
        library.image(sprite)


def current_loader_log(game, since):
    log = game / "BepInEx/LogOutput.log"
    try:
        with log.open("rb") as stream:
            if log.stat().st_mtime_ns <= since:
                return ""
            stream.seek(max(0, stream.seek(0, 2) - 65536))
            output = stream.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    # When the loader appends logs, ignore diagnostics from previous startups.
    return output.rsplit("[Message: Preloader] BepInEx ", 1)[-1]


def module_diagnostic(game, since):
    output = current_loader_log(game, since)
    if "Failed to generate Il2Cpp interop assemblies" in output:
        return "모듈 캐시 생성 실패"
    if "Unable to execute IL2CPP chainloader" in output or "Error loading [PC Fish Internal Breeding" in output:
        return "게임 모듈 로드 실패"
    for feature in ("합성", "수조 레벨업"):
        if f"{feature} 호환성 오류" in output:
            return f"{feature} 호환성 문제"
    return ""


def game_startup_message(game, since):
    log = current_loader_log(game, since)
    if "Chainloader startup complete" in log:
        return "게임 시작 중 · 모듈 연결 확인 중"
    if "Failed to generate Il2Cpp interop assemblies" in log or "Unable to execute IL2CPP chainloader" in log:
        return "게임 모듈을 불러오지 못했어요 · 로그 보기에서 확인해 주세요."
    if any(stage in log for stage in ("Extracting unity base libraries", "Running Cpp2IL",
                                      "Generating interop assemblies")):
        return "게임 시작 중 · 새 모듈 캐시 생성 중이에요. 첫 실행은 시간이 걸릴 수 있어요."
    return "Steam에서 게임을 시작하는 중…"


class GameUpdateCheck:
    def __init__(self, game, steam_state):
        self.game = Path(game)
        self.steam_state = steam_state
        self.build = None
        self.build_error = ""
        self.build_changed_at = 0
        self.launch_started_at = 0
        self.module_verified = False
        self.next_probe = 0
        self.generation = 0
        self.data_issue = None
        self.worker_running = False
        self.results = Queue()

    def retry(self):
        self.generation += 1
        self.next_probe = 0
        self.data_issue = None
        self.module_verified = False

    def begin_launch(self):
        self.launch_started_at = time_ns()
        self.module_verified = False

    def probe_build(self):
        try:
            build_id = self.steam_state(self.game).get("buildid", "")
            files = [self.game.joinpath(name).stat() for name in CHECKED_FILES]
            build = (build_id, tuple((file.st_mtime_ns, file.st_size) for file in files))
        except (OSError, ValueError) as error:
            self.build_error = f"게임 파일 확인 대기 · {error}"
            return
        self.build_error = ""
        if build != self.build:
            self.build = build
            self.build_changed_at = max(file.st_mtime_ns for file in files)
            self.generation += 1
            self.data_issue = None
            self.module_verified = False

    def start_asset_check(self):
        self.worker_running = True
        generation = self.generation

        def check():
            try:
                check_game_assets(self.game)
            except Exception as error:
                issue = " ".join(str(error).split())[:160] or type(error).__name__
            else:
                issue = ""
            self.results.put((generation, issue))

        Thread(target=check, daemon=True).start()

    def poll(self, module_status, status_written, *, connecting=False, launch_issue=""):
        now = monotonic()
        if now >= self.next_probe or not self.results.empty():
            self.next_probe = now + 5
            self.probe_build()
        try:
            generation, issue = self.results.get_nowait()
        except Empty:
            pass
        else:
            self.worker_running = False
            if generation == self.generation and not self.build_error:
                self.data_issue = issue
        if self.build_error:
            return self.build_error
        if not self.build:
            return "Steam 게임 빌드 확인 중…"
        if self.data_issue is None and not self.worker_running:
            self.start_asset_check()

        label = f"게임 빌드 {self.build[0]}" if self.build[0] else "게임 업데이트 점검"
        if self.data_issue is None:
            return f"{label} · 도감·시즌·색상 데이터 확인 중…"
        if self.data_issue:
            return f"{label} · 게임 데이터 확인 실패 · {self.data_issue}"

        since = max(self.build_changed_at, self.launch_started_at)
        if issue := module_diagnostic(self.game, since):
            return f"{label} · {issue} · 로그 보기에서 확인하세요."
        hearts = module_status.get("HeartCount")
        if status_written > since and type(hearts) is int and hearts >= 0:
            self.module_verified = True
        if self.module_verified:
            return f"{label} · 도감·시즌·색상 데이터 및 모듈 연결 확인"
        if launch_issue:
            return f"{label} · 데이터 확인 완료 · 모듈 연결을 확인하지 못했어요."
        if connecting:
            return f"{label} · 데이터 확인 완료 · 모듈 연결 확인 중…"
        return f"{label} · 데이터 확인 완료 · 게임 실행 후 모듈 연결 확인"
