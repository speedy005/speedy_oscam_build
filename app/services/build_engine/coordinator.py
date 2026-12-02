"""Coordinate build preflight and isolated workspace preparation."""

from app.services.build_engine.config_options import options_for_binary_name, parse_enabled_options
from app.services.build_engine.version_info import parse_oscam_revision
from app.services.build_engine.workspace_headers import read_workspace_header
from collections.abc import Sequence
from app.services.nitro_settings import NitroBuildSettings

from app.services.build_engine.monitor import BuildLogMonitor
from app.services.build_engine.runner import BuildRunner
from app.services.build_engine.preflight import (
    BuildPreflightResult,
    check_build_preflight,
)
from app.services.build_engine.workspace_manager import BuildWorkspaceManager
from app.services.build_engine.recipe import create_build_recipe, require_local_wiki, require_local_signing_certificates
from app.services.build_engine.publication import publish_successful_build
from app.services.build_engine.source_resolver import resolve_build_source
from app.services.build_engine.version_info import read_oscam_version
from app.services.build_engine.naming import generate_oscam_name


from app.services.build_engine.toolchain_guard import (
    protected_toolchain_build,
)


from .config_recovery_guard import (
    require_build_recovery_clear,
)

from .workspace_guard import (
    protected_workspace_build,
)


