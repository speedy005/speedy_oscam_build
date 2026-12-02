"""Validated original Nitro build option definitions."""

from copy import deepcopy
from dataclasses import dataclass

UPX_LEVELS = ('-1', '-2', '-3', '-4', '-5', '-6', '-7', '-8', '-9', '--best', '--brute', '--ultra-brute')
COMPILER_OPTIONS = ('-O0', '-O2', '-O3', '-Os')
DEFAULT_UPX_LEVEL = '--best'
DEFAULT_COMPILER = '-O2'
DEFAULT_MAX_CPUS = 16
_SCHEMA = {'schema_version': 1, 'upx': {'enabled_default': False, 'level_default': '--best', 'levels': ['-1', '-2', '-3', '-4', '-5', '-6', '-7', '-8', '-9', '--best', '--brute', '--ultra-brute']}, 'compiler': {'default': '-O2', 'options': ['-O0', '-O2', '-O3', '-Os']}, 'cpu': {'default': 16, 'minimum': 1, 'clamp_to_available': True}, 'general': {'DIRECTMENU': 0, 'NO_REPO_AUTOUPDATE': 0, 'SAVE_LISTSMARGO': 0, 'SPEEDY_UPDATE_CHECK': 0, 'SPEEDY_URL_CHECK': 3, 'INSTALL_NATIVE_LIBDVBCSA': 1, 'PATCH_WEBIF': 1, 'GIT_CLONE_DEPTH': 1, 'CREATE_BUILDCMD_FILE': 0, 'USE_VERBOSE': 0, 'USE_TARGZ': 0, 'delete_oscamdebugbinary': 1, 'POSTBUILD_QEMU_TEST': 0, 'POSTBUILD_QEMU_TIMEOUT': 5, 'POSTBUILD_QEMU_PARAM': '', 'POSTBUILD_QEMU_EXPECT': 'Server running'}, 'feature_groups': {'addons': ['WEBIF', 'WEBIF_LIVELOG', 'WEBIF_JQUERY', 'WITH_SSL', 'HAVE_DVBAPI', 'WITH_NEUTRINO', 'READ_SDT_CHARSETS', 'IRDETO_GUESSING', 'CS_ANTICASC', 'WITH_DEBUG', 'MODULE_MONITOR', 'WITH_LB', 'CS_CACHEEX', 'CS_CACHEEX_AIO', 'CW_CYCLE_CHECK', 'LCDSUPPORT', 'LEDSUPPORT', 'CLOCKFIX', 'IPV6SUPPORT'], 'protocols': ['MODULE_CAMD33', 'MODULE_CAMD35', 'MODULE_CAMD35_TCP', 'MODULE_NEWCAMD', 'MODULE_CCCAM', 'MODULE_CCCSHARE', 'MODULE_GBOX', 'MODULE_RADEGAST', 'MODULE_SCAM', 'MODULE_SERIAL', 'MODULE_CONSTCW', 'MODULE_PANDORA', 'MODULE_GHTTP'], 'readers': ['READER_NAGRA', 'READER_NAGRA_MERLIN', 'READER_IRDETO', 'READER_CONAX', 'READER_CRYPTOWORKS', 'READER_SECA', 'READER_VIACCESS', 'READER_VIDEOGUARD', 'READER_DRE', 'READER_TONGFANG', 'READER_BULCRYPT', 'READER_GRIFFIN', 'READER_DGCRYPT'], 'card_readers': ['CARDREADER_PHOENIX', 'CARDREADER_INTERNAL', 'CARDREADER_SC8IN1', 'CARDREADER_MP35', 'CARDREADER_SMARGO', 'CARDREADER_DB2COM', 'CARDREADER_STAPI', 'CARDREADER_STAPI5', 'CARDREADER_STINGER', 'CARDREADER_DRECAS']}}


def settings_schema():
    return deepcopy(_SCHEMA)


@dataclass(frozen=True)
class NitroBuildSettings:
    upx_enabled: bool = False
    upx_level: str = DEFAULT_UPX_LEVEL
    compiler_option: str = DEFAULT_COMPILER
    max_cpus: int = DEFAULT_MAX_CPUS

    def __post_init__(self):
        if type(self.upx_enabled) is not bool:
            raise ValueError("Invalid UPX enabled value")

        if self.upx_level not in UPX_LEVELS:
            raise ValueError("Invalid UPX compression level")

        if self.compiler_option not in COMPILER_OPTIONS:
            raise ValueError("Invalid compiler optimization")

        if type(self.max_cpus) is not int:
            raise ValueError("Invalid CPU count")

        if self.max_cpus < 1:
            raise ValueError("Invalid CPU count")

    def effective_cpus(self, available):
        if type(available) is not int or available < 1:
            raise ValueError("Invalid available CPU count")

        return min(self.max_cpus, available)

    def build_option_values(self, available):
        return {
            "compiler_option": self.compiler_option,
            "max_cpus": self.effective_cpus(available),
            "upx_enabled": self.upx_enabled,
            "upx_level": (
                self.upx_level if self.upx_enabled else None
            ),
        }


def validate_general_settings(values):
    if not isinstance(values, dict):
        raise ValueError("Settings must be an object")

    defaults = _SCHEMA["general"]

    if set(values) != set(defaults):
        raise ValueError("Invalid general settings keys")

    boolean_keys = {
        "DIRECTMENU",
        "NO_REPO_AUTOUPDATE",
        "SAVE_LISTSMARGO",
        "SPEEDY_UPDATE_CHECK",
        "INSTALL_NATIVE_LIBDVBCSA",
        "PATCH_WEBIF",
        "CREATE_BUILDCMD_FILE",
        "USE_VERBOSE",
        "USE_TARGZ",
        "delete_oscamdebugbinary",
        "POSTBUILD_QEMU_TEST",
    }

    result = {}

    for key, default in defaults.items():
        value = values[key]

        if type(value) is not type(default):
            raise ValueError("Invalid type: " + key)

        if key in boolean_keys and value not in (0, 1):
            raise ValueError("Invalid switch: " + key)

        if type(value) is int and value < 0:
            raise ValueError("Negative value: " + key)

        if key == "POSTBUILD_QEMU_TIMEOUT" and value < 1:
            raise ValueError("Invalid QEMU timeout")

        if type(value) is str:
            if len(value) > 4096:
                raise ValueError("Text too long: " + key)

            if any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError("Invalid control character")

        result[key] = value

    return result


def validate_feature_selection(values):
    if not isinstance(values, dict):
        raise ValueError("Features must be an object")

    groups = _SCHEMA["feature_groups"]

    if set(values) != set(groups):
        raise ValueError("Invalid feature groups")

    result = {}

    for group, allowed in groups.items():
        selected = values[group]

        if not isinstance(selected, list):
            raise ValueError("Invalid feature selection")

        if any(type(value) is not str for value in selected):
            raise ValueError("Invalid feature type")

        if len(selected) != len(set(selected)):
            raise ValueError("Duplicate feature")

        if any(value not in allowed for value in selected):
            raise ValueError("Unknown feature")

        result[group] = list(selected)

    return result
