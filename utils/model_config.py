import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def model_config_path():
    name = os.environ.get(
        "RGKP_MODEL_CONFIG", "models.yaml"
    )

    if name not in ("models.yaml", "models_terra.yaml", "models_gpt54_local_frozen11.yaml"):
        raise ValueError(f"Unsupported model config: {name}")

    path = ROOT / "configs" / name

    if not path.is_file():
        raise FileNotFoundError(path)

    return path


def load_model_config():
    return yaml.safe_load(
        model_config_path().read_text()
    )


def get_target_config():
    return load_model_config()["models"]["target_agent"]
