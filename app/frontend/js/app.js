"use strict";

const API_BASE = "/api";

const state = {
    language: "en",
    translations: {},
    currentPage: "dashboard",
    repositorySources: []
};

const $ = (selector) => document.querySelector(selector);

async function apiRequest(path, options = {}) {
    const response = await fetch(`${API_BASE}${path}`, {
        ...options,
        headers: {
            "Content-Type": "application/json",
            ...(options.headers || {})
        }
    });

    if (!response.ok) {
        throw new Error(`API ${response.status}: ${await response.text()}`);
    }

    return response.status === 204 ? null : response.json();
}

function setText(id, value) {
    const element = document.getElementById(id);
    if (element && value !== undefined && value !== null) {
        element.textContent = String(value);
    }
}

function setIndicator(id, status) {
    const element = document.getElementById(id);
    if (!element) return;

    element.classList.remove("success", "error", "warning", "online", "offline");
    element.classList.add(status);
}

function showToast(message) {
    const container = $("#toast-container");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = message;
    container.appendChild(toast);

    window.setTimeout(() => toast.remove(), 3500);
}

function translate(key, fallback = key) {
    return state.translations[key] || fallback;
}

function applyTranslations() {
    document.querySelectorAll("[data-i18n]").forEach((element) => {
        const key = element.dataset.i18n;
        const value = translate(key);

        if (value !== key) {
            element.textContent = value;
        }
    });
}

async function loadLanguage(language) {
    const data = await apiRequest(
        `/translations/${encodeURIComponent(language)}`
    );

    state.language = data.language || language;
    state.translations = data.translations || {};

    document.documentElement.lang = state.language;

    applyTranslations();

    const selector = $("#language-selector");
    if (selector) selector.value = state.language;
}

async function initializeLanguage() {
    const selector = $("#language-selector");

    try {
        const settings = await apiRequest("/settings/language");
        const language = settings.language || "en";

        await loadLanguage(language);

        if (selector) {
            selector.addEventListener("change", async (event) => {
                const selected = event.target.value;
                const previous = state.language;

                try {
                    await apiRequest("/settings/language", {
                        method: "PUT",
                        body: JSON.stringify({ language: selected })
                    });

                    await loadLanguage(selected);
                    showToast(translate("language.changed", "Language changed"));
                } catch (error) {
                    console.error(error);
                    selector.value = previous;
                    showToast("Language change failed.");
                }
            });
        }
    } catch (error) {
        console.error("Language initialization failed:", error);

        try {
            await loadLanguage("en");
        } catch (fallbackError) {
            console.error(fallbackError);
        }
    }
}

async function checkApiConnection() {
    try {
        await apiRequest("/health");

        setText("api-status", "Connected");
        setIndicator("api-indicator", "success");

        return true;
    } catch (error) {
        console.error("API connection failed:", error);

        setText("api-status", "Disconnected");
        setIndicator("api-indicator", "error");

        return false;
    }
}

function countAvailable(items) {
    if (!Array.isArray(items)) return 0;

    return items.filter((item) => item.available === true).length;
}

function renderSystemOverview(data) {
    const container = $("#system-overview");
    if (!container) return;

    const categories = data.categories || {};
    const binaries = categories.binaries || [];
    const headers = categories.headers || [];
    const libraries = categories.libraries || [];

    const groups = [
        { title: "Programs", items: binaries },
        { title: "Development headers", items: headers },
        { title: "Libraries", items: libraries }
    ];

    container.replaceChildren();

    groups.forEach((group) => {
        const section = document.createElement("div");
        section.className = "system-detail-group";

        const heading = document.createElement("strong");
        heading.textContent =
            `${group.title} (${countAvailable(group.items)}/${group.items.length})`;

        section.appendChild(heading);

        group.items.forEach((item) => {
            const row = document.createElement("div");
            row.className = "system-detail-row";

            const name = document.createElement("span");
            name.textContent = item.name;

            const status = document.createElement("span");
            status.textContent = item.available ? "Available" : "Missing";
            status.className = item.available ? "success" : "error";

            row.append(name, status);
            section.appendChild(row);
        });

        container.appendChild(section);
    });

    const missing = [
        ...binaries,
        ...headers,
        ...libraries
    ].filter((item) => !item.available);

    const ok = data.status === "ok" && missing.length === 0;

    setText("system-check-badge", ok ? "READY" : "ATTENTION");
    setText("system-status", ok ? "System ready" : "Missing dependencies");
    setIndicator("system-indicator", ok ? "success" : "warning");

    setText(
        "system-check-time",
        `Last checked: ${new Date().toLocaleString()}`
    );
}

async function loadSystem() {
    try {
        const data = await apiRequest("/system/check");
        const os = data.operating_system || {};

        setText("os-name", os.name || "Unknown");
        setText(
            "os-details",
            [os.version, os.codename].filter(Boolean).join(" · ")
        );

        setText("architecture", data.architecture || "Unknown");

        renderSystemOverview(data);
    } catch (error) {
        console.error("System check failed:", error);

        setText("os-name", "Unavailable");
        setText("system-status", "System check failed");
        setText("system-check-badge", "ERROR");

        setIndicator("system-indicator", "error");
    }
}



let speedyUpdateBusy = false;
let speedyUpdateGeneration = 0;


function speedyUpdateCandidate(item) {
    return Boolean(
        item &&
        typeof item.toolchain_id === "string" &&
        item.toolchain_id.toLowerCase() !== "native" &&
        (
            item.status === "update_available" ||
            (
                item.status === "original_update_candidate" &&
                item.verification_method === "original_md5" &&
                item.provider_sha256_verified === false
            )
        )
    );
}

function speedyUpdatePreviewValid(preview, toolchainId) {
    if (
        !preview ||
        !preview.plan ||
        preview.plan.toolchain_id !== toolchainId ||
        preview.backup_required !== true ||
        preview.confirmation_required !== true
    ) {
        return false;
    }

    if (preview.plan.status === "update_available") {
        return preview.verification_method !== "original_md5";
    }

    return (
        preview.plan.status === "original_update_available" &&
        preview.verification_method === "original_md5" &&
        preview.provider_sha256_verified === false &&
        preview.plan.actionable === true &&
        preview.plan.checksum_changed === true &&
        preview.plan.verification_method === "original_md5"
    );
}

async function loadSpeedyUpdates() {
    const generation = ++speedyUpdateGeneration;

    const list = $("#speedy-update-list");
    const allButton = $("#speedy-update-all");

    if (!list || !allButton || speedyUpdateBusy) return;

    allButton.disabled = true;
    allButton.onclick = null;
    list.replaceChildren();

    setText(
        "speedy-update-summary",
        "Checking installed package versions..."
    );

    try {
        const data = await apiRequest("/toolchains/updates");

        if (
            generation !== speedyUpdateGeneration ||
            speedyUpdateBusy
        ) return;

        if (!Array.isArray(data.items)) {
            throw new Error("Invalid update response.");
        }

        const updates = data.items.filter(item =>
            speedyUpdateCandidate(item) &&
            typeof item.toolchain_id === "string" &&
            item.toolchain_id !== "native"
        );

        const installed = data.items.filter(item =>
            item.installed_version ||
            item.status === "unknown_version" ||
            item.status === "invalid_metadata"
        );

        setText(
            "speedy-update-summary",
            `${updates.length} updates available · ` +
            `${data.total} toolchains checked`
        );

        for (const item of installed) {
            const card = document.createElement("div");
            card.className = "toolchain-item";

            const info = document.createElement("div");
            info.className = "toolchain-item-info";

            const name = document.createElement("strong");
            name.textContent = item.toolchain_id;

            const versions = document.createElement("p");
            versions.textContent =
                `Installed: ${item.installed_version || "Unknown"} · ` +
                `Available: ${item.available_version || "Unavailable"}`;

            const status = document.createElement("p");
            status.textContent =
                `Status: ${String(item.status).replace(/_/g, " ")}`;

            info.append(name, versions, status);
            card.appendChild(info);

            if (updates.includes(item)) {
                const button = document.createElement("button");

                button.type = "button";
                button.className = "button button-secondary";
                button.textContent = "Update";
                button.addEventListener("click", () => {
                    runSpeedyUpdates([item.toolchain_id]);
                });

                card.appendChild(button);
            }

            list.appendChild(card);
        }

        allButton.disabled = updates.length === 0;

        allButton.onclick = () => runSpeedyUpdates(
            updates.map(item => item.toolchain_id)
        );

    } catch (error) {
        if (generation !== speedyUpdateGeneration) return;

        setText(
            "speedy-update-summary",
            `Update check failed: ${error.message}`
        );
    }
}

