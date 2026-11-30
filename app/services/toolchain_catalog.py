from pathlib import Path

from app.core.config import PROJECT_ROOT, TOOLCHAIN_DIR
from app.services.toolchain_config import parse_toolchain_config


CONFIG_DIR = PROJECT_ROOT / "app" / "resources" / "toolchains"
INSTALL_DIR = TOOLCHAIN_DIR


def _parse_extract_strip(config: dict[str, str], config_path: Path) -> int:
    value = config.get("_extract_strip", "0").strip()

    if value not in {"0", "1"}:
        raise ValueError(
            f"Ungültiger _extract_strip-Wert in {config_path}: {value!r}"
        )

    return int(value)


def list_toolchains() -> list[dict]:
    if not CONFIG_DIR.is_dir():
        raise FileNotFoundError(
            f"S3 toolchain configuration directory not found: {CONFIG_DIR}"
        )

    installed_names = (
        {
            path.name
            for path in INSTALL_DIR.iterdir()
            if path.is_dir() and not path.is_symlink()
        }
        if INSTALL_DIR.is_dir()
        else set()
    )

    toolchains = []

    for config_path in sorted(CONFIG_DIR.iterdir()):
        if not config_path.is_file():
            continue

        config = parse_toolchain_config(config_path)
        name = config.get("_toolchainname", config_path.name)

        toolchains.append({
            "id": name,
            "name": name,
            "description": config.get("_description", ""),
            "compiler": config.get("_compiler", ""),
            "sysroot": config.get("_sysroot", ""),
            "default_config_dir": config.get(
                "_oscamconfdir_default", ""
            ),
            "custom_config_dir": config.get(
                "_oscamconfdir_custom", ""
            ),
            "default_use": config.get("default_use", ""),
            "extra_use": config.get("extra_use", ""),
            "extra_cc": config.get("extra_cc", ""),
            "extra_ld": config.get("extra_ld", ""),
            "extra_c": config.get("extra_c", ""),
            "extract_strip": _parse_extract_strip(config, config_path),
            "info": config.get("_tc_info", ""),
            "installed": name in installed_names,
            "config": config,
        })

    return toolchains
