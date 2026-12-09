import os
import subprocess
import sys


MAIN_MODEL = "sensenova-6.8-flash"
SUB_MODEL = "sensenova-6.8-flash-lite"


def sensenova_api_key() -> str:
    key = os.getenv("SENSENOVA_API_KEY", "").strip()
    if key:
        return key
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "handwrite-agent.sensenova",
             "-a", "SENSENOVA_API_KEY", "-w"],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return ""