async function runSpeedyUpdates(toolchainIds) {
    if (
        speedyUpdateBusy ||
        !Array.isArray(toolchainIds) ||
        !toolchainIds.length ||
        toolchainIds.includes("native") ||
        new Set(toolchainIds).size !== toolchainIds.length
    ) return;

    const result = $("#speedy-update-result");
    if (!result) return;

    speedyUpdateBusy = true;
    ++speedyUpdateGeneration;

    const buttons = Array.from(
        document.querySelectorAll(
            "#speedy-update-panel button"
        )
    );

    buttons.forEach(button => {
        button.disabled = true;
    });

    result.hidden = false;
    result.textContent = "Preparing update previews...";

    try {
        const previews = [];

        for (const id of toolchainIds) {
            const preview = await apiRequest(
                `/toolchains/updates/${encodeURIComponent(id)}/preview`
            );

            if (
                !preview.approval ||
                !preview.plan ||
                preview.approval.toolchain_id !== id ||
                preview.plan.toolchain_id !== id ||
                !speedyUpdatePreviewValid(preview, preview.approval.toolchain_id) ||
                preview.backup_required !== true ||
                preview.confirmation_required !== true ||
                typeof preview.approval.fingerprint !== "string" ||
                !/^[a-f0-9]{64}$/.test(
                    preview.approval.fingerprint
                )
            ) {
                throw new Error("Invalid update preview.");
            }

            previews.push(preview);
        }

        const lines = previews.map(preview =>
            `${preview.plan.toolchain_id}: ` +
            `${preview.plan.installed_version} -> ` +
            `${preview.plan.available_version}`
        );

        result.textContent = lines.join("\n");

        const confirmed = window.confirm(
            "Original MD5 packages, if selected, use weaker " +
            "verification without provider SHA256. " +
            "Review the selected updates before continuing.\n\n" +

            "Install the following toolchain updates?\n\n" +
            lines.join("\n") +
            "\n\nA verified backup is required before each update."
        );

        if (!confirmed) {
            result.textContent = "Update cancelled.";
            return;
        }

        result.textContent = "Executing approved updates...";

        let response;

        if (previews.length === 1) {
            const approval = previews[0].approval;

            response = await apiRequest(
                `/toolchains/updates/${encodeURIComponent(
                    approval.toolchain_id
                )}/execute`,
                {
                    method: "POST",
                    body: JSON.stringify({
                        confirmed: true,
                        fingerprint: approval.fingerprint
                    })
                }
            );

            if (
                response.updated !== true ||
                response.toolchain_id !== approval.toolchain_id ||
                response.backup_verified !== true ||
                response.installation_verified !== true
            ) {
                throw new Error("Update not verified.");
            }

            showToast("Toolchain updated successfully.");

        } else {
            response = await apiRequest(
                "/toolchains/updates/batch",
                {
                    method: "POST",
                    body: JSON.stringify({
                        confirmed: true,
                        approvals: previews.map(
                            preview => preview.approval
                        ),
                        stop_on_error: true
                    })
                }
            );

            showToast(
                response.successful === true
                    ? "All selected toolchains updated."
                    : "Batch completed with failures or skipped updates."
            );
        }

        result.textContent = JSON.stringify(
            response, null, 2
        );

    } catch (error) {
        result.textContent =
            `Update failed: ${error.message}`;

    } finally {
        speedyUpdateBusy = false;

        const checkButton = $("#speedy-check-updates");

        if (checkButton) checkButton.disabled = false;

        await loadToolchains();
    }
}


function speedyDownloadMethod(item) {
    if (!item ||
        item.download_candidate_available !== true ||
        item.confirmation_required !== true) {
        return null;
    }

    if (
        item.verification_method === "provider_sha256" &&
        item.verified_catalog_entry_available === true &&
        item.provider_sha256_available === true
    ) {
        return "provider_sha256";
    }

    if (
        item.verification_method === "original_md5" &&
        item.original_source_available === true &&
        item.verified_catalog_entry_available === false &&
        item.provider_sha256_available === false
    ) {
        return "original_md5";
    }

    return null;
}

async function loadToolchainDownloadStatus() {
    setText(
        "speedy-download-summary",
        "Loading download availability..."
    );

    try {
        const data = await apiRequest(
            "/toolchains/download-status"
        );

        if (!Array.isArray(data.items)) {
            throw new Error("Invalid download status.");
        }

        const entries = new Map();

        for (const item of data.items) {
            if (
                typeof item.toolchain_id !== "string" ||
                entries.has(item.toolchain_id)
            ) {
                throw new Error("Invalid toolchain status.");
            }

            entries.set(item.toolchain_id, item);
        }

        setText(
            "speedy-download-summary",
            `${data.total} sources · ` +
            `${data.verified_catalog_entries} verified packages · ` +
            `${data.verification_pending} pending · ` +
            `${data.local_archive_evidence} local archive records`
        );

        return entries;

    } catch (error) {
        setText(
            "speedy-download-summary",
            "Download availability unavailable."
        );

        return new Map();
    }
}

async function loadToolchains() {
    try {
        const data = await apiRequest("/toolchains");

        setText("toolchain-count", data.total ?? 0);
        setText(
            "toolchain-details",
            `${data.installed ?? 0} installed · ${data.not_installed ?? 0} available`
        );

        const downloadStatus = await loadToolchainDownloadStatus();
        await loadSpeedyUpdates();

        renderToolchains(
            Array.isArray(data.toolchains) ? data.toolchains : [],
            downloadStatus
        );
    } catch (error) {
        console.error("Toolchain loading failed:", error);
        setText("toolchain-count", "Error");

        const list = $("#toolchains-list");
        if (list) list.textContent = `Could not load toolchains: ${error.message}`;
        setText("toolchains-page-count", "ERROR");
    }
}

const buildTemplateMethodSelect = $("#build-template-method");
if (buildTemplateMethodSelect) {
    buildTemplateMethodSelect.addEventListener(
        "change",
        renderBuildTemplateOptions
    );
}

const buildTemplateSelect = $("#build-template-select");
if (buildTemplateSelect) {
    buildTemplateSelect.addEventListener(
        "change",
        loadBuildTemplateDetail
    );
}

let availableBuildTemplates = [];

async function loadBuildTemplates() {
    const select = $("#build-template-select");
    const methodSelect = $("#build-template-method");
    if (!select || !methodSelect) return;

    try {
        const data = await apiRequest("/toolchains/build-templates");
        availableBuildTemplates = Array.isArray(data.templates)
            ? data.templates
            : [];

        setText(
            "build-templates-count",
            `${availableBuildTemplates.length} TEMPLATES`
        );

        renderBuildTemplateOptions();
    } catch (error) {
        availableBuildTemplates = [];
        select.replaceChildren();

        const option = document.createElement("option");
        option.value = "";
        option.textContent = "Templates unavailable";
        select.appendChild(option);

        setText("build-templates-count", "ERROR");
        setText("build-template-summary", `Loading failed: ${error.message}`);

        const details = $("#build-template-details");
        if (details) details.hidden = true;
    }
}

function renderBuildTemplateOptions() {
    const select = $("#build-template-select");
    const methodSelect = $("#build-template-method");
    if (!select || !methodSelect) return;

    const previous = select.value;
    const method = methodSelect.value;

    const filtered = availableBuildTemplates.filter(
        (item) => method === "ALL" || item.method === method
    );

    select.replaceChildren();

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = `Select template (${filtered.length})`;
    select.appendChild(placeholder);

    filtered.forEach((item) => {
        const option = document.createElement("option");
        option.value = item.id;
        option.textContent = `${item.id} · ${item.method_name}`;
        select.appendChild(option);
    });

    if (filtered.some((item) => item.id === previous)) {
        select.value = previous;
    }

    const details = $("#build-template-details");
    if (details) details.hidden = true;

    if (select.value) {
        loadBuildTemplateDetail();
    } else {
        setText(
            "build-template-summary",
            `${filtered.length} templates available. Select one to inspect.`
        );
    }
}

async function loadBuildTemplateDetail() {
    const select = $("#build-template-select");
    const details = $("#build-template-details");
    if (!select || !details) return;

    const templateId = select.value;

    if (!templateId) {
        details.hidden = true;
        setText("build-template-summary", "Select a template.");
        return;
    }

    setText("build-template-summary", `Loading ${templateId}...`);
    details.hidden = true;

    try {
        const item = await apiRequest(
            `/toolchains/build-templates/${encodeURIComponent(templateId)}`
        );

        if (select.value !== templateId) return;

        setText(
            "build-template-summary",
            `${item.id} · ${item.method_name} · ${item.settings_count} settings`
        );

        details.textContent = JSON.stringify(item.settings, null, 2);
        details.hidden = false;
    } catch (error) {
        if (select.value !== templateId) return;

        setText(
            "build-template-summary",
            `Could not load ${templateId}: ${error.message}`
        );
        details.hidden = true;
    }
}

