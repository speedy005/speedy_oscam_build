# Speedy OSCam Build Station

A web-based build management application integrated into OSCam Patch Manager.

It provides OSCam source management, build configuration, toolchain management and build monitoring.

## Features

- FastAPI-based web interface
- OSCam source catalog and source management
- Toolchain catalog with 101 configuration profiles
- Toolchain metadata validation and installation checks
- Secure toolchain download and archive extraction support
- Build monitoring and log handling
- Runtime data stored separately from the source repository
- Automated test suite

## Requirements

- Python 3.11 or newer (tested with Python 3.14)
- Linux environment (Ubuntu under WSL is supported)
- pip and Python virtual environment support

## Installation

The Build Station is installed together with OSCam Patch Manager.

The Patch Manager installer creates a shared `.venv` and installs dependencies from both:

- `requirements.txt`
- `oscam_build_station/requirements.txt`

For standalone development, enter this directory and create a virtual environment:

    cd oscam_build_station
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements-dev.txt

## Start the application

From this directory:

    python -m app

The protected launcher acquires exclusive runtime ownership before
initializing the build monitor. Do not start the API directly with
Uvicorn.

Writable runtime directories must remain inside OSCAM_DATA_DIR.
The standalone launcher uses localhost port 8765 and one worker.

Open the application at http://127.0.0.1:8765.

API documentation: http://127.0.0.1:8765/docs

## Run tests

    pytest -q

## Toolchain management

The 101 toolchain configuration profiles are stored in:

    app/resources/toolchains/

Toolchain downloads and installations are designed to be initiated explicitly by the user. Downloaded archives and installed compiler toolchains are runtime data and must not be committed to this repository.

The default runtime data directory is:

    ~/.local/share/speedy-oscam-build/

## Configuration

Runtime paths and application settings can be configured using environment variables, including:

- `OSCAM_DATA_DIR`
- `OSCAM_LOG_DIR`
- `OSCAM_ARTIFACT_DIR`
- `OSCAM_SOURCE_CONFIG_DIR`
- `OSCAM_API_HOST`
- `OSCAM_API_PORT`

## Licensing and provenance

Toolchain configuration files retain their original licensing and provenance information. See:

- `app/resources/TOOLCHAINS-LICENSE-GPL-3.0.txt`
- `app/resources/TOOLCHAINS-ORIGIN.txt`

## Security notes

- Toolchain configuration files are parsed as data and are not executed as shell scripts.
- Downloads are restricted to validated HTTPS sources.
- Archive extraction includes path and file-type checks.
- Runtime data, downloaded archives and installed toolchains are kept outside the source repository.
