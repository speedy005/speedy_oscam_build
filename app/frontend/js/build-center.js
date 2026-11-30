"use strict";

window.buildCenter = (() => {
    const el = id => document.getElementById("bc-" + id);

    let sources = [];
    let toolchains = [];
    let sessions = [];
    let sessionId = "";
    let busy = false;
    let approved = "";

    function message(value) {
        el("message").textContent = value;
    }

    function report(value) {
        el("report").textContent = JSON.stringify(value, null, 2);
    }

    function activeSession() {
        return sessions.find(item => item.build_id === sessionId);
    }

    function configuration() {
        return {
            name: el("name").value.trim(),
            source_id: el("source").value,
            toolchain: el("toolchain").value
        };
    }

    function outputOptions() {
        return {
            keep_debug: el("keep-debug").checked,
            keep_list_smargo: el("keep-list-smargo").checked,
            archive_binary: el("archive-binary").checked
        };
    }

    function outputQuery() {
        return new URLSearchParams(
            outputOptions()
        ).toString();
    }

    function validConfiguration() {
        const data = configuration();

        return Boolean(
            data.name &&
            data.name.length <= 120 &&
            sources.some(item => item.id === data.source_id) &&
            toolchains.some(item => item.id === data.toolchain)
        );
    }

    function configurationKey() {
        return JSON.stringify(configuration());
    }

    function options(select, items, key, label, previous) {
        select.replaceChildren();

        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = "Select...";
        select.append(empty);

        items.forEach(item => {
            const option = document.createElement("option");
            option.value = item[key];
            option.textContent = label(item);
            select.append(option);
        });

        select.value = items.some(item => item[key] === previous)
            ? previous : "";
    }

    function render() {
        el("count").textContent = String(sessions.length);
        el("prepared-count").textContent = String(
            sessions.filter(item => item.workspace_prepared === true).length
        );

        const active = activeSession();
        const ready = validConfiguration();

        el("session-info").textContent = active
            ? [
                active.name || active.build_id,
                `Status: ${active.status}`,
                `Toolchain: ${active.toolchain || "Unknown"}`,
                `Source: ${active.source_id || "Unknown"}`,
                `Workspace: ${active.workspace_prepared ? "Prepared" : "Not prepared"}`,
                `Revision: ${active.source_commit_full ||
                    active.source_commit ||
                    active.source_sha256 || "Unknown"}`
            ].join("\n")
            : "No session selected.";

        el("session-info").style.whiteSpace = "pre-wrap";

        el("preflight").disabled = busy || !ready;
        el("create").disabled = busy || !ready ||
            approved !== configurationKey();

        el("prepare").disabled = busy || !active ||
            active.status !== "running" ||
            active.workspace_prepared === true;

        el("patches").disabled = busy || !active ||
            active.status !== "running" ||
            active.workspace_prepared !== true;
        el("configuration").disabled = el("patches").disabled;

        el("log-refresh").disabled = busy || !active;

        // Development safety: no real build execution.
        el("start").disabled = true;
        el("start").dataset.outputQuery = outputQuery();

        ["refresh", "name", "source", "toolchain", "session",
            "keep-debug", "keep-list-smargo", "archive-binary"]
            .forEach(id => {
                el(id).disabled = busy;
            });
    }

    async function run(action) {
        if (busy) return;

        busy = true;
        render();

        try {
            await action();
        } catch (error) {
            message(error.message || String(error));
        } finally {
            busy = false;
            render();
        }
    }

    async function loadSessions(preferred = sessionId) {
        const data = await apiRequest("/builds");

        if (!Array.isArray(data)) {
            throw new Error("Invalid build session response.");
        }

        sessions = data.filter(item =>
            /^[0-9a-f]{32}$/.test(item.build_id)
        );

        options(
            el("session"),
            sessions,
            "build_id",
            item => `${item.name || item.build_id} · ${item.status}`,
            preferred
        );

        sessionId = el("session").value;
    }

    function refresh() {
        return run(async () => {
            approved = "";

            const previousSource = el("source").value;
            const previousToolchain = el("toolchain").value;

            sources = [];
            toolchains = [];
            sessions = [];

            const [sourceData, toolchainData] = await Promise.all([
                apiRequest("/sources"),
                apiRequest("/toolchains")
            ]);

            if (!Array.isArray(sourceData) ||
                !Array.isArray(toolchainData.toolchains)) {
                throw new Error("Invalid source or toolchain response.");
            }

            sources = sourceData.filter(item =>
                typeof item.id === "string" && item.id
            );

            toolchains = toolchainData.toolchains.filter(item =>
                item.installed === true &&
                typeof item.id === "string" && item.id
            );

            options(
                el("source"),
                sources,
                "id",
                item => item.name || item.id,
                previousSource
            );

            options(
                el("toolchain"),
                toolchains,
                "id",
                item => item.name || item.id,
                previousToolchain
            );

            await loadSessions();

            message("Local build configuration loaded.");
        });
    }

    function initialize() {
        el("refresh").addEventListener("click", refresh);

        ["keep-debug", "keep-list-smargo", "archive-binary"].forEach(id => {
            el(id).addEventListener("change", render);
        });

        ["name", "source", "toolchain"].forEach(id => {
            el(id).addEventListener("input", () => {
                approved = "";
                render();
            });
        });

        el("session").addEventListener("change", () => {
            sessionId = el("session").value;
            el("log").textContent = "Refresh log to display session output.";
            el("report").textContent = "Session selection changed.";
            render();
        });

        el("preflight").addEventListener("click", () => run(async () => {
            approved = "";

            if (!validConfiguration()) {
                throw new Error("Select a source and installed toolchain.");
            }

            const result = await apiRequest("/builds/preflight", {
                method: "POST",
                body: JSON.stringify(configuration())
            });

            report(result);

            if (result.ready === true) {
                approved = configurationKey();
                message("Preflight successful.");
            } else {
                message("Preflight failed. Inspect the report.");
            }
        }));

        el("create").addEventListener("click", () => run(async () => {
            if (!validConfiguration() ||
                approved !== configurationKey()) {
                throw new Error("Run preflight first.");
            }

            const result = await apiRequest("/builds", {
                method: "POST",
                body: JSON.stringify(configuration())
            });

            approved = "";
            report(result);

            await loadSessions(result.build_id);
            el("log").textContent = "New session created.";
            message("Build session created. No build started.");
        }));

        el("prepare").addEventListener("click", () => {
            const active = activeSession();

            if (busy || !active ||
                active.status !== "running" ||
                active.workspace_prepared) return;

            if (!window.confirm(
                "Create an isolated copy of the local OSCam source? " +
                "No compilation will be started."
            )) return;

            run(async () => {
                const result = await apiRequest(
                    `/builds/${encodeURIComponent(active.build_id)}/prepare`,
                    { method: "POST" }
                );

                report(result);
                await loadSessions(active.build_id);

                message(result.workspace_prepared === true
                    ? "Workspace prepared. Patch management is available."
                    : "Workspace preparation not confirmed.");
            });
        });

        el("patches").addEventListener("click", () => {
            const active = activeSession();

            if (!busy && active &&
                active.status === "running" &&
                active.workspace_prepared === true) {
                if (!window.patchCenter.selectWorkspace(active.build_id)) {
                    message("Patch Center is busy. Please try again.");
                    return;
                }

                navigate("patches");
            }
        });

        el("configuration").addEventListener("click", () => {
            const active = activeSession();

            if (
                busy ||
                !active ||
                active.status !== "running" ||
                active.workspace_prepared !== true
            ) return;

            if (!window.configurationStudio.selectWorkspace(
                active.build_id
            )) {
                message("Configuration Studio is busy. Please try again.");
                return;
            }

            navigate("configuration");
        });

        el("log-refresh").addEventListener("click", () => run(async () => {
            const active = activeSession();

            if (!active) {
                throw new Error("Select a build session.");
            }

            const response = await fetch(
                `/api/builds/${encodeURIComponent(active.build_id)}/log`,
                { cache: "no-store" }
            );

            if (!response.ok) {
                throw new Error(`Log request failed: ${response.status}`);
            }

            el("log").textContent =
                await response.text() || "Log is empty.";

            message("Build log refreshed.");
        }));

        render();
    }

    return { initialize, refresh };
})();
