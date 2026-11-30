window.configurationBackups = (() => {
    "use strict";

    let workspace = null;
    let comparison = null;
    let busy = false;
    let generation = 0;

    const el = id => document.getElementById(id);
    const validId = value => /^[a-f0-9]{32}$/.test(value);
    const validHash = value => /^[a-f0-9]{64}$/.test(value);

    function node(tag, text, className) {
        const element = document.createElement(tag);

        if (text !== undefined) {
            element.textContent = text;
        }

        if (className) {
            element.className = className;
        }

        return element;
    }

    function message(text) {
        el("cb-message").textContent = text;
    }

    function controls() {
        el("cb-refresh").disabled = busy || !workspace;

        el("cb-restore").disabled =
            busy || !workspace || !comparison;

        el("cb-list").querySelectorAll("button")
            .forEach(button => {
                button.disabled = busy;
            });
    }

    function clearComparison() {
        comparison = null;
        el("cb-comparison").replaceChildren();
        controls();
    }

    function clear() {
        generation++;
        workspace = null;
        clearComparison();
        el("cb-list").replaceChildren();
        el("cb-count").textContent = "0";
        el("cb-invalid").textContent = "0";
        message("Select a prepared workspace.");
        controls();
    }

    async function run(operation) {
        if (
            busy ||
            !workspace ||
            window.configurationStudio.isBusy()
        ) return;

        busy = true;
        controls();

        const token = generation;

        try {
            await operation(token);
        } catch (error) {
            if (token === generation) {
                clearComparison();
                message(
                    String(error.message || error)
                        .slice(0, 2048)
                );
            }
        } finally {
            busy = false;
            controls();
        }
    }

    async function loadCatalog(token) {
        clearComparison();

        const id = workspace;
        const target = el("cb-list");

        target.replaceChildren();

        const result = await apiRequest(
            `/builds/${id}/configuration/backups`
        );

        if (token !== generation) return;

        if (
            result.successful !== true ||
            result.build_id !== id ||
            result.workspace_modified !== false ||
            !Array.isArray(result.backups)
        ) {
            throw new Error("Invalid backup catalog.");
        }

        el("cb-count").textContent = result.count;
        el("cb-invalid").textContent = result.invalid_count;

        for (const backup of result.backups) {
            if (
                backup.verified !== true ||
                backup.build_id !== id ||
                !validHash(backup.backup_id)
            ) continue;

            const card = node(
                "article", undefined, "cb-backup-card"
            );

            const heading = node(
                "div", undefined, "cb-card-heading"
            );

            heading.append(
                node("strong", "Configuration snapshot"),
                node("span", "VERIFIED", "cb-verified")
            );

            const date = new Date(
                backup.modified_at_ns / 1000000
            );

            const button = node("button", "Compare backup");
            button.type = "button";

            button.addEventListener("click", () => {
                inspectBackup(backup.backup_id);
            });

            card.append(
                heading,
                node("p", date.toLocaleString()),
                node(
                    "small",
                    "Backup ID: " + backup.backup_id,
                    "cb-hash"
                ),
                node(
                    "small",
                    "config.h + config.sh"
                ),
                button
            );

            target.append(card);
        }

        if (!target.children.length) {
            target.append(node(
                "p", "No verified backups available."
            ));
        }

        message("Backup catalog loaded.");
    }

    async function refresh() {
        await run(loadCatalog);
    }

    async function inspectBackup(backupId) {
        if (!validHash(backupId)) return;

        await run(async token => {
            clearComparison();

            const id = workspace;

            const result = await apiRequest(
                `/builds/${id}/configuration/backups/` +
                `${backupId}/compare`
            );

            if (token !== generation) return;

            if (
                result.successful !== true ||
                result.backup_verified !== true ||
                result.workspace_modified !== false ||
                result.build_id !== id ||
                result.backup_id !== backupId ||
                !Array.isArray(result.changes)
            ) {
                throw new Error("Invalid backup comparison.");
            }

            const target = el("cb-comparison");

            target.append(node(
                "h3",
                `${result.changed_count} module differences`
            ));

            for (const change of result.changes) {
                const row = node(
                    "div", undefined, "cb-difference"
                );

                row.append(
                    node("strong", change.name),
                    node(
                        "span",
                        change.current ? "ON" : "OFF"
                    ),
                    node("span", "→"),
                    node(
                        "span",
                        change.backup ? "ON" : "OFF",
                        change.backup
                            ? "cb-enabled"
                            : "cb-disabled"
                    )
                );

                target.append(row);
            }

            for (const key of ["added", "removed"]) {
                const values =
                    result.library_changes?.[key] || [];

                target.append(node(
                    "p",
                    `Libraries ${key}: ` +
                    (values.join(", ") || "None")
                ));
            }

            const revision = result.revision;

            if (
                result.restore_supported === true &&
                revision &&
                validHash(revision.config_sha256) &&
                validHash(revision.rules_sha256) &&
                validHash(revision.recipe_sha256) &&
                validHash(result.candidate_sha256)
            ) {
                comparison = {
                    buildId: id,
                    backupId,
                    changedCount: result.changed_count,
                    payload: {
                        expected_sha256:
                            revision.config_sha256,
                        expected_rules_sha256:
                            revision.rules_sha256,
                        expected_recipe_sha256:
                            revision.recipe_sha256,
                        expected_candidate_sha256:
                            result.candidate_sha256
                    }
                };
            }

            message(
                result.restore_reason ||
                "Backup comparison completed."
            );
        });
    }

    async function restore() {
        if (busy || !workspace || !comparison) return;
        if (window.configurationStudio.isBusy()) return;

        const request = comparison;

        if (request.buildId !== workspace) {
            clearComparison();
            return;
        }

        if (!window.confirm(
            "Restore selected configuration?\n\n" +
            "Module differences: " +
            request.changedCount +
            "\n\nThe current configuration will be backed up."
        )) return;

        await run(async token => {
            clearComparison();

            let result;

            try {
                result = await apiRequest(
                    `/builds/${request.buildId}/configuration/` +
                    `backups/${request.backupId}/restore`,
                    {
                        method: "POST",
                        body: JSON.stringify(request.payload)
                    }
                );
            } catch (error) {
                window.configurationStudio
                    .invalidateConfiguration();

                if (token === generation) {
                    message(
                        "Restore could not be confirmed. " +
                        "Refresh before further changes. " +
                        String(error.message || error)
                            .slice(0, 1024)
                    );
                }

                return;
            }

            if (token !== generation) return;

            if (
                result.successful !== true ||
                result.restored !== true ||
                result.published !== true ||
                result.workspace_modified !== true ||
                result.backup_verified !== true ||
                result.build_id !== request.buildId ||
                result.restored_backup_id !== request.backupId ||
                result.candidate_sha256 !==
                    request.payload.expected_candidate_sha256 ||
                !validHash(result.backup?.backup_id)
            ) {
                window.configurationStudio
                    .invalidateConfiguration();

                throw new Error(
                    "Unexpected restore response. " +
                    "Refresh and verify the workspace."
                );
            }

            const safetyId = result.backup.backup_id;

            window.configurationStudio
                .invalidateConfiguration();

            await loadCatalog(token);

            if (token !== generation) return;

            message(
                "Configuration restored. Refresh the module editor. " +
                "Safety backup: " + safetyId
            );
        });
    }

    function selectWorkspace(id) {
        clear();

        if (!validId(id)) return;

        workspace = id;
        message("Refresh to load configuration backups.");
        controls();
    }

    function initialize() {
        el("cb-refresh").addEventListener("click", refresh);
        el("cb-restore").addEventListener("click", restore);
        clear();
    }

    function isBusy() {
        return busy;
    }

    return {
        initialize,
        selectWorkspace,
        clear,
        isBusy
    };
})();
