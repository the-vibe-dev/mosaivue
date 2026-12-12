"""Optional X11 output management for dedicated kiosks."""
import os
import re
import subprocess
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..constants import CONFIG_DIR


class Outputs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    primary: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    mirrors: list[str] = Field(default_factory=list, max_length=7)
    mode: str = Field(pattern=r"^[1-9][0-9]{2,4}x[1-9][0-9]{2,4}$")
    refresh: float | None = Field(default=None, ge=1, le=240)
    rotation: Literal[0, 90, 180, 270] = 0
    prevent_blanking: bool = True

    @model_validator(mode="after")
    def validate_mirrors(self):
        if len(set([self.primary, *self.mirrors])) != len(self.mirrors) + 1:
            raise ValueError("Duplicate display connector")
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) for name in self.mirrors):
            raise ValueError("Invalid mirror name")
        return self

    def command(self, query: str) -> list[str]:
        connected = set(re.findall(r"^(\S+) connected\b", query, re.MULTILINE))
        if self.primary not in connected:
            raise ValueError("Configured primary display is disconnected")
        args = ["xrandr"]
        for name in [self.primary, *self.mirrors]:
            if name not in connected:
                continue
            args.extend(["--output", name, "--mode", self.mode, "--rotate",
                         {0: "normal", 90: "left", 180: "inverted", 270: "right"}[self.rotation]])
            if self.refresh:
                args.extend(["--rate", str(self.refresh)])
            args.extend(["--primary", "--pos", "0x0"] if name == self.primary else ["--same-as", self.primary])
        return args

    def apply(self) -> tuple[int, int]:
        query = subprocess.check_output(["xrandr", "--query"], timeout=5, text=True)
        command = self.command(query)
        subprocess.run([*command, "--dryrun"], timeout=5, check=True)
        subprocess.run(command, timeout=10, check=True)
        if self.prevent_blanking:
            subprocess.run(["xset", "s", "off", "-dpms", "s", "noblank"], timeout=5, check=False)
        w, h = map(int, self.mode.split("x"))
        return (h, w) if self.rotation in {90, 270} else (w, h)


def configured() -> Outputs | None:
    instance = os.getenv("MOSAIVUE_OUTPUT_INSTANCE")
    if instance and not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", instance):
        raise ValueError("Invalid output instance name")
    path = CONFIG_DIR / (f"output-{instance}.json" if instance else "outputs.json")
    if not path.exists() or not os.environ.get("DISPLAY"):
        return None
    return Outputs.model_validate_json(path.read_text())
