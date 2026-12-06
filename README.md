![Speedy OSCam Build Station](speedy_oscam_build-banner.png)

# ⚡ Speedy OSCam Build Station

**COMPILE. OPTIMIZE. DEPLOY.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-blue)](https://www.python.org/) [![FastAPI](https://img.shields.io/badge/FastAPI-Web%20Interface-009688)](https://fastapi.tiangolo.com/) ![Profiles](https://img.shields.io/badge/Toolchain%20profiles-101-blueviolet) ![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20WSL-orange)

A web-based build management application integrated into OSCam Patch Manager. Manage OSCam sources, configure builds, manage toolchains and monitor build progress from a central web interface.

## 🚀 Features

- FastAPI-based web interface
- OSCam source catalog and source management
- Toolchain catalog with 101 configuration profiles
- Toolchain metadata validation and installation checks
- Secure toolchain download and archive extraction support
- Build monitoring and log handling
- Runtime data stored separately from the source repository
- Automated test suite

## 📋 Requirements

- Python 3.11 or newer (tested with Python 3.14)
- Linux environment (Ubuntu under WSL is supported)
- pip and Python virtual environment support

## 📦 Installation

The Build Station is installed together with OSCam Patch Manager.

The Patch Manager installer creates a shared `.venv` and installs dependencies from both:

- `requirements.txt`
- `oscam_build_station/requirements.txt`

For standalone development, enter the Build Station directory and create a virtual environment:

```bash
cd oscam_build_station
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

If you are already in the Build Station directory, skip the `cd` command.

## ▶️ Start the application

From the Build Station directory:

```bash
python -m app
```

The protected launcher acquires exclusive runtime ownership before initializing the build monitor. **Do not start the API directly with Uvicorn.**

Writable runtime directories must remain inside `OSCAM_DATA_DIR`. The standalone launcher uses localhost port 8765 and one worker.

- [Open Build Station](http://127.0.0.1:8765)
- [API documentation](http://127.0.0.1:8765/docs)

## 🧪 Run tests

```bash
pytest -q
```

## 🛠️ Toolchain management

The 101 toolchain configuration profiles are stored in:

```text
app/resources/toolchains/
```

Toolchain downloads and installations are designed to be initiated explicitly by the user. Downloaded archives and installed compiler toolchains are runtime data and must not be committed to this repository. The catalog contains configuration profiles, not 101 preinstalled compilers.

Default runtime data directory:

```text
~/.local/share/speedy-oscam-build/
```

## ⚙️ Configuration

Runtime paths and application settings can be configured using environment variables, including:

| Variable |
| --- |
| `OSCAM_DATA_DIR` |
| `OSCAM_LOG_DIR` |
| `OSCAM_ARTIFACT_DIR` |
| `OSCAM_SOURCE_CONFIG_DIR` |
| `OSCAM_API_HOST` |
| `OSCAM_API_PORT` |

## 🔒 Security notes

- Toolchain configuration files are parsed as data and are not executed as shell scripts.
- Downloads are restricted to validated HTTPS sources.
- Archive extraction includes path and file-type checks.
- Runtime data, downloaded archives and installed toolchains are kept outside the source repository.

## 📜 Licensing and provenance

Toolchain configuration files retain their original licensing and provenance information. See:

- `app/resources/TOOLCHAINS-LICENSE-GPL-3.0.txt`
- `app/resources/TOOLCHAINS-ORIGIN.txt`

---

**Speedy OSCam Build Station · speedy005**

[GitHub repository](https://github.com/speedy005/speedy_oscam_build)
