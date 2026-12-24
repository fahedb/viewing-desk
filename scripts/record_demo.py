"""Record docs/demo.mp4 and the portfolio images. The video shows one thing at a time, in real time.

Start the app with a clean database first, then run this in a second terminal:

    uv run python scripts/demo.py --reset --live --seed-slots
    uv run python scripts/record_demo.py

Set DEMO_NOW, such as 2027-01-15T10:00:00+00:00, to record with a fixed date. It works in scripted mode too. The Live AI or Scripted demo label stays visible on every screen.
"""

import base64
import io
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SITE = "http://127.0.0.1:8010"
FPS = 20
FADE = 9  # frames
SIZE = (1920, 1080)
PAPER, INK, SOFT = "#efede6", "#26332e", "#64716b"
PHONE, DESK = (380, 760), (1200, 700)  # browser sizes
# Where each page sits in a layout: name, x, y, width, height.
LAYOUTS = {
    "ana": [("ana", 1090, 60, 480, 960)],
    "two": [("ana", 800, 108, 456, 912), ("rui", 1330, 108, 456, 912)],
    "desk": [("desk", 210, 160, 1500, 875)],
    "card": [],
}
TAP = """addEventListener('pointerdown', (e) => { const d = document.createElement('div');
Object.assign(d.style, {position:'fixed', left:e.clientX-20+'px', top:e.clientY-20+'px', width:'40px', height:'40px',
borderRadius:'50%', background:'rgba(38,51,46,.22)', zIndex:99, pointerEvents:'none'});
document.body.append(d); setTimeout(() => d.remove(), 420); }, true);"""


def font(size: int, name: str = "seguisb.ttf") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(f"C:/Windows/Fonts/{name}", size)


@dataclass
class Scene:
    layout: str
    title: str
    small: str = ""
    start: float = 0.0


