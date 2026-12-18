"""Regression checks using synthetic media and the deployed Flask routes."""

import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from server import app, lock


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = app.test_client()
        cls.temp = tempfile.TemporaryDirectory()
        cls.src = Path(cls.temp.name) / "in.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=s=320x180:r=24",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=420",
                "-t",
                "1",
                "-c:v",
                "libx264",
                "-threads",
                "1",
                "-c:a",
                "aac",
                str(cls.src),
            ],
            check=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_busy(self):
        with lock:
            self.assertFalse(self.client.get("/ready").json["available"])
        self.assertTrue(self.client.get("/ready").json["available"])

    def test_invalid_source(self):
        with self.client.post("/render", data={}) as response:
            self.assertEqual(response.status_code, 400)
        self.assertTrue(self.client.get("/ready").json["available"])

    def render(self, mode="original", **settings):
        with self.src.open("rb") as video, self.src.open("rb") as audio:
            data = dict(
                source=video,
                audio=audio,
                volume="80",
                ratio="16:9",
                resolution="480",
                duration=".8",
                audioMode=mode,
                **settings
            )
            with self.client.post("/render", data=data) as response:
                self.assertEqual(response.status_code, 200, response.json)
                self.assertEqual(response.data[4:8], b"ftyp")
                output = Path(self.temp.name) / "test.mp4"
                output.write_bytes(response.data)
        result = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "csv=p=0",
                str(output),
            ],
            text=True,
        )
        self.assertEqual(
            result.strip().splitlines(),
            ["h264"] if mode == "silent" else ["h264", "aac"],
        )
        subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"],
            check=True,
        )

    def test_all_controls(self):
        html = Path(__file__).with_name("index.html").read_text()

        def options(name):
            block = html.split('id="' + name + '"')[1].split("</select>")[0]
            return re.findall('option value="(.*?)"', block)

        effects = options("effect")
        transitions = options("transition")
        modes = ["original", "mix", "silent", "reference", "music"]
        for i in range(max(len(effects), len(transitions))):
            fx = effects[i % len(effects)]
            tr = transitions[i % len(transitions)]
            with self.subTest(fx=fx, tr=tr):
                self.render(
                    modes[i % len(modes)],
                    effect=fx,
                    transition=tr,
                    warm="16",
                    sharp="24",
                    trTime="130",
                    cuts="[0.5]",
                )

    def test_timeline(self):
        scenes = [
            dict(
                start=i / 4,
                end=(i + 1) / 4,
                fx=motion,
                light=5,
                color=-10,
                heat=8,
                bars=i == 0,
                vignette=i == 2,
                tr="dip" if i == 1 else "none",
            )
            for i, motion in enumerate(["pan", "shake", "slowzoom", "float"])
        ]
        self.render(scenes=json.dumps(scenes), trTime="100")