function renderToolchains(toolchains, downloadStatus = new Map()) {
    const list = $("#toolchains-list");
    if (!list) return;

    list.replaceChildren();
    const installed = toolchains.filter((item) => item.installed).length;
    setText("toolchains-page-count", `${installed} INSTALLED · ${toolchains.length} TOTAL`);

    if (!toolchains.length) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        empty.textContent = "No toolchains found in the catalog.";
        list.appendChild(empty);
        return;
    }

    toolchains.forEach((toolchain) => {
        const card = document.createElement("article");
        card.className = "toolchain-item";

        const info = document.createElement("div");
        info.className = "toolchain-item-info";

        const heading = document.createElement("div");
        heading.className = "toolchain-item-heading";

        const name = document.createElement("strong");
        name.textContent = toolchain.name || toolchain.id || "Unnamed toolchain";
        heading.appendChild(name);

        const status = document.createElement("span");
        status.className = toolchain.installed ? "toolchain-status installed" : "toolchain-status";
        status.textContent = toolchain.installed ? "Installed" : "Not installed";
        heading.appendChild(status);
        info.appendChild(heading);

        const description = document.createElement("p");
        description.textContent = toolchain.description || toolchain.info || "No description available.";
        info.appendChild(description);

        const metadata = document.createElement("div");
        metadata.className = "toolchain-metadata";

        const downloadInfo = downloadStatus.get(toolchain.id);
        const downloadDetails = document.createElement("p");

        if (downloadInfo) {
            const verified =
                downloadInfo.verified_catalog_entry_available === true;

            downloadDetails.textContent = [
                `Provider: ${downloadInfo.provider}`,
                verified
                    ? "Provider SHA256 catalog available"
                    : speedyDownloadMethod(downloadInfo) === "original_md5"
                        ? "Original MD5 source (weaker verification)"
                        : "Package verification pending",
                "Remote availability not verified",
                verified && downloadInfo.available_version
                    ? `Version: ${downloadInfo.available_version}`
                    : "",
                downloadInfo.local_archive_evidence_available === true
                    ? "Local archive evidence available"
                    : ""
            ].filter(Boolean).join(" · ");

        } else {
            downloadDetails.textContent =
                toolchain.id === "native"
                    ? "Native toolchain"
                    : "Download status unavailable";
        }

        metadata.appendChild(downloadDetails);
        [
            ["Compiler", toolchain.compiler],
            ["Sysroot", toolchain.sysroot],
            ["Config directory", toolchain.default_config_dir]
        ].forEach(([label, value]) => {
            if (!value) return;
            const line = document.createElement("div");
            const key = document.createElement("span");
            key.textContent = `${label}: `;
            const val = document.createElement("code");
            val.textContent = String(value);
            line.append(key, val);
            metadata.appendChild(line);
        });
        info.appendChild(metadata);

        const actions = document.createElement("div");
        actions.className = "toolchain-item-actions";

        if (
            toolchain.installed &&
            toolchain.id &&
            toolchain.id.toLowerCase() !== "native"
        ) {
            const libraryButton = document.createElement("button");

            libraryButton.type = "button";
            libraryButton.textContent = "Libraries";

            libraryButton.addEventListener("click", () => {
                inspectSpeedyLibraries(
                    toolchain.id,
                    libraryButton,
                    result
                );
            });

            actions.appendChild(libraryButton);
        }


        if (!toolchain.installed &&
            toolchain.id &&
            toolchain.id !== "native") {

            const installButton = document.createElement("button");

            installButton.type = "button";
            installButton.className = "button button-secondary";
            installButton.textContent = "Download & Install";

            const downloadMethod = speedyDownloadMethod(downloadInfo);

            installButton.disabled = downloadMethod === null;

            if (downloadMethod === "original_md5") {
                installButton.textContent =
                    "Download & Install (MD5)";
            }

            installButton.title = installButton.disabled
                ? "Download candidate unavailable"
                : downloadMethod === "original_md5"
                    ? "Original MD5 checksum; no provider SHA256"
                    : "Download using provider SHA256 catalog";

            installButton.addEventListener("click", () => {
                installSpeedyToolchain(
                    toolchain.id,
                    installButton,
                    result,
                    downloadMethod
                );
            });

            actions.appendChild(installButton);
        }

        if (toolchain.installed && toolchain.id) {
            const checkButton = document.createElement("button");
            checkButton.type = "button";
            checkButton.className = "button button-secondary";
            checkButton.textContent = "Check";
            checkButton.addEventListener("click", () => {
                checkToolchain(toolchain.id, checkButton, result);
            });
            actions.appendChild(checkButton);

            if (toolchain.id !== "native") {
                const removeButton = document.createElement("button");
                removeButton.type = "button";
                removeButton.className = "button button-secondary";
                removeButton.textContent = "Remove";
                removeButton.addEventListener("click", () => {
                    removeToolchain(toolchain.id, removeButton, result);
                });
                actions.appendChild(removeButton);
            }
        }

        const result = document.createElement("pre");
        result.className = "toolchain-check-result";
        result.hidden = true;

        card.append(info, actions, result);
        list.appendChild(card);
    });
}




