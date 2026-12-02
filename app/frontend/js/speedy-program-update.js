(() => {
    "use strict";

    const STATUS_URL = "/api/speedy-update/status";
    const POLL_INTERVAL = 1000;
    const MAX_POLLS = 30;
    const REQUEST_TIMEOUT = 5000;

    const messages = Object.freeze({
        not_checked: "Update check has not started.",
        checking: "Checking program release availability...",
        disabled: "Automatic program update check is disabled.",
        update_available: "A newer program release is available.",
        older_release: "The published release is older than the installed version.",
        commit_unverified: "Version matches; release commit is unverified.",
        release_conflict: "Release identity conflict. Verification required.",
        up_to_date: "Reported release version is current.",
        check_failed: "Program update check failed.",
        timed_out: "Program update check timed out.",
        cancelled: "Program update check was cancelled.",
        settings_error: "Update check settings could not be loaded.",
        runtime_unavailable: "Managed runtime is unavailable.",
        recovery_required: "Process recovery is required."
    });

    let generation = 0;
    let timer = null;
    let controller = null;
    let stopped = false;

    function element(id) {
        return document.getElementById(id);
    }

    function setText(id, value) {
        const target = element(id);
        if (target) target.textContent = value;
    }

    function versionText(value) {
        if (
            typeof value !== "string" ||
            !value.length ||
            value.length > 128 ||
            /[\x00-\x1f\x7f]/.test(value)
        ) {
            return "Unknown";
        }

        return value;
    }

    function validStatus(data) {
        return Boolean(
            data &&
            typeof data === "object" &&
            !Array.isArray(data) &&
            data.service === "Speedy Update" &&
            typeof data.status === "string" &&
            Object.prototype.hasOwnProperty.call(
                messages,
                data.status
            ) &&
            typeof data.update_available === "boolean" &&
            data.update_available ===
                (data.status === "update_available") &&
            data.metadata_authenticated === false &&
            data.installation_authorized === false &&
            data.read_only === true
        );
    }

    function render(data) {
        if (!validStatus(data)) {
            throw new Error("Invalid informational update status");
        }

        setText(
            "speedy-program-update-status",
            messages[data.status]
        );

        setText(
            "speedy-program-installed-version",
            versionText(data.installed_version)
        );

        setText(
            "speedy-program-published-version",
            versionText(data.published_version)
        );
    }

    function renderUnavailable() {
        setText(
            "speedy-program-update-status",
            "Program update status unavailable."
        );

        setText(
            "speedy-program-installed-version",
            "Unknown"
        );

        setText(
            "speedy-program-published-version",
            "Unknown"
        );
    }

    function clearPending() {
        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
        }

        if (controller !== null) {
            controller.abort();
            controller = null;
        }
    }

    async function refresh(currentGeneration, remaining) {
        if (
            stopped ||
            currentGeneration !== generation
        ) return;

        const request = new AbortController();
        controller = request;

        const timeout = setTimeout(
            () => request.abort(),
            REQUEST_TIMEOUT
        );

        try {
            const response = await fetch(STATUS_URL, {
                method: "GET",
                cache: "no-store",
                credentials: "same-origin",
                redirect: "error",
                signal: request.signal,
                headers: {
                    "Accept": "application/json"
                }
            });

            if (!response.ok) {
                throw new Error("Status request failed");
            }

            const data = await response.json();

            if (
                stopped ||
                currentGeneration !== generation
            ) return;

            render(data);

            if (
                data.status === "checking" ||
                data.status === "not_checked"
            ) {
                if (remaining > 0) {
                    timer = setTimeout(() => {
                        timer = null;
                        refresh(
                            currentGeneration,
                            remaining - 1
                        );
                    }, POLL_INTERVAL);
                } else {
                    setText(
                        "speedy-program-update-status",
                        "Status polling ended. Refresh Status to read again."
                    );
                }
            }

        } catch (error) {
            if (
                !stopped &&
                currentGeneration === generation
            ) {
                renderUnavailable();
            }
        } finally {
            clearTimeout(timeout);

            if (controller === request) {
                controller = null;
            }
        }
    }

    function restart() {
        if (stopped) return;

        const currentGeneration = ++generation;

        clearPending();

        refresh(currentGeneration, MAX_POLLS);
    }

    function initialize() {
        const panel = element(
            "speedy-program-update-panel"
        );

        const button = element(
            "speedy-program-update-refresh"
        );

        if (!panel || !button) return;
        if (panel.dataset.initialized === "true") return;

        panel.dataset.initialized = "true";

        button.addEventListener("click", restart);

        window.addEventListener("pagehide", () => {
            stopped = true;
            ++generation;
            clearPending();
        });

        window.addEventListener("pageshow", event => {
            if (event.persisted) {
                stopped = false;
                restart();
            }
        });

        restart();
    }

    if (document.readyState === "loading") {
        document.addEventListener(
            "DOMContentLoaded",
            initialize,
            { once: true }
        );
    } else {
        initialize();
    }
})();
