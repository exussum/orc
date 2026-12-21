import io
import subprocess
import tempfile
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageText

from orc.dal.audio import voice
from orc.dal.chromecast import check_length

ALERT_IMAGE_SIZE = (1280, 720)

_ALERT_MARGIN = 80
_ALERT_MIN_FONT_SIZE = 24
_ALERT_VIDEO_SECONDS = 300
_ALERT_LOOP_SECONDS = 20
_TTS_SAMPLE_RATE = 24000


def render_alert_video(text: str) -> bytes:
    check_length(text, "Alert")
    with tempfile.TemporaryDirectory() as d:
        png, wav, seg, mp4 = Path(d) / "a.png", Path(d) / "a.wav", Path(d) / "seg.mp4", Path(d) / "a.mp4"
        png.write_bytes(_render_alert_image(text))
        with wave.open(str(wav), "wb") as speech:
            voice().synthesize_wav(text, speech)
        audio = f"[1:a]aresample={_TTS_SAMPLE_RATE},apad=whole_dur={_ALERT_LOOP_SECONDS}[a]"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error"]
            + ["-loop", "1", "-i", str(png), "-i", str(wav)]
            + ["-filter_complex", audio, "-map", "0:v", "-map", "[a]"]
            + ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-r", "1"]
            + ["-c:a", "aac", "-b:a", "64k", "-t", str(_ALERT_LOOP_SECONDS), str(seg)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-stream_loop", "-1", "-i", str(seg)]
            + ["-c", "copy", "-t", str(_ALERT_VIDEO_SECONDS), "-movflags", "+faststart", str(mp4)],
            check=True,
        )
        return mp4.read_bytes()


def _render_alert_image(text: str) -> bytes:
    image = Image.new("RGB", ALERT_IMAGE_SIZE, color=(178, 24, 24))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=128)
    width, height = ALERT_IMAGE_SIZE[0] - 2 * _ALERT_MARGIN, ALERT_IMAGE_SIZE[1] - 2 * _ALERT_MARGIN
    wrapped = ImageText.Text(text, font=font)
    wrapped.wrap(width, height, scaling=("shrink", _ALERT_MIN_FONT_SIZE))
    draw.text((ALERT_IMAGE_SIZE[0] / 2, ALERT_IMAGE_SIZE[1] / 2), wrapped, fill="white", anchor="mm", align="center")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()