function renderSpeedyLibraryUpdateControls(
    toolchainId, libraries, resultElement
) {

    const tupPanel = document.createElement("div");
    tupPanel.className = "toolchain-item-actions";

    const tupButton = document.createElement("button");
    tupButton.type = "button";
    tupButton.textContent = "Speedy TUP";

    const tupStatus = document.createElement("pre");
    tupStatus.setAttribute("role", "status");
    tupStatus.setAttribute("aria-live", "polite");

    tupButton.addEventListener("click", async () => {
        if (tupButton.disabled) {
            return;
        }

        tupButton.disabled = true;
        tupStatus.textContent = "Checking Speedy TUP status...";

        try {
            const data = await apiRequest(
                `/toolchains/${encodeURIComponent(toolchainId)}` +
                "/libraries/updater-status"
            );

            if (
                !data ||
                data.toolchain_id !== toolchainId ||
                data.read_only !== true ||
                data.library_activation_available !== false
            ) {
                throw new Error("Invalid Speedy TUP status response.");
            }

            const lines = [
                "Speedy TUP – Toolchain Updater",
                "Independent of Simplebuild3",
                "",
                "Toolchain download: " +
                    (data.toolchain_download_retained
                        ? "retained" : "unavailable"),
                "Toolchain updater: " +
                    (data.toolchain_update_retained
                        ? "retained" : "unavailable"),
                "Single and batch updates: " +
                    (data.single_update_retained &&
                     data.batch_update_retained
                        ? "retained" : "unavailable"),
                "Backup and restore: " +
                    (data.backup_restore_retained
                        ? "retained" : "unavailable"),
                "",
                "Library inventory: available",
                "Version check: available",
                "Update preview: available",
                "",
                "Archive preparation: " +
                    (data.local_archive_preparation_implemented
                        ? "implemented" : "unavailable"),
                "Replacement preparation: " +
                    (data.replacement_preparation_implemented
                        ? "implemented" : "unavailable"),
                "Atomic exchange and rollback: " +
                    (data.atomic_exchange_implemented
                        ? "implemented" : "unavailable"),
                "",
                "Library activation: disabled",
                "Library update production readiness: pending",
                "Full Nitro feature parity: not yet verified",
                "Status information only",
                "No build or installation started."
            ];

            tupStatus.textContent = lines.join("\\n");

        } catch (error) {
            tupStatus.textContent =
                "Speedy TUP status unavailable: " + error.message;
        } finally {
            tupButton.disabled = false;
        }
    });

    tupPanel.appendChild(tupButton);
    tupPanel.appendChild(tupStatus);
    resultElement.appendChild(tupPanel);

    // Speedy TUP backup and restore controls.
    const backupPanel = document.createElement("div");
    backupPanel.className = "toolchain-item-actions";

    const backupSelect = document.createElement("select");
    backupSelect.setAttribute("aria-label", "Toolchain backup");

    const backupStatus = document.createElement("pre");
    backupStatus.setAttribute("role", "status");
    backupStatus.setAttribute("aria-live", "polite");

    const backupBase =
        `/toolchains/${encodeURIComponent(toolchainId)}/backups`;

    let backupBusy = false;
    let verifiedBackup = null;

    function makeBackupButton(label) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        return button;
    }

    const backupRefresh = makeBackupButton("List backups");
    const backupCreate = makeBackupButton("Create backup");
    const backupVerify = makeBackupButton("Verify backup");
    const backupRestore = makeBackupButton("Restore backup");

    function updateBackupControls() {
        backupRefresh.disabled = backupBusy;
        backupCreate.disabled = backupBusy;
        backupSelect.disabled = backupBusy;

        backupVerify.disabled =
            backupBusy || !backupSelect.value;

        backupRestore.disabled =
            backupBusy ||
            !verifiedBackup ||
            verifiedBackup.backup_id !== backupSelect.value;
    }

    async function runBackupOperation(operation) {
        if (backupBusy) {
            return;
        }

        backupBusy = true;
        updateBackupControls();

        try {
            await operation();
        } catch (error) {
            verifiedBackup = null;
            backupStatus.textContent =
                "Backup operation failed: " + error.message;
        } finally {
            backupBusy = false;
            updateBackupControls();
        }
    }

    async function loadBackupList() {
        verifiedBackup = null;
        backupSelect.replaceChildren();

        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = "Select backup";
        backupSelect.appendChild(empty);

        const data = await apiRequest(backupBase);

        if (
            !data ||
            data.toolchain_id !== toolchainId ||
            !Array.isArray(data.backups)
        ) {
            throw new Error("Invalid backup list.");
        }

        for (const record of data.backups) {
            if (
                record.toolchain_id !== toolchainId ||
                typeof record.backup_id !== "string" ||
                !record.backup_id
            ) {
                continue;
            }

            const option = document.createElement("option");

            option.value = record.backup_id;
            option.textContent = [
                record.version || "Unknown version",
                record.created_at || "",
                record.backup_id
            ].join(" | ");

            backupSelect.appendChild(option);
        }

        backupStatus.textContent =
            "Available backups: " +
            (backupSelect.options.length - 1) +
            "\nInvalid backups: " +
            (data.invalid_backup_count || 0);
    }

    backupSelect.addEventListener("change", () => {
        verifiedBackup = null;
        backupStatus.textContent =
            "Verify the selected backup before restoring.";
        updateBackupControls();
    });

    backupRefresh.addEventListener("click", () => {
        runBackupOperation(loadBackupList);
    });

    backupCreate.addEventListener("click", () => {
        if (backupBusy) {
            return;
        }

        if (!window.confirm(
            "Create a backup of " + toolchainId + "?"
        )) {
            return;
        }

        runBackupOperation(async () => {
            verifiedBackup = null;

            const result = await apiRequest(backupBase, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    confirmed: true
                })
            });

            if (
                !result ||
                result.toolchain_id !== toolchainId ||
                result.backup_created !== true ||
                result.integrity_verified !== true
            ) {
                throw new Error("Backup creation not verified.");
            }

            await loadBackupList();

            backupStatus.textContent =
                "Backup created and verified:\n" +
                result.backup_id;
        });
    });

    backupVerify.addEventListener("click", () => {
        if (backupBusy || !backupSelect.value) {
            return;
        }

        const backupId = backupSelect.value;

        runBackupOperation(async () => {
            verifiedBackup = null;

            const result = await apiRequest(
                backupBase + "/" +
                encodeURIComponent(backupId) +
                "/verify"
            );

            if (
                !result ||
                result.toolchain_id !== toolchainId ||
                result.backup_id !== backupId ||
                result.integrity_verified !== true ||
                typeof result.tree_sha256 !== "string" ||
                !/^[0-9a-f]{64}$/.test(result.tree_sha256)
            ) {
                throw new Error("Backup integrity not verified.");
            }

            verifiedBackup = {
                backup_id: backupId,
                tree_sha256: result.tree_sha256
            };

            backupStatus.textContent =
                "Backup integrity verified.\nSHA256: " +
                result.tree_sha256;
        });
    });

    backupRestore.addEventListener("click", () => {
        if (
            backupBusy ||
            !verifiedBackup ||
            verifiedBackup.backup_id !== backupSelect.value
        ) {
            return;
        }

        const selected = {
            ...verifiedBackup
        };

        if (!window.confirm(
            "Restore backup " + selected.backup_id +
            " for " + toolchainId + "?\n\n" +
            "The current toolchain will be replaced."
        )) {
            return;
        }

        runBackupOperation(async () => {
            verifiedBackup = null;

            const result = await apiRequest(
                backupBase + "/" +
                encodeURIComponent(selected.backup_id) +
                "/restore",
                {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json"
                    },
                    body: JSON.stringify({
                        confirmed: true,
                        tree_sha256: selected.tree_sha256
                    })
                }
            );

            if (
                !result ||
                result.toolchain_id !== toolchainId ||
                result.backup_id !== selected.backup_id ||
                result.restored !== true
            ) {
                throw new Error("Restoration not confirmed.");
            }

            await loadBackupList();

            backupStatus.textContent =
                "Toolchain restored successfully.\n" +
                "Previous backup: " +
                (result.previous_backup_id || "None") +
                "\nRefresh toolchain information.";
        });
    });

    backupPanel.appendChild(backupRefresh);
    backupPanel.appendChild(backupCreate);
    backupPanel.appendChild(backupSelect);
    backupPanel.appendChild(backupVerify);
    backupPanel.appendChild(backupRestore);
    backupPanel.appendChild(backupStatus);

    resultElement.appendChild(backupPanel);

    updateBackupControls();


    const supported = new Set([
        "openssl", "curl", "zlib", "libusb", "pcsc", "ccid"
    ]);

    const candidates = libraries.filter(library =>
        library &&
        library.system_library === false &&
        supported.has(library.library_id) &&
        ["detected", "corroborated"].includes(library.status) &&
        typeof library.version === "string" &&
        library.version.length > 0
    );

    if (!candidates.length) {
        return;
    }

    const controls = document.createElement("div");
    controls.className = "toolchain-item-actions";

    const select = document.createElement("select");
    select.setAttribute("aria-label", "Library for update check");

    for (const library of candidates) {
        const option = document.createElement("option");

        option.value = library.library_id;
        option.textContent =
            `${library.display_name} (${library.version})`;

        select.appendChild(option);
    }

    const check = document.createElement("button");
    check.type = "button";
    check.textContent = "Check library updates";

    const output = document.createElement("pre");
    output.setAttribute("role", "status");
    output.setAttribute("aria-live", "polite");

    check.addEventListener("click", async () => {
        if (check.disabled) {
            return;
        }

        const family = select.value;

        if (!candidates.some(item => item.library_id === family)) {
            return;
        }

        if (!window.confirm(
            `Check upstream version metadata for ${family}?\n\n` +
            "No library archives will be downloaded."
        )) {
            return;
        }

        check.disabled = true;
        select.disabled = true;

        output.textContent = "Checking upstream versions...";

        try {
            const data = await apiRequest(
                `/toolchains/${encodeURIComponent(toolchainId)}` +
                "/libraries/check-updates",
                {
                    method: "POST",
                    body: JSON.stringify({
                        library_id: family,
                        confirmed: true
                    })
                }
            );

            if (
                !data ||
                data.toolchain_id !== toolchainId ||
                data.library_id !== family ||
                data.read_only !== true ||
                data.download_authorized !== false ||
                data.execution_authorized !== false ||
                typeof data.provider_checked !== "boolean" ||
                typeof data.status !== "string" ||
                !data.variant ||
                data.variant.library_id !== family ||
                (
                    data.provider_checked === true &&
                    (
                        !data.provider ||
                        data.provider.metadata_only !== true
                    )
                )
            ) {
                throw new Error("Invalid library update response.");
            }

            const lines = [
                `Library: ${family}`,
                `Installed: ${data.installed_version}`,
                `Variant: ${data.variant.variant || "Unknown"}`,
                `Status: ${data.status}`
            ];

            if (data.provider_checked && data.provider) {
                lines.push(
                    `Provider: ${
                        data.provider.repository ||
                        data.provider.url ||
                        "Unknown"
                    }`
                );
            }

            if (data.status === "fixed_version") {
                lines.push(
                    "Historical fixed version protected."
                );
            } else if (data.status === "ambiguous") {
                lines.push(
                    "Library variant is ambiguous.",
                    "No automatic update candidate."
                );
            } else if (data.status === "metadata_incomplete") {
                lines.push(
                    "Provider metadata incomplete."
                );
            } else if (
                data.status === "compatibility_pending" &&
                typeof data.available_version === "string" &&
                data.plan &&
                data.plan.actionable === false
            ) {
                lines.push(
                    `Available candidate: ${data.available_version}`,
                    "Compatibility verification pending."
                );
            } else if (
                data.status === "no_newer_comparable_version"
            ) {
                lines.push(
                    "No newer comparable version found."
                );
            } else {
                lines.push(
                    "No reliable update candidate available."
                );
            }

            lines.push(
                "",
                "Version metadata only.",
                "Library installation is not enabled."
            );

            output.textContent = lines.join("\n");

        } catch (error) {
            output.textContent =
                `Library update check failed: ${error.message}`;
        } finally {
            check.disabled = false;
            select.disabled = false;
        }
    });

    controls.appendChild(select);
    controls.appendChild(check);

    resultElement.appendChild(controls);
    resultElement.appendChild(output);
}

async function inspectSpeedyLibraries(
    toolchainId, button, resultElement
) {
    if (
        button.disabled ||
        !toolchainId ||
        toolchainId.toLowerCase() === "native"
    ) {
        return;
    }

    button.disabled = true;
    resultElement.hidden = false;
    resultElement.textContent = "Inspecting libraries...";

    try {
        const data = await apiRequest(
            `/toolchains/${encodeURIComponent(toolchainId)}/libraries`
        );

        if (
            !data ||
            data.toolchain_id !== toolchainId ||
            data.read_only !== true ||
            !Array.isArray(data.libraries) ||
            data.total !== data.libraries.length
        ) {
            throw new Error("Invalid library inspection response.");
        }

        const lines = [
            `Libraries: ${toolchainId}`,
            `Sysroot: ${data.sysroot_detection}`,
            ""
        ];

        const groups = [
            ["Additional libraries", false],
            ["System libraries", true]
        ];

        for (const [heading, system] of groups) {
            lines.push(heading);

            for (const library of data.libraries) {
                if (library.system_library !== system) {
                    continue;
                }

                const version = library.version ||
                    "Version unknown";

                lines.push(
                    `${library.display_name}: ${version}` +
                    ` [${library.status}]`
                );
            }

            lines.push("");
        }

        const issues = data.discovery?.issues;

        if (Array.isArray(issues) && issues.length) {
            lines.push(
                `Inspection warnings: ${issues.length}`
            );
        }

        lines.push(
            "Read-only inspection.",
            "Online version checks are available for supported libraries.",
            "Library installation is not enabled."
        );

        resultElement.textContent = lines.join("\n");

        renderSpeedyLibraryUpdateControls(
            toolchainId,
            data.libraries,
            resultElement
        );

    } catch (error) {
        resultElement.textContent =
            `Library inspection failed: ${error.message}`;
    } finally {
        button.disabled = false;
    }
}

