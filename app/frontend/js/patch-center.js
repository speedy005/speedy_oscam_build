"use strict";

window.patchCenter = (() => {
    const el = id => document.getElementById("pc-" + id);

    let catalog = [];
    let profiles = [];
    let selected = [];
    let editing = null;
    let busy = false;
    let workspaces = [];
    let backups = [];
    let workspaceId = "";
    let requestedWorkspaceId = null;
    let backupsLoaded = false;

    function node(tag, text, className) {
        const element = document.createElement(tag);
        if (text !== undefined) element.textContent = text;
        if (className) element.className = className;
        return element;
    }

    function button(text, action, disabled = false) {
        const element = node(
            "button", text, "button button-secondary"
        );
        element.type = "button";
        element.disabled = disabled || busy;
        element.addEventListener("click", action);
        return element;
    }

    function message(text) {
        el("message").textContent = text;
    }

    function report(data) {
        el("report").textContent = JSON.stringify(data, null, 2);
    }

    function request(path, method = "GET", data) {
        const options = { method };

        if (data !== undefined) {
            options.body = JSON.stringify(data);
        }

        return apiRequest(path, options);
    }

    function selection() {
        return selected.map(item => ({
            name: item.name,
            sha256: item.sha256
        }));
    }

    function payload() {
        return {
            schema_version: 1,
            name: el("name").value.trim(),
            description: el("description").value,
            webif: el("webif").checked,
            patches: selection()
        };
    }

    function renderLibrary() {
        const target = el("library");
        const search = el("search").value.toLowerCase();

        target.replaceChildren();

        const items = catalog.filter(item =>
            item.name.toLowerCase().includes(search)
        );

        if (!items.length) {
            target.append(node("small", "No matching patches."));
        }

        items.forEach(item => {
            const row = node("div", undefined, "pc-item");
            const included = selected.some(p =>
                p.name.toLowerCase() === item.name.toLowerCase()
            );

            row.append(
                node("strong", item.name),
                node(
                    "small",
                    item.valid
                        ? `${item.size_bytes} bytes · ${item.hunk_count || 0} hunks`
                        : item.error || "Not applicable"
                ),
                node("small", item.sha256 || ""),
                node(
                    "span",
                    item.valid ? "Structurally valid" : "Unavailable",
                    item.valid ? "pc-valid" : "pc-invalid"
                ),
                button(
                    included ? "Selected" : "+ Add to selection",
                    () => {
                        selected.push({
                            name: item.name,
                            sha256: item.sha256
                        });
                        render();
                    },
                    included || !item.valid || selected.length >= 100
                )
            );

            target.append(row);
        });
    }

    function renderSelection() {
        const target = el("selection");
        target.replaceChildren();

        if (!selected.length) {
            target.append(node("small", "Select patches from the library."));
        }

        selected.forEach((item, index) => {
            const row = node("div", undefined, "pc-item");
            const actions = node("div", undefined, "pc-actions");

            const current = catalog.find(p => p.name === item.name);
            const valid = current?.valid && current.sha256 === item.sha256;

            function move(offset) {
                const next = index + offset;
                if (next < 0 || next >= selected.length) return;

                [selected[index], selected[next]] =
                    [selected[next], selected[index]];

                render();
            }

            actions.append(
                button("↑", () => move(-1), index === 0),
                button("↓", () => move(1), index === selected.length - 1),
                button("Remove", () => {
                    selected.splice(index, 1);
                    render();
                })
            );

            row.append(
                node("strong", `${index + 1}. ${item.name}`),
                node(
                    "small",
                    valid ? "Checksum matches library" : "Missing or changed",
                    valid ? "pc-valid" : "pc-invalid"
                ),
                actions
            );

            target.append(row);
        });

        el("selected-count").textContent = selected.length;
    }

    function loadProfile(profile) {
        editing = profile.id;
        selected = profile.patches.map(item => ({ ...item }));

        el("name").value = profile.name;
        el("description").value = profile.description || "";
        el("webif").checked = profile.webif === true;
        el("webif-mode").value = profile.webif === true
            ? "enabled"
            : "disabled";

        render();
        message("Profile loaded. Validate before use.");
    }

    function exportProfile(profile) {
        run(async () => {
            const data = await request(
                `/patch-profiles/${profile.id}/export`
            );

            const blob = new Blob(
                [JSON.stringify(data, null, 2)],
                { type: "application/json" }
            );

            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");

            link.href = url;
            link.download = `patch-profile-${profile.id}.json`;
            link.click();

            setTimeout(() => URL.revokeObjectURL(url), 1000);

            message("Profile exported.");
        });
    }

    function renderProfiles() {
        const target = el("profiles");
        target.replaceChildren();

        if (!profiles.length) {
            target.append(node("small", "No saved profiles."));
        }

        profiles.forEach(profile => {
            const row = node("div", undefined, "pc-item");
            const actions = node("div", undefined, "pc-actions");

            actions.append(
                button("Load / Edit", () => loadProfile(profile)),
                button("Validate", () => run(async () => {
                    report(await request(
                        `/patch-profiles/${profile.id}/validate`, "POST"
                    ));
                    message("Profile validation completed.");
                })),
                button("Duplicate", () => run(async () => {
                    await request(
                        `/patch-profiles/${profile.id}/duplicate`, "POST"
                    );
                    await loadData();
                    message("Profile duplicated.");
                })),
                button("Export", () => exportProfile(profile)),
                button("Delete", () => {
                    if (!confirm(`Delete profile "${profile.name}"?`)) return;

                    run(async () => {
                        await request(
                            `/patch-profiles/${profile.id}`, "DELETE"
                        );

                        if (editing === profile.id) reset();

                        await loadData();
                        message("Profile deleted. Patch files preserved.");
                    });
                })
            );

            row.append(
                node("strong", profile.name),
                node("small", profile.description || ""),
                node("small", `${profile.patches.length} patches`),
                actions
            );

            target.append(row);
        });
    }


    function activeWorkspace() {
        return workspaces.find(
            item => item.build_id === workspaceId
        );
    }

    function validSelection() {
        return selected.length > 0 && selected.every(item =>
            catalog.some(p =>
                p.valid &&
                p.name === item.name &&
                p.sha256 === item.sha256
            )
        );
    }

    function renderWorkspace() {
        const select = el("workspace");
        select.replaceChildren();

        const empty = node("option", "Select workspace");
        empty.value = "";
        select.append(empty);

        workspaces.forEach(item => {
            const option = node(
                "option",
                `${item.name || item.build_id} · ${item.toolchain || ""}`
            );
            option.value = item.build_id;
            select.append(option);
        });

        select.value = workspaceId;
        select.disabled = busy;

        const active = activeWorkspace();
        const info = el("workspace-info");
        info.replaceChildren();

        if (active) {
            info.append(
                node("strong", active.name || active.build_id),
                node("small", `Build ID: ${active.build_id}`),
                node("small", `Source: ${active.source_id || "Unknown"}`),
                node("small", `Revision: ${
                    active.source_commit_full ||
                    active.source_commit ||
                    active.source_sha256 ||
                    "Unknown"
                }`),
                node("small", active.patch_backup_id
                    ? `Assigned backup: ${active.patch_backup_id}`
                    : "No original backup assigned.")
            );
        } else {
            info.append(node("small", "No workspace selected."));
        }

        const ready = !busy && Boolean(active);
        const hasBackup = ready && /^[0-9a-f]{64}$/.test(
            active.patch_backup_id || ""
        );
        const valid = validSelection();

        el("preview").disabled = !ready || !valid;
        el("apply").disabled = !ready || !valid;
        el("repatch-preview").disabled = !hasBackup || !valid;
        el("repatch").disabled = !hasBackup || !valid;
        el("restore-preview").disabled = !hasBackup;
        el("restore").disabled = !hasBackup;
        el("workspace-refresh").disabled = busy;
        el("backups-refresh").disabled = busy;
    }

    async function loadWorkspaces() {
        const data = await request("/builds");

        if (!Array.isArray(data)) {
            throw new Error("Invalid workspace response.");
        }

        workspaces = data.filter(item =>
            item.status === "running" &&
            item.workspace_prepared === true &&
            /^[0-9a-f]{32}$/.test(item.build_id)
        );

        if (requestedWorkspaceId !== null) {
            workspaceId = requestedWorkspaceId;
            requestedWorkspaceId = null;
        }

        if (!activeWorkspace()) workspaceId = "";

        renderWorkspace();
    }

    function renderBackups() {
        const target = el("backups");
        target.replaceChildren();

        if (!backupsLoaded) {
            target.append(node("small", "Backup inspection not yet requested."));
            return;
        }

        if (!backups.length) {
            target.append(node("small", "No local backups found."));
        }

        backups.forEach(item => {
            const row = node("div", undefined, "pc-item");

            row.append(
                node("strong", item.source_id || "Backup"),
                node("small", item.backup_id),
                node("small", item.revision || ""),
                node("small", item.sha256 || ""),
                node(
                    "span",
                    item.valid ? "Verified" : "Invalid",
                    item.valid ? "pc-valid" : "pc-invalid"
                )
            );

            if (item.error) {
                row.append(node("small", item.error));
            }

            row.append(button("Verify backup", () => run(async () => {
                const result = await request(
                    `/patches/backups/${encodeURIComponent(item.backup_id)}`
                );
                report(result);
                message(result.valid === true
                    ? "Backup verified."
                    : "Backup verification unsuccessful.");
            })));

            target.append(row);
        });
    }

    async function loadBackups() {
        const data = await request("/patches/backups");

        if (!Array.isArray(data.backups)) {
            throw new Error("Invalid backup response.");
        }

        backups = data.backups;
        backupsLoaded = true;
        renderBackups();
    }


    function workspaceWebifSetting() {
        switch (el("webif-mode").value) {
            case "auto":
                return null;
            case "enabled":
                return true;
            case "disabled":
                return false;
            default:
                throw new Error(
                    "Invalid workspace WebIf setting."
                );
        }
    }

    function workspaceOperation(operation, publish = false) {
        if (busy) return;

        const active = activeWorkspace();

        if (!active) {
            message("Select a prepared workspace.");
            return;
        }

        if (operation !== "restore" && !validSelection()) {
            message("Select valid patches with matching checksums.");
            return;
        }

        if (
            (operation === "restore" || operation === "repatch") &&
            !active.patch_backup_id
        ) {
            message("No original backup assigned.");
            return;
        }

        let data;

        try {
            data = operation === "restore"
                ? { publish }
                : {
                    patches: selection(),
                    webif: workspaceWebifSetting()
                };
        } catch (error) {
            message(error.message);
            return;
        }

        if (operation === "repatch") data.publish = publish;

        const changesWorkspace = operation === "apply" || publish;

        if (changesWorkspace) {
            const warning = operation === "apply"
                ? "Apply selected patches with mandatory backup?"
                : "Replace the workspace from its original backup? Subsequent modifications will be discarded.";

            if (!confirm(
                `${warning}\\n\\nWorkspace: ${active.name || active.build_id}`
            )) return;
        }

        run(async () => {
            const result = await request(
                `/builds/${active.build_id}/patches/${operation}`,
                "POST",
                data
            );

            report(result);

            let outcome;

            if (result.successful !== true) {
                outcome = "Operation unsuccessful. Inspect the report.";
            } else if (changesWorkspace) {
                outcome = result.workspace_modified === true
                    ? "Workspace updated successfully."
                    : "No workspace modification confirmed.";
            } else {
                outcome = result.workspace_modified === false
                    ? "Preview successful. Workspace unchanged."
                    : "Unexpected preview result. Inspect the report.";
            }

            try {
                await loadWorkspaces();
            } catch (error) {
                workspaces = [];
                workspaceId = "";
                outcome += " Workspace refresh failed: " + error.message;
            }

            if (changesWorkspace) {
                backups = [];
                backupsLoaded = false;
            }

            message(outcome);
        });
    }

    function render() {
        renderLibrary();
        renderSelection();
        renderProfiles();

        el("count").textContent = catalog.length;
        el("profile-count").textContent = profiles.length;

        el("save").textContent = editing
            ? "Update profile"
            : "Save new profile";

        document.querySelectorAll(
            "#patches-view input, #patches-view textarea, #pc-webif-mode"
        ).forEach(element => {
            element.disabled = busy;
        });

        ["refresh", "import", "profile-import", "new"].forEach(id => {
            el(id).disabled = busy;
        });

        el("save").disabled = busy || !selected.length;
        el("validate").disabled = busy || !selected.length;
        renderWorkspace();
        renderBackups();
    }

    function reset() {
        editing = null;
        selected = [];
        el("name").value = "";
        el("description").value = "";
        el("webif").checked = false;
        el("webif-mode").value = "auto";
        render();
    }

    async function loadData() {
        const [patchData, profileData] = await Promise.all([
            request("/patches"),
            request("/patch-profiles")
        ]);

        catalog = patchData.patches || [];
        profiles = profileData.profiles || [];

        render();

        if (profileData.invalid?.length) {
            report({ invalid_profiles: profileData.invalid });
        }
    }

    async function run(action) {
        if (busy) return;

        busy = true;
        render();
        message("Working...");

        try {
            await action();
        } catch (error) {
            message(`Operation failed: ${error.message}`);
        } finally {
            busy = false;
            render();
        }
    }

    function refresh() {
        return run(async () => {
            await loadData();
            await loadWorkspaces();
            message("Local patches, profiles and workspaces loaded.");
        });
    }

    function selectWorkspace(buildId) {
        if (
            busy ||
            typeof buildId !== "string" ||
            !/^[0-9a-f]{32}$/.test(buildId)
        ) {
            return false;
        }

        requestedWorkspaceId = buildId;
        workspaceId = "";
        workspaces = [];

        renderWorkspace();

        return true;
    }

    function initialize() {
        el("workspace").addEventListener("change", () => {
            workspaceId = el("workspace").value;
            renderWorkspace();
        });

        el("workspace-refresh").addEventListener("click", () => run(async () => {
            await loadWorkspaces();
            message("Prepared workspaces refreshed.");
        }));

        el("backups-refresh").addEventListener("click", () => run(async () => {
            await loadBackups();
            message("Backup inspection completed.");
        }));

        const operations = [
            ["preview", "preview", false],
            ["apply", "apply", true],
            ["repatch-preview", "repatch", false],
            ["repatch", "repatch", true],
            ["restore-preview", "restore", false],
            ["restore", "restore", true]
        ];

        operations.forEach(([id, operation, publish]) => {
            el(id).addEventListener("click", () =>
                workspaceOperation(operation, publish)
            );
        });

        el("refresh").addEventListener("click", refresh);
        el("search").addEventListener("input", renderLibrary);
        el("new").addEventListener("click", reset);

        el("webif").addEventListener("change", () => {
            el("webif-mode").value = el("webif").checked
                ? "enabled"
                : "disabled";
        });

        el("import").addEventListener("click", () => run(async () => {
            const file = el("file").files[0];

            if (!file) throw new Error("Select a patch file.");

            if (file.size > 64 * 1024 * 1024) {
                throw new Error("Patch exceeds 64 MiB.");
            }

            const result = await apiRequest(
                `/patches/import/${encodeURIComponent(file.name)}`,
                {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/octet-stream"
                    },
                    body: file
                }
            );

            report(result);
            el("file").value = "";
            await loadData();
            message("Local patch imported.");
        }));

        el("validate").addEventListener("click", () => run(async () => {
            report(await request(
                "/patches/selection",
                "POST",
                { patches: selection() }
            ));

            message("Selection validated. No patch was executed.");
        }));

        el("save").addEventListener("click", () => run(async () => {
            const data = payload();

            if (!data.name) throw new Error("Enter a profile name.");

            const saved = await request(
                editing ? `/patch-profiles/${editing}` : "/patch-profiles",
                editing ? "PUT" : "POST",
                data
            );

            editing = saved.id;
            await loadData();
            message("Profile saved locally.");
        }));

        el("profile-import").addEventListener("click", () => run(async () => {
            const file = el("profile-file").files[0];

            if (!file) throw new Error("Select a profile JSON file.");

            if (file.size > 256 * 1024) {
                throw new Error("Profile exceeds 256 KiB.");
            }

            const data = JSON.parse(await file.text());
            const imported = await request(
                "/patch-profiles/import", "POST", data
            );

            el("profile-file").value = "";
            await loadData();
            loadProfile(imported);
            message("Profile imported. Validate its patches before use.");
        }));

        render();
    }

    return { initialize, refresh, selectWorkspace };
})();