class Stage:
    """Draws a scene: a calm background, one short title and the screens that matter."""

    def __init__(self, street: Image.Image):
        self.street = street.resize((1100, round(street.height * 1100 / street.width)), Image.Resampling.LANCZOS)
        self.masks: dict[tuple, Image.Image] = {}

    def background(self, scene: Scene) -> Image.Image:
        canvas = Image.new("RGB", SIZE, PAPER)
        shadow = Image.new("L", SIZE, 0)
        for _, x, y, w, h in LAYOUTS[scene.layout]:
            ImageDraw.Draw(shadow).rounded_rectangle((x, y + 14, x + w, y + h + 14), 40, fill=46)
        canvas.paste(INK, (0, 0), shadow.filter(ImageFilter.GaussianBlur(26)))
        draw = ImageDraw.Draw(canvas)
        if scene.layout == "card":
            canvas.paste(self.street, ((SIZE[0] - self.street.width) // 2, 300), self.street)
            draw.text((960, 660), scene.title, font=font(84), fill=INK, anchor="mm")
            draw.text((960, 760), scene.small, font=font(40, "segoeui.ttf"), fill=SOFT, anchor="mm")
        elif scene.layout == "desk":
            draw.text((960, 84), scene.title, font=font(58), fill=INK, anchor="mm")
        else:
            draw.multiline_text((120, 540), scene.title, font=font(68), fill=INK, anchor="lm", spacing=20)
        if scene.layout == "two":
            for name, x, _, w, _ in LAYOUTS["two"]:
                draw.text((x + w // 2, 66), name.title(), font=font(32), fill=SOFT, anchor="mm")
        return canvas

    def place(self, canvas: Image.Image, picture: bytes, box: tuple) -> None:
        _, x, y, w, h = box
        if (w, h) not in self.masks:
            big = Image.new("L", (w * 3, h * 3), 0)
            ImageDraw.Draw(big).rounded_rectangle((0, 0, w * 3, h * 3), 84, fill=255)
            self.masks[w, h] = big.resize((w, h), Image.Resampling.LANCZOS)
        screen = Image.open(io.BytesIO(picture)).convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
        canvas.paste(screen, (x, y), self.masks[w, h])

    def still(self, name: str, scene: Scene, pages: dict[str, Page]) -> None:
        canvas = self.background(scene)
        for box in LAYOUTS[scene.layout]:
            self.place(canvas, pages[box[0]].screenshot(), box)
        canvas.save(DOCS / f"{name}.png", optimize=True)


class Recorder:
    """Keeps every changed frame of each page with its time, and when each scene starts."""

    def __init__(self):
        self.frames: dict[str, list[tuple[float, bytes]]] = {"ana": [], "rui": [], "desk": []}
        self.scenes: list[Scene] = []
        self.sessions: list = []

    def watch(self, name: str, page: Page) -> None:
        session = page.context.new_cdp_session(page)

        def keep(event) -> None:
            self.frames[name].append((time.monotonic(), base64.b64decode(event["data"])))
            session.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})

        session.on("Page.screencastFrame", keep)
        session.send("Page.startScreencast", {"format": "jpeg", "quality": 95})
        self.sessions.append(session)  # keep it alive

    def scene(self, layout: str, title: str, small: str = "") -> Scene:
        self.scenes.append(Scene(layout, title, small, time.monotonic()))
        return self.scenes[-1]

    def save(self, path: Path, stage: Stage, ended: float) -> None:
        writer = subprocess.Popen(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", f"{SIZE[0]}x{SIZE[1]}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-crf", "19", "-preset", "fast",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)], stdin=subprocess.PIPE)
        started = self.scenes[0].start
        current, canvas, before, since, shown = None, None, None, 0, {}
        for n in range(int((ended - started) * FPS)):
            now = started + n / FPS
            scene = [s for s in self.scenes if s.start <= now][-1]
            if scene is not current:
                current, before, since, shown = scene, canvas, 0, {}
                canvas = stage.background(scene)
            for box in LAYOUTS[scene.layout]:
                past = [i for i, (t, _) in enumerate(self.frames[box[0]]) if t <= now]
                latest = past[-1] if past else 0
                if shown.get(box[0]) != latest:
                    shown[box[0]] = latest
                    stage.place(canvas, self.frames[box[0]][latest][1], box)
            since += 1
            picture = Image.blend(before, canvas, since / FADE) if before and since < FADE else canvas
            writer.stdin.write(picture.tobytes())
        writer.stdin.close()
        if writer.wait():
            raise SystemExit("The video could not be written.")


def write(page: Page, words: str) -> None:
    page.locator("#message").press_sequentially(words, delay=24)
    page.wait_for_timeout(350)
    page.keyboard.press("Enter")


def ask_for_homes(page: Page) -> None:
    write(page, "I want a two-bedroom apartment in Lisbon for up to €400,000. I need a lift.")


def ask_for_times(page: Page) -> None:
    write(page, "The second one. Can I see it tomorrow morning?")


def give_contact(page: Page, name: str) -> None:
    page.locator("#first_name").press_sequentially(name, delay=50)
    page.locator("#email").press_sequentially(f"{name.lower()}@example.com", delay=24)
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Continue").click()
    page.get_by_role("button", name="Confirm viewing").wait_for()


def main() -> None:
    password = (ROOT / ".dev" / "broker-password.txt").read_text(encoding="utf-8").strip()
    recorder = Recorder()
    with sync_playwright() as playwright:
        # The flag makes the recorded frames twice as sharp as the page size.
        browser = playwright.chromium.launch(channel="chrome", args=["--force-device-scale-factor=2"])
        pages = {}
        for name, (width, height) in (("ana", PHONE), ("rui", PHONE), ("desk", DESK)):
            context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=2)
            context.add_init_script(TAP)
            pages[name] = context.new_page()
            pages[name].set_default_timeout(45_000)
        ana, rui, desk = pages.values()
        wait = ana.wait_for_timeout

        # Before the recording: the broker signs in and Rui reaches the summary for the same time.
        large = browser.new_page(viewport={"width": 900, "height": 800}, device_scale_factor=2)
        large.goto(SITE)
        large.evaluate("document.documentElement.style.background = 'transparent'")
        stage = Stage(Image.open(io.BytesIO(large.locator(".chat .street").screenshot(omit_background=True))).convert("RGBA"))
        large.close()
        desk.goto(f"{SITE}/desk")
        desk.fill("#email", "broker@viewingdesk.example")
        desk.fill("#password", password)
        desk.keyboard.press("Enter")
        desk.locator("#queue").wait_for()
        rui.goto(SITE)
        ask_for_homes(rui)
        rui.locator(".home").nth(1).wait_for()
        ask_for_times(rui)
        rui.get_by_role("button", name="10:00").click()
        give_contact(rui, "Rui")
        ana.goto(SITE)
        for name, page in pages.items():
            recorder.watch(name, page)
        wait(700)

        recorder.scene("card", "Viewing Desk", "An AI agent that books property viewings")
        wait(3000)
        recorder.scene("ana", "The buyer says\nwhat they need")
        wait(1300)
        ask_for_homes(ana)
        ana.locator(".home").nth(1).wait_for()
        scene = recorder.scene("ana", "The agent finds\nhomes that fit")
        wait(1500)
        stage.still("homes", scene, pages)
        wait(1800)
        recorder.scene("ana", "It offers\nopen times")
        ask_for_times(ana)
        ana.locator("button.time").nth(1).wait_for()
        wait(2000)
        ana.get_by_role("button", name="10:00").click()
        ana.locator("#first_name").wait_for()
        wait(500)
        give_contact(ana, "Ana")
        scene = recorder.scene("ana", "Only the buyer\ncan confirm")
        wait(1200)
        stage.still("confirm", scene, pages)
        wait(1600)
        recorder.scene("two", "Two buyers,\none time")
        wait(1800)
        rui.get_by_role("button", name="Confirm viewing").click()
        rui.locator(".receipt").wait_for()
        wait(2000)
        ana.get_by_role("button", name="Confirm viewing").click()
        ana.get_by_text("That time was just taken").wait_for()
        recorder.scene("two", "No double\nbooking")
        wait(1500)
        stage.still("demo", Scene("two", "An AI agent\nthat books\nproperty viewings"), pages)
        wait(2000)
        recorder.scene("ana", "Another time,\nand it's booked")
        wait(900)
        ana.get_by_role("button", name="11:30").click()
        ana.get_by_role("button", name="Confirm viewing").wait_for()
        wait(1000)
        ana.get_by_role("button", name="Confirm viewing").click()
        ana.locator(".receipt").wait_for()
        wait(2600)
        recorder.scene("ana", "Need a person?\nJust ask")
        write(ana, "I'd like to negotiate the deposit with a person.")
        ana.locator(".kind-handoff").wait_for()
        desk.locator(".needs-you").click()
        desk.locator("#reply-text").wait_for()
        recorder.watch("desk", desk)
        wait(1800)
        recorder.scene("desk", "The broker takes over")
        wait(2200)
        desk.locator("#reply-text").press_sequentially("Hi Ana, let's go over the deposit when we meet at 11:30.", delay=24)
        stage.still("broker", Scene("desk", "The broker takes over with the full picture"), pages)
        wait(500)
        desk.get_by_role("button", name="Send reply").click()
        desk.locator(".from-broker").wait_for()
        wait(900)
        recorder.scene("ana", "One conversation,\nfrom start to finish")
        ana.locator(".from-broker").wait_for()
        wait(2800)
        recorder.scene("card", "Viewing Desk", "Personal project. Homes and people are invented.")
        wait(3000)
        ended = time.monotonic()
        desk.get_by_role("tab", name="Activity").click()
        wait(500)
        stage.still("activity", Scene("desk", "Every step the agent took"), pages)
        for session in recorder.sessions:
            session.send("Page.stopScreencast")
        wait(300)
        browser.close()
    recorder.save(DOCS / "demo.mp4", stage, ended)
    started = recorder.scenes[0].start
    print(f"Saved docs/demo.mp4, {ended - started:.0f} seconds.")
    for scene in recorder.scenes:
        print(f"{scene.start - started:5.1f}  {scene.title}".replace("\n", " "))


if __name__ == "__main__":
    sys.exit(main())