async function installSpeedyToolchain(
    toolchainId,
    button,
    resultElement,
    expectedMethod
) {
    if (
        button.disabled ||
        !toolchainId ||
        toolchainId.toLowerCase() === "native" ||
        !["provider_sha256", "original_md5"].includes(expectedMethod)
    ) {
        return;
    }

    if (!window.confirm(
        `Download and install toolchain "${toolchainId}"?`
    )) {
        return;
    }

    button.disabled = true;
    resultElement.hidden = false;
    resultElement.textContent = "Checking download availability...";

    try {
        const status = await apiRequest(
            "/toolchains/download-status"
        );

        const matches = Array.isArray(status.items)
            ? status.items.filter(
                item => item.toolchain_id === toolchainId
            )
            : [];

        if (
            matches.length !== 1 ||
            speedyDownloadMethod(matches[0]) !== expectedMethod
        ) {
            throw new Error(
                "Verified download package unavailable."
            );
        }

        const verificationNotice =
            expectedMethod === "original_md5"
                ? "Original MD5 verification. MD5 is weaker than SHA256. " +
                  "No provider SHA256 is available."
                : "Provider SHA256 verification.";

        if (!window.confirm(
            `Toolchain: ${toolchainId}\n\n` +
            verificationNotice +
            "\n\nRemote availability is not guaranteed." +
            "\nProceed with download and installation?"
        )) {
            resultElement.textContent = "Installation cancelled.";
            button.disabled = false;
            return;
        }

        resultElement.textContent =
            `Downloading and installing ${toolchainId}...`;

        const response = await apiRequest(
            `/toolchains/${encodeURIComponent(toolchainId)}/install`,
            { method: "POST" }
        );

        if (
            response.toolchain_id !== toolchainId ||
            response.installed !== true ||
            response.verified !== true
        ) {
            throw new Error(
                "Installation could not be verified."
            );
        }

        resultElement.textContent =
            "Toolchain installed and verified.";

        showToast(`Toolchain ${toolchainId} installed.`);

        await loadToolchains();

    } catch (error) {
        resultElement.textContent =
            `Installation failed: ${error.message}`;

        // Keep disabled until availability is refreshed.
    }
}

async function checkToolchain(toolchainId, button, resultElement) {
    button.disabled = true;
    button.textContent = "Checking...";
    resultElement.hidden = false;
    resultElement.textContent = "Running toolchain checks...";

    try {
        const result = await apiRequest(
            `/toolchains/${encodeURIComponent(toolchainId)}/check`
        );
        resultElement.textContent = JSON.stringify(result, null, 2);
        resultElement.classList.remove("check-error");
    } catch (error) {
        resultElement.textContent = `Check failed: ${error.message}`;
        resultElement.classList.add("check-error");
    } finally {
        button.disabled = false;
        button.textContent = "Check";
    }
}

async function removeToolchain(toolchainId, button, resultElement) {
    if (toolchainId === "native") return;

    const confirmed = window.confirm(
        `Remove toolchain "${toolchainId}" permanently?\n\n` +
        "This deletes its installed files and cannot be undone."
    );

    if (!confirmed) return;

    button.disabled = true;
    button.textContent = "Removing...";
    resultElement.hidden = false;
    resultElement.textContent = `Removing ${toolchainId}...`;
    resultElement.classList.remove("check-error");

    try {
        const response = await apiRequest(
            `/toolchains/${encodeURIComponent(toolchainId)}?confirmed=true`,
            { method: "DELETE" }
        );

        if (response.removed) {
            showToast(`Toolchain ${toolchainId} removed.`);
        } else {
            showToast(`Toolchain ${toolchainId} is not installed.`);
        }

        await loadToolchains();
    } catch (error) {
        resultElement.textContent = `Removal failed: ${error.message}`;
        resultElement.classList.add("check-error");
        button.disabled = false;
        button.textContent = "Remove";
    }
}

async function loadBackend() {
    try {
        const data = await apiRequest("/backend");

        setText("backend-status", data.status === "available" ? "Available" : "Unavailable");
        setText("backend-version", `Speedy Build ${data.version || "unknown"}`);

        setText("local-backend-version", data.version || "unknown");
        setText("local-backend-status", data.status || "unknown");
    } catch (error) {
        console.error("Backend loading failed:", error);

        setText("backend-status", "Unavailable");
        setText("local-backend-status", "Disconnected");
    }
}

async function loadBuilds() {
    try {
        const data = await apiRequest("/builds");
        const builds = Array.isArray(data) ? data : data.builds || [];

        const container = $("#recent-builds");
        if (!container) return;

        container.replaceChildren();

        if (builds.length === 0) {
            const empty = document.createElement("div");
            empty.className = "empty-state";

            const icon = document.createElement("div");
            icon.className = "empty-icon";
            icon.textContent = "▣";

            const title = document.createElement("strong");
            title.textContent = "No builds yet";

            const description = document.createElement("p");
            description.textContent = "Your build sessions will appear here.";

            empty.append(icon, title, description);
            container.appendChild(empty);
            return;
        }

        builds.slice(0, 5).forEach((build) => {
            const row = document.createElement("div");
            row.className = "build-item";

            const name = document.createElement("span");
            name.textContent = build.name || build.id || "Build";

            const status = document.createElement("span");
            status.textContent = build.status || "Unknown";
            status.className = "build-status";

            row.append(name, status);
            container.appendChild(row);
        });
    } catch (error) {
        console.error("Build loading failed:", error);
    }
}

async function refreshDashboard() {
    await checkApiConnection();

    await Promise.allSettled([
        loadSystem(),
        loadToolchains(),
        loadBuildTemplates(),
        loadBackend(),
        loadBuilds()
    ]);
}