class BuildCoordinator:
    """Prepare existing build sessions without starting build processes."""

    def __init__(
        self, monitor: BuildLogMonitor, *,
        process_root=None, supervised=False
    ):
        if type(supervised) is not bool:
            raise TypeError("Invalid supervisor mode.")

        if supervised and process_root is None:
            raise ValueError(
                "Supervisor mode requires a protected runtime."
            )

        self.monitor = monitor
        self.workspaces = BuildWorkspaceManager(monitor)
        self.runner = (
            BuildRunner(
                monitor,
                process_root=process_root,
                supervised=True,
            )
            if supervised
            else BuildRunner(monitor)
            if process_root is None
            else BuildRunner(
                monitor, process_root=process_root
            )
        )

    def preflight(self, build_id: str) -> BuildPreflightResult:
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        return check_build_preflight(
            source_id=session.get("source_id"),
            toolchain_id=session.get("toolchain"),
        )

    def prepare(self, build_id: str, *, command_runner=None) -> dict:
        """Validate prerequisites, then prepare an isolated workspace."""
        self.monitor.get_session(build_id)
        require_build_recovery_clear(build_id)
        result = self.preflight(build_id)

        if not result.ready:
            raise ValueError(
                "Build preflight failed: " + "; ".join(result.errors)
            )

        try:
            return self.workspaces.prepare(
                build_id,
                **({"command_runner": command_runner}
                   if command_runner is not None else {}),
            )
        except Exception as exc:
            try:
                self.monitor.finish(
                    build_id,
                    success=False,
                    message=f"Workspace preparation failed: {exc}",
                )
            except Exception:
                # Preserve the original preparation error.
                pass
            raise

    def recipe(self, build_id: str, *, nitro_settings: NitroBuildSettings | None = None) -> list[str]:
        """Generate the build command without starting a process."""
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        options = (
            {"nitro_settings": nitro_settings}
            if nitro_settings is not None else {}
        )

        if session.get("workspace_path"):
            with self.workspaces.open_workspace(build_id) as fd:
                configuration = read_workspace_header(fd, "config.h")

            return create_build_recipe(
                session["toolchain"],
                configuration=configuration,
                **options,
            )

        return create_build_recipe(session["toolchain"], **options)

    @protected_toolchain_build
    @protected_workspace_build
    def execute_recipe(
        self,
        build_id: str,
        *,
        timeout_seconds: float | None = None,
        nitro_settings: NitroBuildSettings | None = None,
    ) -> dict:
        """Execute the session's generated recipe in its prepared workspace."""
        require_build_recovery_clear(build_id)
        result = self.preflight(build_id)

        if not result.ready:
            raise ValueError(
                "Build preflight failed: " + "; ".join(result.errors)
            )

        command = self.recipe(
            build_id,
            **({'nitro_settings': nitro_settings}
               if nitro_settings is not None else {}),
        )
        return self.execute(
            build_id,
            command,
            timeout_seconds=timeout_seconds,
        )

    @protected_toolchain_build
    @protected_workspace_build
    def execute(
        self,
        build_id: str,
        command: Sequence[str],
        *,
        timeout_seconds: float | None = None,
    ) -> dict:
        """Execute only after an isolated workspace has been assigned."""
        require_build_recovery_clear(build_id)
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        if not session.get("workspace_path"):
            raise ValueError("Build workspace has not been prepared.")

        from .branding_hook import (
            apply_prebuild_branding,
        )

        with self.workspaces.open_workspace(build_id) as fd:
            configuration = read_workspace_header(fd, "config.h")
            require_local_wiki(fd, configuration)
            require_local_signing_certificates(fd, configuration)

        apply_prebuild_branding(
            self,
            build_id,
            command,
        )

        return self.runner.run_managed(
            build_id,
            command,
            timeout_seconds=timeout_seconds,
        )

    def binary_name(self, build_id: str) -> str:
        """Derive the OSCam filename from verified workspace headers."""
        session = self.monitor.get_session(build_id)

        if session["status"] != "running":
            raise ValueError("Build session is not running.")

        source_id = session.get("source_id")
        if not source_id:
            raise ValueError("Für diesen Build ist keine OSCam-Quelle gewählt.")

        commit = session.get("source_commit")

        with self.workspaces.open_workspace(build_id) as workspace_fd:
            revision = parse_oscam_revision(
                read_workspace_header(workspace_fd, "globals.h")
            )
            enabled_options = parse_enabled_options(
                read_workspace_header(workspace_fd, "config.h")
            )

        if not revision:
            raise ValueError(
                "Die OSCam-Version konnte nicht aus globals.h gelesen werden."
            )

        return generate_oscam_name(
            repository="",
            revision=revision,
            commit=commit,
            toolchain=session["toolchain"],
            options=options_for_binary_name(enabled_options),
        )

    @protected_toolchain_build
    @protected_workspace_build
    def execute_and_publish(self, build_id: str, binary_name: str, *, timeout_seconds: float | None=None, qemu_diagnostics: bool=False, keep_debug: bool=False, keep_list_smargo: bool = False, archive_binary: bool=True, nitro_settings: NitroBuildSettings | None=None, qemu_options: dict | None=None, verbose: bool | None=None, buildcmd_enabled: bool | None=None) -> dict:
        """Run a named OSCam recipe and publish only after success."""
        if (
            buildcmd_enabled is not None
            and type(buildcmd_enabled) is not bool
        ):
            raise ValueError("Invalid build command setting.")

        if verbose is not None and type(verbose) is not bool:
            raise ValueError("Invalid verbose setting")
        if qemu_options is not None:
            from app.services.nitro_settings import (
                settings_schema,
                validate_general_settings,
            )

            if type(qemu_options) is not dict or set(qemu_options) != {
                "enabled", "timeout", "parameters", "expected_output",
            }:
                raise ValueError("Invalid QEMU options.")

            if type(qemu_options["enabled"]) is not bool:
                raise ValueError("Invalid QEMU enabled value.")

            general = settings_schema()["general"]
            general.update({
                "POSTBUILD_QEMU_TEST": int(qemu_options["enabled"]),
                "POSTBUILD_QEMU_TIMEOUT": qemu_options["timeout"],
                "POSTBUILD_QEMU_PARAM": qemu_options["parameters"],
                "POSTBUILD_QEMU_EXPECT": qemu_options["expected_output"],
            })
            validate_general_settings(general)

            qemu_options = dict(qemu_options)
            qemu_diagnostics = qemu_options["enabled"]
        if type(keep_debug) is not bool:
            raise ValueError('Ungültige Debug-Einstellung.')
        if type(archive_binary) is not bool:
            raise ValueError('Ungültige Archiv-Einstellung.')
        require_build_recovery_clear(build_id)
        result = self.preflight(build_id)
        if not result.ready:
            raise ValueError('Build preflight failed: ' + '; '.join(result.errors))
        with self.workspaces.open_workspace(build_id) as fd:
            configuration = read_workspace_header(fd, "config.h")

        command = create_build_recipe(
            self.monitor.get_session(build_id)["toolchain"],
            binary_name=binary_name,
            configuration=configuration,
            **({"verbose": verbose} if verbose is not None else {}),
            **({'nitro_settings': nitro_settings}
               if nitro_settings is not None else {}),
        )
        self.monitor.set_publication_status(build_id, 'pending')
        try:
            if buildcmd_enabled is not None:
                from .nitro_buildcmd_integration import (
                    apply_buildcmd_setting,
                )

                with self.runner._lock:
                    if self.runner._shutting_down:
                        raise ValueError(
                            "Build runner is shutting down."
                        )

                    apply_buildcmd_setting(
                        self,
                        build_id,
                        command,
                        enabled=buildcmd_enabled,
                    )

            completed = self.execute(build_id, command, timeout_seconds=timeout_seconds)
        except Exception:
            session = self.monitor.get_session(build_id)
            if session['status'] == 'running':
                self.monitor.finish(build_id, success=False, message='Build execution raised an exception.')
            elif session['status'] == 'success' and session['publication_status'] == 'pending':
                self.monitor.set_publication_status(build_id, 'failed')
            raise
        if completed['status'] != 'success':
            return self.monitor.get_session(build_id)
        try:
            identity_options = {}

            def publish_verified():
                return publish_successful_build(
                    self.monitor,
                    build_id,
                    binary_name,
                    keep_debug=keep_debug,
                    keep_list_smargo=keep_list_smargo,
                    archive_binary=archive_binary,
                    **identity_options,
                )

            if nitro_settings is not None and nitro_settings.upx_enabled:
                from .upx_validation import (
                    validate_compressed_artifact,
                )

                from .upx_supervision import (
                    UPXCleanupUnresolved,
                )

                self.runner.begin_upx_verification(build_id)

                try:
                    with self.workspaces.open_completed_workspace(build_id) as fd:
                        expected_identity = validate_compressed_artifact(
                            fd,
                            binary_name,
                            abort_requested=lambda: (
                                self.runner.upx_abort_requested(build_id)
                            ),
                            verification_runner=lambda command, **options: (
                                self.runner.run_persistent_upx_verification(
                                    build_id, command, **options
                                )
                            ),
                        )

                    identity_options["expected_identity"] = (
                        expected_identity
                    )

                    # Serialize the final cancellation decision and
                    # publication with runner shutdown and cancellation.
                    with self.runner._lock:
                        if self.runner.upx_abort_requested(build_id):
                            raise ValueError("UPX verification cancelled.")

                        published = publish_verified()

                except BaseException as exc:
                    if isinstance(exc, UPXCleanupUnresolved):
                        self.runner._remember_signal_failure(build_id, exc)
                    raise
                finally:
                    self.runner.finish_upx_verification(build_id)
            else:
                published = publish_verified()
        except Exception:
            self.monitor.set_publication_status(build_id, 'failed')
            raise
        from .library_packaging import package_published_build
        try:
            library_report = package_published_build(self.monitor, build_id, published)
        except Exception as exc:
            library_report = {'status': 'failed', 'error': str(exc)}
        published_session = self.monitor.set_publication_status(build_id, 'published', published_binary=published.name)
        if qemu_diagnostics:
            from datetime import datetime, timezone
            from app.services.build_engine.monitor import _atomic_json_write
            report_dir = self.monitor.log_dir / 'qemu_diagnostics'
            report_path = report_dir / f'{build_id}.json'
            report = {'build_id': build_id, 'binary_name': published.name, 'toolchain_id': published_session.get('toolchain'), 'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'error'}
            try:
                from app.services.build_engine import qemu_diagnostics as qemu_module
                result = qemu_module.plan_published_binary_qemu_test(
                    published_session['toolchain'],
                    published.name,
                    **(
                        qemu_options
                        if qemu_options is not None
                        else {"enabled": True}
                    ),
                )
                report['status'] = result['status']
                report['diagnostics'] = result
            except Exception as exc:
                report['error'] = str(exc)
            try:
                _atomic_json_write(report_path, report)
            except OSError:
                pass
        return {**published_session, 'library_packaging': library_report}
