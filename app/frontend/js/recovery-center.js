
(() => {
    "use strict";

    const endpoint = "/api/recovery/status";
    const interval = 5000;
    const timeout = 8000;

    let visible = false;
    let timer = null;
    let request = null;
    let generation = 0;
    let initialized = false;

    const states = Object.freeze({
        ready: [
            "System ready",
            "No outstanding recovery indications."
        ],
        busy: [
            "Runtime busy",
            "Protected tasks or process archival are active."
        ],
        recovery_required: [
            "Recovery required",
            "Inspect the runtime before attempting another build."
        ],
        shutting_down: [
            "Runtime shutting down",
            "New work is no longer accepted."
        ]
    });

    const journals = Object.freeze({
        no_evidence: "No outstanding evidence",
        children_reaped: "Direct children collected",
        unresolved: "Outstanding process evidence",
        invalid_evidence: "Invalid evidence",
        inspection_incomplete: "Inspection incomplete",
        inspection_unavailable: "Inspection unavailable"
    });

    const fields = {
        reserved: data => data.tasks.reserved,
        active: data => data.tasks.active,
        processes: data => data.tasks.processes,
        "pending-archive": data => data.tasks.pending_archive,
        "journal-entries": data => data.journal.entries,
        "invalid-entries": data => data.journal.invalid_entries,
        failures: data => data.supervision.unresolved_failures
    };

    function element(id) {
        return document.getElementById("rc-" + id);
    }

    function text(id, value) {
        element(id).textContent = String(value);
    }

    function validCount(value) {
        return Number.isSafeInteger(value) && value >= 0;
    }

    function validate(data) {
        if (!data || data.version !== 1 ||
            !Object.hasOwn(states, data.status) ||
            data.read_only !== true ||
            data.recovery_allowed !== false ||
            typeof data.recovery_required !== "boolean" ||
            typeof data.accepting_tasks !== "boolean" ||
            typeof data.build_available !== "boolean" ||
            data.recovery_required !==
                (data.status === "recovery_required") ||
            data.build_available !== (data.status === "ready") ||
            !data.tasks || !data.journal || !data.supervision ||
            !Object.hasOwn(journals, data.journal.status)) {
            throw new Error("Invalid diagnostic response.");
        }

        for (const read of Object.values(fields)) {
            if (!validCount(read(data))) {
                throw new Error("Invalid diagnostic count.");
            }
        }

        return data;
    }

    function unavailable(message) {
        element("status").dataset.status = "unavailable";
        text("title", "Status unavailable");
        text("message", message);

        for (const key of Object.keys(fields)) {
            text(key, "—");
        }

        text("journal-status", "Unknown");
        text("admission", "Unknown");
        text("build-available", "Unknown");
        text("updated", "No current diagnostic snapshot");
    }

    function render(data) {
        const [title, message] = states[data.status];

        element("status").dataset.status = data.status;
        text("title", title);
        text("message", message);

        for (const [key, read] of Object.entries(fields)) {
            text(key, read(data));
        }

        text("journal-status", journals[data.journal.status]);
        text("admission", data.accepting_tasks ? "Open" : "Closed");
        text("build-available", data.build_available ? "Yes" : "No");
        text("updated", "Updated: " + new Date().toLocaleTimeString());
    }

    function stop() {
        generation += 1;

        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
        }

        if (request !== null) {
            request.abort();
            request = null;
        }
    }

    async function refresh() {
        if (!visible || document.hidden || request !== null) {
            return;
        }

        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
        }

        const current = generation;
        const controller = new AbortController();

        request = controller;
        element("refresh").disabled = true;

        const deadline = setTimeout(
            () => controller.abort(), timeout
        );

        try {
            const response = await fetch(endpoint, {
                method: "GET",
                cache: "no-store",
                credentials: "same-origin",
                redirect: "error",
                signal: controller.signal
            });

            if (!response.ok) {
                throw new Error("Diagnostics unavailable.");
            }

            const data = validate(await response.json());

            if (current === generation && visible) {
                render(data);
            }
        } catch {
            if (current === generation && visible) {
                unavailable(
                    "Cannot verify runtime status. " +
                    "Use offline diagnostics if startup is refused."
                );
            }
        } finally {
            clearTimeout(deadline);

            if (current === generation) {
                request = null;
                element("refresh").disabled = false;

                if (visible && !document.hidden) {
                    timer = setTimeout(refresh, interval);
                }
            }
        }
    }

    function setVisible(value) {
        stop();
        visible = value === true;

        element("refresh").disabled = false;

        if (visible) {
            unavailable("Waiting for current diagnostics.");
            refresh();
        }
    }

    function initialize() {
        if (initialized) return;
        initialized = true;

        element("refresh").addEventListener("click", refresh);

        element("copy").addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(
                    element("command").textContent
                );
                text("copy-message", "Command copied.");
            } catch {
                text("copy-message",
                    "Clipboard unavailable. Copy the command manually.");
            }
        });

        document.addEventListener("visibilitychange", () => {
            if (visible) setVisible(true);
        });

        window.addEventListener("pagehide", () => {
            setVisible(false);
        });
    }

    window.recoveryCenter = Object.freeze({
        initialize,
        setVisible,
        refresh
    });
})();