async function loadSources() {
    const container = $("#sources-list");
    if (!container) return;

    container.replaceChildren();
    const loading = document.createElement("div");
    loading.className = "loading-placeholder";
    loading.textContent = "Loading sources...";
    container.appendChild(loading);

    try {
        const sources = await apiRequest("/sources");
        container.replaceChildren();
        setText("sources-count", `${sources.length} SOURCES`);

        if (!sources.length) {
            const empty = document.createElement("div");
            empty.className = "empty-state";
            const title = document.createElement("strong");
            title.textContent = "No sources registered";
            const description = document.createElement("p");
            description.textContent = "Add an OSCam repository or a local source directory to get started.";
            empty.append(title, description);
            container.appendChild(empty);
            return;
        }

        sources.forEach((source) => {
            const item = document.createElement("div");
            item.className = "source-item";

            const info = document.createElement("div");
            info.className = "source-item-info";

            const name = document.createElement("strong");
            name.textContent = source.name;

            const location = document.createElement("small");
            location.textContent = source.url || source.local_path || source.checkout_path || "No location";

            const revision = document.createElement("small");
            revision.textContent = source.revision ? `Revision: ${source.revision}` : `Status: ${source.status || "registered"}`;

            info.append(name, location, revision);

            if (source.commit_hash) {
                const commit = document.createElement("small");
                commit.textContent = `Commit: ${source.commit_hash}`;
                commit.title = "Tatsächlich ausgecheckter Git-Commit";
                info.appendChild(commit);
            }

            const actions = document.createElement("div");
            actions.className = "source-item-actions";

            const type = document.createElement("span");
            type.className = "source-type-badge";
            type.textContent = source.source_type;

            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "source-delete";
            remove.textContent = "Remove";
            remove.addEventListener("click", async () => {
                if (!window.confirm(`Remove source "${source.name}" from the registry? This does not delete its files.`)) return;
                try {
                    await apiRequest(`/sources/${encodeURIComponent(source.id)}`, { method: "DELETE" });
                    showToast(`Source "${source.name}" removed.`);
                    await loadSources();
                } catch (error) {
                    showToast(`Could not remove source: ${error.message}`);
                }
            });

            if (source.source_type === "git" && source.checkout_path) {
                const checkUpdate = document.createElement("button");
                checkUpdate.type = "button";
                checkUpdate.textContent = "Update prüfen";
                checkUpdate.title = "Nur lokale Git-Informationen prüfen – kein Fetch";

                const updateResult = document.createElement("small");
                updateResult.setAttribute("role", "status");

                const applyUpdate = document.createElement("button");
                applyUpdate.type = "button";
                applyUpdate.textContent = "Update übernehmen";
                applyUpdate.title =
                    "Nur nach bestätigtem Git-Fast-Forward; verändert den Checkout";
                applyUpdate.disabled = true;

                checkUpdate.addEventListener("click", async () => {
                    applyUpdate.disabled = true;
                    checkUpdate.disabled = true;
                    updateResult.textContent = "Prüfe lokalen Git-Stand ...";

                    try {
                        const result = await apiRequest(
                            `/sources/${encodeURIComponent(source.id)}/update-preview`
                        );

                        const messages = {
                            up_to_date: "Lokal auf gleichem Stand",
                            fast_forward_available: "Fast-Forward lokal möglich",
                            update_blocked: "Automatisches Update gesperrt",
                            detached_head: "Abgetrennter HEAD – kein automatisches Update",
                            no_origin_tracking: "Kein origin-Tracking vorhanden"
                        };

                        const status = messages[result.update_status]
                            || result.update_status;

                        const distance = (
                            Number.isInteger(result.ahead)
                            && Number.isInteger(result.behind)
                        )
                            ? ` | voraus: ${result.ahead}, zurück: ${result.behind}`
                            : "";

                        updateResult.textContent =
                            `Git-Update-Vorschau: ${status}${distance}. `
                            + "Nur lokale Daten; kein Fetch ausgeführt.";

                        applyUpdate.disabled = !(
                            result.update_status === "fast_forward_available"
                            && result.ahead === 0
                            && Number.isInteger(result.behind)
                            && result.behind > 0
                            && typeof result.remote_commit === "string"
                            && /^[0-9a-f]{40}$|^[0-9a-f]{64}$/.test(
                                result.remote_commit
                            )
                        );
                    } catch (error) {
                        updateResult.textContent =
                            `Update-Prüfung fehlgeschlagen: ${error.message}`;
                    } finally {
                        checkUpdate.disabled = false;
                    }
                });

                actions.appendChild(checkUpdate);

                applyUpdate.addEventListener("click", async () => {
                    if (applyUpdate.disabled) return;

                    applyUpdate.disabled = true;
                    const confirmed = window.confirm(
                        `Git-Fast-Forward für "${source.name}" übernehmen?\n\n`
                        + `Quelle: ${source.url}\n\n`
                        + "Der ausgecheckte Git-Commit und die Dateien "
                        + "im verwalteten Quellverzeichnis werden geändert. "
                        + "Ein Build wird nicht gestartet.\n\n"
                        + "Nur fortfahren, wenn du dieses Update "
                        + "ausdrücklich durchführen möchtest."
                    );
                    if (!confirmed) {
                        applyUpdate.disabled = false;
                        return;
                    }

                    checkUpdate.disabled = true;
                    updateResult.textContent =
                        "Git-Fast-Forward wird ausgeführt ...";

                    try {
                        const result = await apiRequest(
                            `/sources/${encodeURIComponent(source.id)}/fast-forward`,
                            { method: "POST" }
                        );
                        showToast(
                            `Git-Update übernommen: ${result.head_commit}`
                        );
                        await loadSources();
                    } catch (error) {
                        updateResult.textContent =
                            `Git-Update fehlgeschlagen: ${error.message}. `
                            + "Bitte Git-Stand und Registry prüfen.";
                    } finally {
                        checkUpdate.disabled = false;
                    }
                });

                actions.appendChild(applyUpdate);

                const fetchRemote = document.createElement("button");
                fetchRemote.type = "button";
                fetchRemote.textContent = "Remote-Stand abrufen";
                fetchRemote.title =
                    "Git-Referenzen vom Remote abrufen; kein Checkout, kein Build";

                fetchRemote.addEventListener("click", async () => {
                    const confirmed = window.confirm(
                        `Git-Remote für "${source.name}" abrufen?\n\n`
                        + `Quelle: ${source.url}\n\n`
                        + "Dies stellt eine Netzwerkverbindung her und "
                        + "aktualisiert lokale Git-Remote-Referenzen. "
                        + "Der ausgecheckte Commit wird nicht umgeschaltet. "
                        + "Es wird kein Build gestartet."
                    );

                    if (!confirmed) return;

                    fetchRemote.disabled = true;
                    checkUpdate.disabled = true;
                    applyUpdate.disabled = true;
                    updateResult.textContent = "Git-Remote wird abgerufen ...";

                    try {
                        await apiRequest(
                            `/sources/${encodeURIComponent(source.id)}/fetch`,
                            { method: "POST" }
                        );
                        updateResult.textContent =
                            "Remote-Referenzen abgerufen. "
                            + "Der ausgecheckte Commit wurde nicht geändert. "
                            + "Mit 'Update prüfen' den neuen Stand vergleichen.";
                        showToast("Git-Remote erfolgreich abgerufen.");
                    } catch (error) {
                        updateResult.textContent =
                            `Remote-Abruf fehlgeschlagen: ${error.message}`;
                    } finally {
                        fetchRemote.disabled = false;
                        checkUpdate.disabled = false;
                    }
                });

                actions.appendChild(fetchRemote);

                info.appendChild(updateResult);

                const checkRegistry = document.createElement("button");
                checkRegistry.type = "button";
                checkRegistry.textContent = "Registry prüfen";
                checkRegistry.title =
                    "Git-HEAD und gespeicherten Commit vergleichen; nur lesend";

                const registryResult = document.createElement("small");
                registryResult.setAttribute("role", "status");

                const repairRegistry = document.createElement("button");
                repairRegistry.type = "button";
                repairRegistry.textContent = "Registry reparieren";
                repairRegistry.title =
                    "Nur nach Sicherheitsprüfung und ausdrücklicher Bestätigung";
                repairRegistry.disabled = true;

                checkRegistry.addEventListener("click", async () => {
                    repairRegistry.disabled = true;
                    checkRegistry.disabled = true;
                    registryResult.textContent =
                        "Prüfe Git-HEAD und Registry ...";

                    try {
                        const result = await apiRequest(
                            `/sources/${encodeURIComponent(source.id)}/recovery-preview`
                        );

                        if (
                            result.status !== "ready_for_registry_recovery"
                            || typeof result.previous_commit !== "string"
                            || typeof result.head_commit !== "string"
                            || typeof result.remote_commit !== "string"
                        ) {
                            throw new Error(
                                "Unerwartetes Ergebnis der Registry-Prüfung."
                            );
                        }

                        registryResult.textContent =
                            "Registry-Abweichung erkannt: "
                            + `gespeichert ${result.previous_commit}, `
                            + `Git-HEAD ${result.head_commit}. `
                            + "Sicherheitsprüfung erfolgreich; "
                            + "keine Reparatur ausgeführt.";

                        repairRegistry.disabled = !(
                            /^[0-9a-f]{40}$|^[0-9a-f]{64}$/.test(
                                result.previous_commit
                            )
                            && /^[0-9a-f]{40}$|^[0-9a-f]{64}$/.test(
                                result.head_commit
                            )
                            && result.head_commit === result.remote_commit
                            && result.previous_commit !== result.head_commit
                        );
                    } catch (error) {
                        if (
                            error.message.includes("Git-HEAD und Registry stimmen bereits überein")
                        ) {
                            registryResult.textContent =
                                "Registry ist aktuell: Git-HEAD und gespeicherter "
                                + "Commit stimmen überein. Keine Reparatur erforderlich.";
                        } else {
                            registryResult.textContent =
                                `Registry-Prüfung: ${error.message}. `
                                + "Keine Reparatur ausgeführt.";
                        }
                    } finally {
                        checkRegistry.disabled = false;
                    }
                });

                repairRegistry.addEventListener("click", async () => {
                    if (repairRegistry.disabled) return;

                    repairRegistry.disabled = true;
                    const confirmed = window.confirm(
                        `Gespeicherten Git-Commit für "${source.name}" reparieren?\n\n`
                        + "Die Registry wird an den geprüften Git-HEAD "
                        + "angepasst. Git-Dateien werden nicht geändert. "
                        + "Es wird kein Build gestartet.\n\n"
                        + "Nur fortfahren, wenn du diese Reparatur "
                        + "ausdrücklich durchführen möchtest."
                    );

                    if (!confirmed) {
                        registryResult.textContent =
                            "Registry-Reparatur abgebrochen. Keine Änderung.";
                        return;
                    }

                    checkRegistry.disabled = true;
                    registryResult.textContent =
                        "Registry-Reparatur wird geprüft und ausgeführt ...";

                    try {
                        const result = await apiRequest(
                            `/sources/${encodeURIComponent(source.id)}/recover-commit`,
                            { method: "POST" }
                        );
                        showToast(
                            `Registry-Commit repariert: ${result.head_commit}`
                        );
                        await loadSources();
                    } catch (error) {
                        registryResult.textContent =
                            `Registry-Reparatur fehlgeschlagen: ${error.message}. `
                            + "Bitte Git-Stand und Registry erneut prüfen.";
                    } finally {
                        checkRegistry.disabled = false;
                    }
                });

                actions.append(checkRegistry, repairRegistry);
                info.appendChild(registryResult);
            }

            actions.append(type, remove);
            item.append(info, actions);
            container.appendChild(item);
        });
    } catch (error) {
        container.replaceChildren();
        const message = document.createElement("p");
        message.className = "source-form-message";
        message.textContent = `Could not load sources: ${error.message}`;
        container.appendChild(message);
        setText("sources-count", "ERROR");
    }
}

async function loadRepositoryOptions() {
    const select = $("#source-repository");
    if (!select) return;

    select.replaceChildren();

    try {
        const options = await apiRequest("/sources/options");
        state.repositorySources = Array.isArray(options) ? options : [];

        const defaultOption = document.createElement("option");
        defaultOption.value = "";
        defaultOption.textContent = "Select a Git repository...";
        select.appendChild(defaultOption);

        state.repositorySources.forEach((source) => {
            const option = document.createElement("option");
            option.value = source.key;
            option.textContent = source.name;
            select.appendChild(option);
        });

        const customOption = document.createElement("option");
        customOption.value = "__custom__";
        customOption.textContent = "Custom Git URL...";
        select.appendChild(customOption);

        if (state.repositorySources.some((source) => source.key === "default")) {
            select.value = "default";
        }

        try {
            const settings = await apiRequest("/settings/source");
            if (state.repositorySources.some((source) => source.key === settings.source_key)) {
                select.value = settings.source_key;
            }

            const revisionInput = $('#source-form [name="revision"]');
            if (revisionInput && settings.revision) {
                revisionInput.value = settings.revision === "HEAD"
                    ? ""
                    : settings.revision;
            }
        } catch (settingsError) {
            console.warn("Could not load default source settings:", settingsError);
        }
    } catch (error) {
        state.repositorySources = [];
        const option = document.createElement("option");
        option.value = "__custom__";
        option.textContent = "Repository catalog unavailable – enter URL manually";
        select.appendChild(option);
        console.error("Could not load repository catalog:", error);
    }

    updateSourceFormFields();
}

