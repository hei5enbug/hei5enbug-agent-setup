import json
from pathlib import Path


def service_port():
    config = json.loads(Path(__file__).with_name("config.json").read_text())
    return config.get("port", 9090)
