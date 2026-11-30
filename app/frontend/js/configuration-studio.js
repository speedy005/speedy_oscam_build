window.configurationStudio = (() => {
    "use strict";

    const el = id => document.getElementById(id);

    let current = null;
    let requestedWorkspaceId = null;
    let busy = false;
    let changes = new Map();

    const groups = {
        addons: "Addons & Features",
        protocols: "Protocols",
        readers: "Reader Systems",
        card_readers: "Cardreaders",
        internal: "Internal / Protected"
    };

    function node(tag, text, className) {
        const element = document.createElement(tag);

        if (text !== undefined) {
            element.textContent = String(text);
        }

        if (className) {
            element.className = className;
        }

        return element;
    }

    function message(text) {
        el("cs-message").textContent = text;
    }

    let pendingApply = null;

    function controls() {
        el("cs-apply").disabled =
            busy || !current || !pendingApply;

        el("cs-refresh").disabled = busy;
        el("cs-workspace").disabled = busy;
        el("cs-preview").disabled =
            busy || !current || !current.revision;
        el("cs-reset").disabled = busy || !current;
        el("cs-compress").disabled = busy || !current;
        el("cs-count").textContent = changes.size;

        el("cs-modules")
            .querySelectorAll("input")
            .forEach(input => {
                input.disabled =
                    busy || input.dataset.editable !== "true";
            });
    }

    function clearPreview() {
        pendingApply = null;
        el("cs-apply").disabled = true;

        el("cs-report").textContent =
            "No preview calculated.";
    }

    function renderLibraryInventory(data) {
        const target = el("cs-libraries");

        const panel = node(
            "section",
            undefined,
            "cs-inventory"
        );

        panel.append(node(
            "h3",
            "Library Dependency Center"
        ));

        if (!data || data.status !== "inspected") {
            panel.append(node(
                "p",
                data?.reason || "Inventory not checked.",
                "cs-inventory-notice"
            ));
        }

        const labels = {
            detected: "Detected",
            not_found: "Not found",
            architecture_mismatch: "Architecture mismatch",
            review_required: "Review required",
            unavailable: "Unavailable"
        };

        const records = data?.records || [];

        const summary = node(
            "div",
            undefined,
            "cs-inventory-summary"
        );

        for (const [status, label] of Object.entries(labels)) {
            const count = records.filter(
                item => item.status === status
            ).length;

            if (!count) continue;

            summary.append(node(
                "span",
                `${count} ${label}`,
                "cs-inventory-status cs-status-" + status
            ));
        }

        panel.append(summary);

        for (const item of records) {
            const card = node(
                "div",
                undefined,
                "cs-inventory-item"
            );

            const heading = node(
                "div",
                undefined,
                "cs-inventory-heading"
            );

            heading.append(
                node("strong", item.name),
                node(
                    "span",
                    labels[item.status] || "Unknown",
                    "cs-inventory-status cs-status-" +
                        item.status
                )
            );

            card.append(heading);

            const version = item.version_metadata;

            card.append(node(
                "p",
                "Version metadata: " +
                    (version?.version || "Unknown")
            ));

            if (version?.status === "conflict") {
                card.append(node(
                    "p",
                    "Conflicting version metadata",
                    "cs-inventory-notice"
                ));
            }

            const files = item.files || [];
            const headers = item.headers || [];

            card.append(node(
                "small",
                `${files.length} file candidates / ` +
                `${headers.filter(
                    header => header.status === "detected"
                ).length} detected headers`
            ));

            if (files.length || headers.length) {
                const details = node("details");

                details.append(node(
                    "summary",
                    "Files and headers"
                ));

                for (const file of [...files, ...headers]) {
                    details.append(node(
                        "p",
                        `${file.path}: ` +
                        (labels[file.status] || "Unknown") +
                        (file.reason ? ` - ${file.reason}` : "")
                    ));
                }

                card.append(details);
            }

            panel.append(card);
        }

        if (!records.length && data?.status === "inspected") {
            panel.append(node(
                "p",
                "No external library requirements."
            ));
        }

        panel.append(node(
            "small",
            "Target sysroot only. No host fallback. " +
            "Link compatibility not verified."
        ));

        target.append(panel);
    }

    function renderLibraries(data) {
        const target = el("cs-libraries");
        target.replaceChildren();

        const sections = [
            ["External libraries", data.external_libraries],
            ["Internal libraries", data.internal_libraries],
            ["Configured flags", data.configured_flags],
            ["Required flags", data.required_flags],
            ["Additional flags", data.additional_flags],
            ["Derived modules", data.derived_modules]
        ];

        for (const [title, values] of sections) {
            const section = node("div", undefined, "cs-library-group");

            section.append(node("h4", title));

            for (const value of values || []) {
                section.append(node("span", value, "cs-chip"));
            }

            if (!values || !values.length) {
                section.append(node("p", "None detected"));
            }

            target.append(section);
        }

        renderLibraryInventory(data.inventory);
    }

    function renderToolchain(data) {
        const target = el("cs-toolchain");
        target.replaceChildren();

        if (!data || !data.profile_resolved) {
            target.append(node("p", "No toolchain profile resolved."));
            return;
        }

        target.append(node("strong", data.toolchain_id));
        target.append(node("p", data.compiler_prefix));

        if (data.target) {
            const architectures = {
                3: "x86",
                8: "MIPS",
                20: "PowerPC",
                21: "PowerPC64",
                40: "ARM",
                42: "SH4",
                62: "x86-64",
                183: "AArch64",
                243: "RISC-V"
            };

            const architecture =
                architectures[data.target.machine] ||
                "Unknown architecture";

            target.append(node(
                "p",
                `${architecture} / ${data.target.bits}-bit / ` +
                `${data.target.endian}-endian`
            ));
        } else {
            target.append(node("p", "Target architecture not inferred."));
        }

        target.append(node(
            "small",
            "Profile metadata only. Compiler not verified."
        ));
    }

    function renderModules() {
        const target = el("cs-modules");
        target.replaceChildren();

        if (!current) return;

        const search = el("cs-search")
            .value.trim().toUpperCase();

        for (const [key, title] of Object.entries(groups)) {
            const options = current.modules.options.filter(
                option => option.group === key &&
                option.name.includes(search)
            );

            if (!options.length) continue;

            const section = node("section", undefined, "cs-group");

            section.append(
                node("h3", `${title} (${options.length})`)
            );

            for (const option of options) {
                const label = node("label", undefined, "cs-option");
                const input = node("input");

                input.type = "checkbox";
                input.dataset.editable = String(option.editable);

                input.checked = changes.has(option.name)
                    ? changes.get(option.name)
                    : option.enabled;

                input.disabled = busy || !option.editable;

                input.addEventListener("change", () => {
                    if (input.checked === option.enabled) {
                        changes.delete(option.name);
                    } else {
                        changes.set(option.name, input.checked);
                    }

                    clearPreview();
                    renderLibraries(current.libraries);
                    controls();
                });

                const description = node("span", option.name);

                label.append(input, description);

                if (!option.editable) {
                    label.append(
                        node("small", "Protected", "cs-protected")
                    );
                }

                section.append(label);
            }

            target.append(section);
        }

        if (!target.children.length) {
            target.append(node("p", "No matching modules."));
        }

        controls();
    }

    function clearConfiguration() {
        window.configurationBackups.clear();
        current = null;
        changes.clear();

        el("cs-modules").replaceChildren();
        el("cs-libraries").replaceChildren();
        el("cs-toolchain").textContent = "Not selected";
        el("cs-compatibility").textContent = "Not checked";
        el("cs-compress").checked = false;

        clearPreview();
        controls();
    }

    async function loadConfiguration() {
        clearConfiguration();

        const id = el("cs-workspace").value;

        if (!/^[a-f0-9]{32}$/.test(id)) {
            message("Select a prepared workspace.");
            return;
        }

        const data = await apiRequest(
            `/builds/${id}/configuration`
        );

        if (data.build_id !== id || !data.successful) {
            throw new Error("Invalid configuration response.");
        }

        data.libraries.inventory = data.library_inventory;
        current = data;
        window.configurationBackups.selectWorkspace(id);

        el("cs-compatibility").textContent =
            data.compatibility.compatible
                ? "Known dependency rules detected"
                : "Unknown or modified dependency rules";

        renderModules();
        renderLibraries(data.libraries);
        renderToolchain(data.toolchain);

        message("Configuration loaded. Preview mode active.");
    }

    async function run(operation) {
        if (busy || window.configurationBackups.isBusy()) return;

        busy = true;
        controls();

        try {
            await operation();
        } catch (error) {
            message(String(error.message || error).slice(0, 2048));
        } finally {
            busy = false;
            controls();
        }
    }

    async function refresh() {
        await run(async () => {
            const select = el("cs-workspace");
            const previous = requestedWorkspaceId || select.value;
            requestedWorkspaceId = null;

            clearConfiguration();
            select.replaceChildren();

            const placeholder = node("option", "Select workspace");
            placeholder.value = "";
            select.append(placeholder);

            const sessions = await apiRequest("/builds");

            for (const session of sessions) {
                if (
                    session.status !== "running" ||
                    !session.workspace_prepared ||
                    !/^[a-f0-9]{32}$/.test(session.build_id)
                ) continue;

                const option = node(
                    "option",
                    session.name || session.build_id
                );

                option.value = session.build_id;
                select.append(option);
            }

            if (Array.from(select.options).some(
                option => option.value === previous
            )) {
                select.value = previous;
            }

            await loadConfiguration();
        });
    }

    async function preview() {
        await run(async () => {
            if (!current) return;

            clearPreview();
            renderLibraries(current.libraries);

            const id = el("cs-workspace").value;

            const result = await apiRequest(
                `/builds/${id}/configuration/preview`,
                {
                    method: "POST",
                    body: JSON.stringify({
                        changes: Object.fromEntries(changes),
                        expected_sha256: current.modules.sha256,
                        expected_rules_sha256: current.modules.rules_sha256,
                        expected_recipe_sha256: current.revision.recipe_sha256,
                        use_compress: el("cs-compress").checked
                    })
                }
            );

            if (
                result.build_id !== id ||
                !result.successful ||
                result.workspace_modified !== false
            ) {
                throw new Error("Invalid preview response.");
            }

            const report = {
                changed_count: result.preview.changed_count,
                changes: result.preview.changes,
                automatic_changes: result.preview.automatic_changes,
                library_changes: result.library_changes,
                required_flags:
                    result.candidate_libraries.required_flags,
                revision_verified: result.revision_verified,
                rules_complete: result.rules_complete,
                write_supported: result.write_supported,
                workspace_modified: result.workspace_modified
            };

            el("cs-report").textContent =
                JSON.stringify(report, null, 2);

            result.candidate_libraries.inventory =
                result.library_inventory;

            renderLibraries(result.candidate_libraries);
            renderToolchain(result.toolchain);

            if (
                result.apply_supported === true &&
                result.revision_verified === true &&
                result.preview.changed_count > 0 &&
                /^[a-f0-9]{64}$/.test(
                    result.preview.candidate_sha256
                )
            ) {
                pendingApply = {
                    buildId: id,
                    changedCount: result.preview.changed_count,
                    automaticCount:
                        result.preview.automatic_changes.length,
                    payload: {
                        changes: Object.fromEntries(changes),
                        expected_sha256: current.modules.sha256,
                        expected_rules_sha256:
                            current.modules.rules_sha256,
                        expected_recipe_sha256:
                            current.revision.recipe_sha256,
                        expected_candidate_sha256:
                            result.preview.candidate_sha256,
                        use_compress: el("cs-compress").checked
                    }
                };
            }

            message(
                pendingApply
                    ? "Verified preview. Ready to save with backup."
                    : "Preview only. " +
                        (result.apply_reason || "Saving unavailable.")
            );
        });
    }

    async function apply() {
        if (busy || !current || !pendingApply) return;

        const request = pendingApply;

        if (el("cs-workspace").value !== request.buildId) {
            clearPreview();
            message("Workspace changed. Calculate a new preview.");
            return;
        }

        const confirmed = window.confirm(
            "Save configuration?\\n\\n" +
            "Changed modules: " + request.changedCount + "\\n" +
            "Automatic changes: " + request.automaticCount + "\\n\\n" +
            "A verified backup will be created before saving."
        );

        if (!confirmed) return;

        await run(async () => {
            clearPreview();

            let result;

            try {
                result = await apiRequest(
                    `/builds/${request.buildId}/configuration/apply`,
                    {
                        method: "POST",
                        body: JSON.stringify(request.payload)
                    }
                );
            } catch (error) {
                clearConfiguration();

                message(
                    "Save could not be confirmed. " +
                    "Refresh the workspace and check backup status. " +
                    String(error.message || error).slice(0, 1024)
                );

                return;
            }

            if (
                result.build_id !== request.buildId ||
                result.successful !== true ||
                result.published !== true ||
                result.workspace_modified !== true ||
                result.backup_verified !== true ||
                result.candidate_sha256 !==
                    request.payload.expected_candidate_sha256 ||
                !/^[a-f0-9]{64}$/.test(result.backup?.backup_id || "")
            ) {
                clearConfiguration();

                message(
                    "Unexpected save response. " +
                    "Refresh and verify the workspace."
                );

                return;
            }

            const backupId = result.backup.backup_id;

            try {
                await loadConfiguration();
            } catch (error) {
                clearConfiguration();

                message(
                    "Configuration saved, but refresh failed. " +
                    "Backup ID: " + backupId
                );

                return;
            }

            message(
                "Configuration saved successfully. " +
                "Verified backup: " + backupId
            );
        });
    }

    function initialize() {
        window.configurationBackups.initialize();
        el("cs-refresh").addEventListener("click", refresh);

        el("cs-workspace").addEventListener(
            "change",
            () => run(loadConfiguration)
        );

        el("cs-search").addEventListener(
            "input",
            renderModules
        );

        el("cs-preview").addEventListener("click", preview);
        el("cs-apply").addEventListener("click", apply);

        el("cs-compress").addEventListener("change", () => {
            clearPreview();

            if (current) renderLibraries(current.libraries);
        });

        el("cs-reset").addEventListener("click", () => {
            if (busy || !current) return;

            changes.clear();
            el("cs-compress").checked = false;

            clearPreview();
            renderModules();
            renderLibraries(current.libraries);

            message("Selection reset.");
        });

        controls();
    }

    function selectWorkspace(buildId) {
        if (
            busy ||
            window.configurationBackups.isBusy() ||
            !/^[a-f0-9]{32}$/.test(buildId)
        ) {
            return false;
        }

        requestedWorkspaceId = buildId;
        clearConfiguration();

        return true;
    }

    function isBusy() {
        return busy;
    }

    function invalidateConfiguration() {
        current = null;
        changes.clear();
        clearPreview();
        el("cs-modules").replaceChildren();
        el("cs-libraries").replaceChildren();
        el("cs-toolchain").textContent = "Refresh required";
        el("cs-compatibility").textContent = "Refresh required";
        message("Configuration changed. Refresh required.");
        controls();
    }

    return {
        initialize,
        refresh,
        selectWorkspace,
        invalidateConfiguration,
        isBusy
    };
})();