function updateSourceFormFields() {
    const type = $("#source-type")?.value;
    const repositoryField = $("#source-repository-field");
    const repositorySelect = $("#source-repository");
    const urlField = $("#source-url-field");
    const pathField = $("#source-path-field");
    const urlInput = $('#source-form [name="url"]');
    const pathInput = $('#source-form [name="local_path"]');

    const selectedRepository = repositorySelect?.value || "";
    const customGitUrl = type === "git" && selectedRepository === "__custom__";
    const selectedRepositorySource = state.repositorySources.some(
        (source) => source.key === selectedRepository
    );
    const showManualUrl = type === "svn" || customGitUrl;

    if (repositoryField) repositoryField.hidden = type !== "git";
    if (urlField) urlField.hidden = type === "local" || (type === "git" && !customGitUrl);
    if (pathField) pathField.hidden = type !== "local";

    if (urlInput) {
        urlInput.required = type === "svn" || customGitUrl;
        if (type === "git" && selectedRepositorySource) {
            const source = state.repositorySources.find(
                (item) => item.key === selectedRepository
            );
            urlInput.value = source?.url || "";
        } else if (type === "local") {
            urlInput.value = "";
        }
    }

    if (pathInput) pathInput.required = type === "local";
}

function initializeSources() {
    const form = $("#source-form");
    const panel = $("#source-form-panel");

    $("#show-source-form")?.addEventListener("click", async () => {
        if (panel) panel.hidden = false;
        if ($("#source-type")?.value === "git" && state.repositorySources.length === 0) {
            await loadRepositoryOptions();
        }
        updateSourceFormFields();
        form?.querySelector('[name="name"]')?.focus();
    });

    $("#cancel-source-form")?.addEventListener("click", () => {
        if (panel) panel.hidden = true;
        form?.reset();
        updateSourceFormFields();
        setText("source-form-message", "");
    });

    $("#source-type")?.addEventListener("change", async () => {
        if ($("#source-type")?.value === "git" && state.repositorySources.length === 0) {
            await loadRepositoryOptions();
        }
        updateSourceFormFields();
    });

    $("#source-repository")?.addEventListener("change", updateSourceFormFields);
    $("#refresh-sources")?.addEventListener("click", loadSources);

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();

        const values = new FormData(form);
        const sourceType = String(values.get("source_type"));
        const payload = {
            name: String(values.get("name") || "").trim(),
            source_type: sourceType,
            revision: String(values.get("revision") || "").trim() || null
        };

        if (sourceType === "local") {
            payload.local_path = String(values.get("local_path") || "").trim();
        } else if (sourceType === "git") {
            const selectedKey = String(values.get("source_repository") || "");
            const selectedSource = state.repositorySources.find(
                (source) => source.key === selectedKey
            );

            if (selectedSource) {
                payload.url = selectedSource.url;
                payload.source_origin = selectedSource.origin;
                payload.source_key = selectedSource.key;
            } else {
                payload.url = String(values.get("url") || "").trim();
                payload.source_origin = "manual";
                payload.source_key = null;
            }
        } else {
            payload.url = String(values.get("url") || "").trim();
            payload.source_origin = "manual";
        }

        const message = $("#source-form-message");
        if (message) message.textContent = "Registering source...";

        const submit = form.querySelector('[type="submit"]');
        if (submit) submit.disabled = true;

        try {
            await apiRequest("/sources", {
                method: "POST",
                body: JSON.stringify(payload)
            });

            form.reset();
            updateSourceFormFields();
            if (panel) panel.hidden = true;
            if (message) message.textContent = "";
            showToast(`Source "${payload.name}" registered.`);
            await loadSources();
        } catch (error) {
            if (message) message.textContent = `Registration failed: ${error.message}`;
        } finally {
            if (submit) submit.disabled = false;
        }
    });

    updateSourceFormFields();
}


async function loadSourceSettings() {
    const select = $("#settings-source-key");
    const revision = $("#settings-source-revision");
    const message = $("#source-settings-message");
    if (!select || !revision) return;

    if (message) message.textContent = "Loading source settings...";

    try {
        const [options, settings] = await Promise.all([
            apiRequest("/sources/options"),
            apiRequest("/settings/source")
        ]);

        const sources = Array.isArray(options) ? options : [];
        select.replaceChildren();

        sources.forEach((source) => {
            const option = document.createElement("option");
            option.value = source.key;
            option.textContent = `${source.name} (${source.url})`;
            select.appendChild(option);
        });

        if (!sources.some((source) => source.key === settings.source_key)) {
            throw new Error("Saved repository is not available.");
        }

        select.value = settings.source_key;
        revision.value = settings.revision || "HEAD";
        if (message) message.textContent = "";
    } catch (error) {
        if (message) {
            message.textContent = `Could not load settings: ${error.message}`;
        }
    }
}

function initializeSourceSettings() {
    const form = $("#source-settings-form");
    if (!form) return;

    form.addEventListener("submit", async (event) => {
        event.preventDefault();

        const select = $("#settings-source-key");
        const revision = $("#settings-source-revision");
        const message = $("#source-settings-message");
        const submit = form.querySelector('[type="submit"]');

        const payload = {
            source_key: select.value,
            revision: revision.value.trim() || "HEAD"
        };

        if (submit) submit.disabled = true;
        if (message) message.textContent = "Saving settings...";

        try {
            const saved = await apiRequest("/settings/source", {
                method: "PUT",
                body: JSON.stringify(payload)
            });

            revision.value = saved.revision;
            if (message) {
                message.textContent =
                    "Settings saved. No checkout or update was started.";
            }
            showToast("Default Git source saved.");
        } catch (error) {
            if (message) {
                message.textContent = `Could not save settings: ${error.message}`;
            }
        } finally {
            if (submit) submit.disabled = false;
        }
    });
}


/* S3 preferences: configuration only, no execution actions. */

const nitroSettingsState = {
    schema: null,
    saved: null,
    generalInputs: new Map(),
    featureInputs: new Map(),
    busy: false,
    dirty: false
};

function nitroSettingsElement(id) {
    return document.getElementById(id);
}

function nitroSettingsMessage(message) {
    nitroSettingsElement("nitro-settings-message").textContent = message;
}

function nitroSettingsBusy(busy) {
    nitroSettingsState.busy = busy;

    nitroSettingsElement("nitro-settings-fields").disabled =
        busy || !nitroSettingsState.saved;

    nitroSettingsElement("nitro-settings-reload").disabled = busy;
}

function nitroSettingsFillSelect(select, values, selected) {
    select.replaceChildren();

    for (const value of values) {
        const option = document.createElement("option");

        option.value = value;
        option.textContent = value;

        select.appendChild(option);
    }

    if (!values.includes(selected)) {
        throw new Error("Saved option is not supported.");
    }

    select.value = selected;
}

function nitroSettingsSyncControls() {
    nitroSettingsElement("nitro-upx-level").disabled =
        !nitroSettingsElement("nitro-upx-enabled").checked;

    const custom =
        nitroSettingsElement("nitro-custom-features").checked;

    for (const group of nitroSettingsState.featureInputs.values()) {
        for (const input of group.values()) {
            input.disabled = !custom;
        }
    }
}

function nitroSettingsRender(schema, preferences) {

    const general = nitroSettingsElement("nitro-general-options");
    const features = nitroSettingsElement("nitro-feature-options");

    general.replaceChildren();
    features.replaceChildren();

    nitroSettingsState.generalInputs.clear();
    nitroSettingsState.featureInputs.clear();

    nitroSettingsFillSelect(
        nitroSettingsElement("nitro-compiler"),
        schema.compiler.options,
        preferences.build.compiler_option
    );

    nitroSettingsFillSelect(
        nitroSettingsElement("nitro-upx-level"),
        schema.upx.levels,
        preferences.build.upx_level
    );

    nitroSettingsElement("nitro-upx-enabled").checked =
        preferences.build.upx_enabled;

    nitroSettingsElement("nitro-max-cpus").value =
        preferences.build.max_cpus;

    for (const [key, value] of Object.entries(preferences.general)) {

        const field = document.createElement("div");
        field.className = "form-field";

        const label = document.createElement("label");
        const input = document.createElement("input");

        input.id = `nitro-general-${nitroSettingsState.generalInputs.size}`;

        label.htmlFor = input.id;
        label.textContent = key;

        if (typeof value === "boolean") {
            input.type = "checkbox";
            input.checked = value;
        } else if (typeof value === "number") {
            input.type = "number";
            input.step = "1";
            input.required = true;
            input.value = String(value);
        } else if (typeof value === "string") {
            input.type = "text";
            input.value = value;
        } else {
            throw new Error("Unsupported general setting type.");
        }

        field.append(label, input);
        general.appendChild(field);

        nitroSettingsState.generalInputs.set(key, {
            input,
            type: typeof value
        });
    }

    const custom = preferences.features !== null;

    nitroSettingsElement("nitro-custom-features").checked = custom;

    for (const [group, names] of Object.entries(schema.feature_groups)) {

        const section = document.createElement("details");
        const summary = document.createElement("summary");

        summary.textContent = `${group} (${names.length})`;

        section.appendChild(summary);

        const groupInputs = new Map();

        for (const name of names) {

            const field = document.createElement("div");
            field.className = "form-field";

            const label = document.createElement("label");
            const input = document.createElement("input");

            input.type = "checkbox";

            input.checked = custom &&
                (preferences.features[group] || []).includes(name);

            label.append(
                input,
                document.createTextNode(` ${name}`)
            );

            field.appendChild(label);
            section.appendChild(field);

            groupInputs.set(name, input);
        }

        nitroSettingsState.featureInputs.set(group, groupInputs);

        features.appendChild(section);
    }

    nitroSettingsSyncControls();
}

