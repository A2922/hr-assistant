import os
import shutil
from pathlib import Path

if os.getenv("VERCEL"):
    root = Path(__file__).resolve().parent
    runtime_dir = Path("/tmp/hr-assistant")
    policy_dir = runtime_dir / "policies"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    if not policy_dir.exists():
        shutil.copytree(root / "data" / "policies", policy_dir)
    os.environ["HR_DATA_DIR"] = str(runtime_dir)
    os.environ["HR_POLICY_DIR"] = str(policy_dir)

from app.main import app
