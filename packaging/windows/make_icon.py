"""Write the app icon (the tray ring, two-thirds full) to the path given, for the Windows build."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from subusage.tray import ico_file  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else "subusage.ico")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(ico_file(66, (76, 175, 80), sizes=(16, 24, 32, 48, 64, 128, 256)))
print(f"wrote {out}")