function nitroSettingsPayload() {

    if (!nitroSettingsState.saved || !nitroSettingsState.schema) {
        throw new Error("Settings have not been loaded.");
    }

    const cpus = Number(
        nitroSettingsElement("nitro-max-cpus").value
    );

    if (!Number.isSafeInteger(cpus) || cpus < 1) {
        throw new Error("Invalid maximum CPU count.");
    }

    const general = Object.create(null);

    for (const [key, record] of nitroSettingsState.generalInputs) {

        if (record.type === "boolean") {
            general[key] = record.input.checked;

        } else if (record.type === "number") {

            const value = Number(record.input.value);

            if (
                record.input.value.trim() === "" ||
                !Number.isSafeInteger(value)
            ) {
                throw new Error(`Invalid setting: ${key}`);
            }

            general[key] = value;

        } else {
            general[key] = record.input.value;
        }
    }

    let features = null;

    if (nitroSettingsElement("nitro-custom-features").checked) {

        features = Object.create(null);

        for (const [group, inputs] of nitroSettingsState.featureInputs) {

            features[group] = [];

            for (const [name, input] of inputs) {

                if (input.checked) {
                    features[group].push(name);
                }
            }
        }
    }

    return {
        schema_version: 1,

        build: {
            upx_enabled:
                nitroSettingsElement("nitro-upx-enabled").checked,

            upx_level:
                nitroSettingsElement("nitro-upx-level").value,

            compiler_option:
                nitroSettingsElement("nitro-compiler").value,

            max_cpus: cpus
        },

        general,
        features
    };
}

async function loadS3Settings(force = false) {

    if (!nitroSettingsElement("nitro-settings-form")) return;
    if (nitroSettingsState.busy) return;

    if (nitroSettingsState.dirty && !force) return;

    if (
        force &&
        nitroSettingsState.dirty &&
        !window.confirm("Discard unsaved Nitro settings?")
    ) {
        return;
    }

    nitroSettingsBusy(true);
    nitroSettingsMessage("Loading Nitro settings...");

    try {

        const [schema, preferences] = await Promise.all([
            apiRequest("/settings/nitro/schema"),
            apiRequest("/settings/nitro")
        ]);

        if (preferences.schema_version !== 1) {
            throw new Error("Unsupported preferences schema.");
        }

        nitroSettingsRender(schema, preferences);

        nitroSettingsState.schema = schema;
        nitroSettingsState.saved = preferences;
        nitroSettingsState.dirty = false;

        nitroSettingsMessage("Saved Nitro settings loaded.");

    } catch (error) {

        nitroSettingsState.schema = null;
        nitroSettingsState.saved = null;

        nitroSettingsMessage(
            `Could not load Nitro settings: ${error.message}`
        );

    } finally {
        nitroSettingsBusy(false);
    }
}

function initializeS3Settings() {

    const form = nitroSettingsElement("nitro-settings-form");

    if (!form || form.dataset.initialized === "true") return;

    form.dataset.initialized = "true";

    form.addEventListener("input", () => {
        nitroSettingsState.dirty = true;
    });

    form.addEventListener("change", () => {
        nitroSettingsState.dirty = true;
        nitroSettingsSyncControls();
    });

    nitroSettingsElement("nitro-settings-reload").addEventListener(
        "click",
        () => loadS3Settings(true)
    );

    form.addEventListener("submit", async (event) => {

        event.preventDefault();

        if (nitroSettingsState.busy || !nitroSettingsState.saved) {
            return;
        }

        try {

            const payload = nitroSettingsPayload();

            if (
                nitroSettingsState.saved.features === null &&
                payload.features !== null
            ) {
                if (!window.confirm(
                    "Use custom OSCam feature selection? " +
                    "Unchecked features will be excluded " +
                    "when future build integration is enabled."
                )) {
                    return;
                }
            }

            nitroSettingsBusy(true);
            nitroSettingsMessage("Saving Nitro settings...");

            const saved = await apiRequest("/settings/nitro", {
                method: "PUT",
                body: JSON.stringify(payload)
            });

            nitroSettingsRender(nitroSettingsState.schema, saved);

            nitroSettingsState.saved = saved;
            nitroSettingsState.dirty = false;

            nitroSettingsMessage(
                "Nitro settings saved. No build was started."
            );

        } catch (error) {

            nitroSettingsMessage(
                `Could not save Nitro settings: ${error.message}`
            );

        } finally {
            nitroSettingsBusy(false);
        }
    });
}


function navigate(page) {
    state.currentPage = page;

    const pageContainer = $(".page-container");
    const activeView = {
        sources: "sources-view",
        toolchains: "toolchains-view",
        settings: "settings-view",
        builds: "builds-view",
        configuration: "configuration-view",
        recovery: "recovery-view",
        patches: "patches-view",
        profiles: "patches-view"
    }[page];

    if (pageContainer) {
        Array.from(pageContainer.children).forEach((element) => {
            if (["sources-view", "toolchains-view", "settings-view", "patches-view", "builds-view", "configuration-view", "recovery-view"].includes(element.id)) {
                element.hidden = element.id !== activeView;
            } else {
                element.hidden = Boolean(activeView);
            }
        });
    }

    document.querySelectorAll("[data-page]").forEach((element) => {
        element.classList.toggle("active", element.dataset.page === page);
    });

    setText(
        "breadcrumb-current",
        page.charAt(0).toUpperCase() + page.slice(1)
    );

    const sidebar = $("#sidebar");
    if (sidebar) sidebar.classList.remove("mobile-open");

    window.location.hash = page;

    window.recoveryCenter.setVisible(page === "recovery");

    if (page === "dashboard") refreshDashboard();
    if (page === "sources") loadSources();
    if (page === "toolchains") {
        loadToolchains();
        loadBuildTemplates();
    }
    if (page === "settings") {
        loadSourceSettings();
        loadS3Settings();
    }
    if (page === "builds") window.buildCenter.refresh();
    if (page === "configuration") window.configurationStudio.refresh();
    if (page === "patches" || page === "profiles") {
        window.patchCenter.refresh();
    }
}

function initializeNavigation() {
    window.recoveryCenter.initialize();
    window.patchCenter.initialize();
    window.buildCenter.initialize();
    window.configurationStudio.initialize();

    document.querySelectorAll('[data-action="new-build"]').forEach(element => {
        element.addEventListener("click", () => navigate("builds"));
    });

    document.querySelectorAll('a[href="#builds"]:not([data-page])').forEach(element => {
        element.addEventListener("click", event => {
            event.preventDefault();
            navigate("builds");
        });
    });
    document.querySelectorAll('[data-action="patches"]').forEach(element => {
        element.addEventListener("click", () => navigate("patches"));
    });
    initializeSources();
    initializeSourceSettings();
    initializeS3Settings();

    document.querySelectorAll('[data-action="toolchains"]').forEach((element) => {
        element.addEventListener("click", () => navigate("toolchains"));
    });

    const speedyCheckUpdates = $("#speedy-check-updates");

    if (speedyCheckUpdates) {
        speedyCheckUpdates.addEventListener(
            "click", loadSpeedyUpdates
        );
    }

    const refreshToolchains = $("#refresh-toolchains");
    if (refreshToolchains) {
        refreshToolchains.addEventListener("click", loadToolchains);
    }
    document.querySelectorAll("[data-page]").forEach((element) => {
        element.addEventListener("click", (event) => {
            event.preventDefault();
            navigate(element.dataset.page);
        });
    });

    const refresh = $("#refresh-dashboard");
    if (refresh) {
        refresh.addEventListener("click", refreshDashboard);
    }

    const systemCheck = $("#run-system-check");
    if (systemCheck) {
        systemCheck.addEventListener("click", loadSystem);
    }

    const menu = $("#mobile-menu");
    if (menu) {
        menu.addEventListener("click", () => {
            $("#sidebar")?.classList.toggle("mobile-open");
        });
    }
}


async function resolveS3StartupPage() {
    const initialHash = window.location.hash;

    if (initialHash) {
        return initialHash.replace("#", "") || "dashboard";
    }

    try {
        const preferences = await apiRequest("/settings/nitro");

        // A navigation performed during loading takes precedence.
        if (window.location.hash !== initialHash) {
            return null;
        }

        if (state.currentPage !== "dashboard") {
            return null;
        }

        if (preferences?.general?.DIRECTMENU === 1) {
            return "builds";
        }
    } catch (error) {
        console.warn(
            "Could not load S3 startup preference:",
            error
        );
    }

    return null;
}

async function initializeApp() {
    initializeNavigation();

    await initializeLanguage();
    await refreshDashboard();

    const page = await resolveS3StartupPage();

    if (page && page !== "dashboard") {
        navigate(page);
    }

    console.info("Speedy OSCam Build initialized.");
}

document.addEventListener("DOMContentLoaded", initializeApp);
