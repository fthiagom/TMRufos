import json
import subprocess
from dataclasses import dataclass
from typing import List


@dataclass
class UsbDevice:
    name: str
    path: str
    size_bytes: int
    size_human: str
    model: str
    vendor: str
    tran: str
    rm: bool
    mountpoints: List[str]

    def label(self) -> str:
        desc = f"{self.vendor} {self.model}".strip() or "Dispositivo USB"
        return f"{self.path} ({self.size_human}) - {desc}"


def _fmt_bytes(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} PB"


def list_usb_devices(include_fixed: bool = False) -> List[UsbDevice]:
    cmd = [
        "lsblk", "-J", "-b",
        "-o", "NAME,PATH,SIZE,MODEL,VENDOR,TRAN,RM,TYPE,MOUNTPOINTS",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    devices: List[UsbDevice] = []

    for dev in data.get("blockdevices", []):
        if dev.get("type") != "disk":
            continue

        tran = (dev.get("tran") or "").lower()
        rm = bool(dev.get("rm"))
        is_usb = tran == "usb"
        if not include_fixed and not (is_usb or rm):
            continue

        mounts: List[str] = []
        for m in (dev.get("mountpoints") or []):
            if m:
                mounts.append(m)
        for child in (dev.get("children") or []):
            for m in (child.get("mountpoints") or []):
                if m:
                    mounts.append(m)

        # Proteção contra exibir o disco do sistema
        if any(m in ("/", "/boot", "/boot/efi") for m in mounts):
            continue

        size_bytes = int(dev.get("size") or 0)
        devices.append(UsbDevice(
            name=dev.get("name") or "",
            path=dev.get("path") or f"/dev/{dev.get('name')}",
            size_bytes=size_bytes,
            size_human=_fmt_bytes(size_bytes),
            model=(dev.get("model") or "").strip(),
            vendor=(dev.get("vendor") or "").strip(),
            tran=tran,
            rm=rm,
            mountpoints=mounts,
        ))

    return devices