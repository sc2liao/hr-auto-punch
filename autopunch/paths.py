"""Where the program keeps its files. Everything lives next to the program so it stays portable."""
import os
import re
import sys


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir() -> str:
    path = os.path.join(app_dir(), "data")
    os.makedirs(path, exist_ok=True)
    return path


def user_dir(username: str) -> str:
    safe = re.sub(r"[^\w.\-]", "_", username.strip()) or "user"
    path = os.path.join(data_dir(), "users", safe)
    os.makedirs(path, exist_ok=True)
    return path
