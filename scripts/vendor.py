"""把 requirements.txt 里的依赖下载并解包到 vendor/，实现「拷走项目即可跑」。

为什么要这么做：venv 里记的是绝对路径，搬到别的机器就废；而把一个平台的
二进制 wheel 塞给另一个平台也不行。所以按「平台 + CPython 小版本」分目录：

    vendor/win-cp313/      Windows x64 + CPython 3.13
    vendor/linux-cp313/    Linux x86_64(glibc) + CPython 3.13

启动脚本按当前系统挑一个目录塞进 PYTHONPATH，目标机不需要 pip install。

用法：
    python scripts/vendor.py                       # 只做当前平台
    python scripts/vendor.py --platform all        # Windows 上两条都抓（Linux 包靠 --platform 交叉下载）
    python scripts/vendor.py --platform linux-x86_64 --python 311
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQ = ROOT / "requirements.txt"
VENDOR = ROOT / "vendor"

# 目标平台的 pip --platform 取值
PLATFORMS = {
    "win-amd64": ["win_amd64"],
    "linux-x86_64": ["manylinux2014_x86_64", "manylinux_2_17_x86_64", "manylinux1_x86_64"],
    "linux-aarch64": ["manylinux2014_aarch64", "manylinux_2_17_aarch64"],
    "macos-arm64": ["macosx_11_0_arm64", "macosx_12_0_arm64"],
}


def current_platform() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "win-amd64" if machine in {"amd64", "x86_64"} else "win-arm64"
    if system == "darwin":
        return "macos-arm64" if machine in {"arm64", "aarch64"} else "macos-x86_64"
    if machine in {"aarch64", "arm64"}:
        return "linux-aarch64"
    return "linux-x86_64"


def tag(plat: str, pyver: str) -> str:
    short = "win" if plat.startswith("win") else ("macos" if plat.startswith("macos") else "linux")
    arch = plat.split("-", 1)[1].replace("x86_64", "x64").replace("amd64", "x64")
    return f"{short}-cp{pyver}-{arch}"


def download(plat: str, pyver: str, dest_tmp: Path) -> None:
    if plat not in PLATFORMS:
        raise SystemExit(f"不支持的平台 {plat}，可选：{', '.join(PLATFORMS)}")
    if pyver < "311":
        raise SystemExit("本项目要求 Python >= 3.11")
    cmd = [
        sys.executable, "-m", "pip", "download",
        "-r", str(REQ),
        "--dest", str(dest_tmp),
        "--only-binary=:all:",
        "--implementation", "cp",
        "--python-version", pyver,
        "--abi", f"cp{pyver}",
        "--no-cache-dir",
    ]
    for p in PLATFORMS[plat]:
        cmd += ["--platform", p]
    print("  pip download ->", " ".join(cmd[3:]))
    subprocess.run(cmd, check=True)


def unpack(wheels: list[Path], dest: Path) -> int:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    count = 0
    for whl in wheels:
        if whl.suffix != ".whl":
            raise SystemExit(f"{whl.name} 不是 wheel（说明该包在该平台没有预编译包），换平台或加 --only-binary 目标")
        with zipfile.ZipFile(whl) as z:
            z.extractall(dest)
        count += 1
    return count


def main() -> int:
    ap = argparse.ArgumentParser(description="把依赖打进 vendor/")
    ap.add_argument("--platform", default="current",
                    help="current / all / win-amd64 / linux-x86_64 / linux-aarch64 / macos-arm64")
    ap.add_argument("--python", default=f"{sys.version_info.major}{sys.version_info.minor}",
                    help="目标 CPython 小版本，如 313（默认当前解释器）")
    args = ap.parse_args()

    plat_arg = args.platform.strip().lower()
    if plat_arg == "current":
        plats = [current_platform()]
    elif plat_arg == "all":
        plats = ["win-amd64", "linux-x86_64"]
    else:
        plats = [p.strip() for p in plat_arg.split(",") if p.strip()]

    pyver = args.python
    print(f"依赖清单 {REQ}")
    print(f"目标 CPython 3.{pyver[1:]}  平台 {', '.join(plats)}")

    for plat in plats:
        dest = VENDOR / tag(plat, pyver)
        print(f"\n==> {plat} -> {dest.relative_to(ROOT)}")
        tmp = Path(tempfile.mkdtemp(prefix="nv-whl-"))
        try:
            download(plat, pyver, tmp)
            wheels = sorted(tmp.glob("*.whl"))
            if not wheels:
                raise SystemExit("没下到 wheel，检查网络或 pip 源")
            n = unpack(wheels, dest)
            size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) / 1024 / 1024
            print(f"    解包 {n} 个 wheel，{size:.1f} MB")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    print("\n完成。启动用 start.bat / start.sh，或手动：")
    print(f"  PYTHONPATH={os.pathsep.join(['src', 'vendor/<平台>'])}  python -m nginxview.main --port 8000")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
