(() => {
    const panel = document.getElementById("next-year-forecast");
    if (!panel) return;

    const apiRoot = panel.dataset.apiRoot;
    const status = document.getElementById("ml-status");
    const modelSelect = document.getElementById("ml-model");
    const unitSelect = document.getElementById("ml-unit");
    const pollutantSelect = document.getElementById("ml-pollutant");
    let sensitivityChart;

    const numberFormat = new Intl.NumberFormat(undefined, {
        maximumFractionDigits: 2,
    });

    function showStatus(message, isError = false, target = status) {
        target.textContent = message;
        target.classList.toggle("ml-warning", isError);
    }

    async function requestJson(path, options) {
        const response = await fetch(`${apiRoot}${path}`, options);
        let body;
        try {
            body = await response.json();
        } catch {
            throw new Error(`The server returned an unreadable response (${response.status}).`);
        }
        if (!response.ok) {
            throw new Error(body.error || `Request failed (${response.status}).`);
        }
        return body;
    }

    function baselineInputs() {
        const form = document.getElementById("ml-baseline-form");
        const values = new FormData(form);
        const baseline = {};
        for (const key of [
            "gross_load", "heat_input", "operating_time",
            "co2_mass_prev", "so2_mass_prev", "nox_mass_prev",
        ]) {
            const value = values.get(key).trim();
            baseline[key] = value === "" ? null : Number(value);
        }
        for (const key of ["primary_fuel", "unit_type", "state"]) {
            baseline[key] = values.get(key).trim() || null;
        }
        return baseline;
    }

    async function postJson(path, body) {
        return requestJson(path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
    }

    function formatNumber(value) {
        return value === null || value === undefined || !Number.isFinite(Number(value))
            ? "—"
            : numberFormat.format(Number(value));
    }

    function renderMetrics(models, persistence) {
        const body = document.querySelector("#ml-metrics tbody");
        body.replaceChildren();
        modelSelect.replaceChildren();
        for (const model of models) {
            const row = document.createElement("tr");
            const values = [
                model.label,
                model.metrics.validation.mae,
                model.test_year,
                model.metrics.test.mae,
                model.metrics.test.rmse,
                model.metrics.test.r2,
            ];
            for (const [index, value] of values.entries()) {
                const cell = document.createElement("td");
                cell.textContent = typeof value === "number" && index !== 2
                    ? formatNumber(value)
                    : String(value);
                row.append(cell);
            }
            body.append(row);

            const option = document.createElement("option");
            option.value = model.name;
            option.textContent = model.label;
            modelSelect.append(option);
        }
        if (models.length && persistence) {
            const row = document.createElement("tr");
            const values = [
                `Persistence (last-year ${pollutantSelect.selectedOptions[0].textContent})`,
                persistence.validation.mae,
                models[0].test_year,
                persistence.test.mae,
                persistence.test.rmse,
                persistence.test.r2,
            ];
            for (const [index, value] of values.entries()) {
                const cell = document.createElement("td");
                cell.textContent = typeof value === "number" && index !== 2
                    ? formatNumber(value)
                    : String(value);
                row.append(cell);
            }
            body.append(row);
        }
        const states = models[0]?.training_states;
        if (states?.length) {
            document.getElementById("ml-model-description").dataset.trainingStates =
                states.join(", ");
        }
        if (models.length) {
            document.querySelectorAll(
                "#ml-baseline-form button, #ml-sensitivity-form button, #ml-run-scenarios"
            ).forEach(button => { button.disabled = false; });
            const ridge = models.find(model => model.name === "ridge");
            if (ridge) modelSelect.value = ridge.name;
            const year = models[0].test_year;
            document.getElementById("ml-model-description").textContent =
                `Test metrics are for target year ${year}; validation uses ${models[0].validation_year}. `
                + `Training target years: ${models[0].train_target_years.join("–")}. `
                + `States included: ${states?.join(", ") || "not recorded"}.`;
        }
    }

    async function loadMetrics() {
        const buttons = document.querySelectorAll(
            "#ml-baseline-form button, #ml-sensitivity-form button, #ml-run-scenarios"
        );
        buttons.forEach(button => { button.disabled = true; });
        modelSelect.replaceChildren();
        document.querySelector("#ml-metrics tbody").replaceChildren();
        document.getElementById("ml-model-description").textContent = "";
        document.getElementById("ml-predictions").replaceChildren();
        document.getElementById("ml-scenarios").replaceChildren();
        document.getElementById("ml-sensitivity-message").textContent = "";
        if (sensitivityChart) {
            sensitivityChart.destroy();
            sensitivityChart = null;
        }
        showStatus(`Loading ${pollutantSelect.selectedOptions[0].textContent} models…`);
        try {
            const pollutant = encodeURIComponent(pollutantSelect.value);
            const result = await requestJson(`/metrics?pollutant=${pollutant}`);
            renderMetrics(result.models, result.persistence);
            if (!result.models.length) {
                throw new Error(`No trained ${result.pollutant_label} models. Run python train_models.py.`);
            }
            showStatus(`${result.pollutant_label} models are ready.`);
        } catch (error) {
            modelSelect.replaceChildren();
            document.querySelector("#ml-metrics tbody").replaceChildren();
            document.getElementById("ml-model-description").textContent =
                "Validation metrics are unavailable until this pollutant has been trained.";
            showStatus(error.message, true);
        }
    }

    function renderPredictions(predictions, pollutantLabel) {
        const container = document.getElementById("ml-predictions");
        container.replaceChildren();
        for (const [name, prediction] of Object.entries(predictions)) {
            const card = document.createElement("div");
            card.className = "ml-result";
            const label = modelSelect.querySelector(`option[value="${CSS.escape(name)}"]`)?.textContent || name;
            const title = document.createElement("span");
            title.textContent = `${pollutantLabel} — ${label}`;
            const value = document.createElement("strong");
            value.textContent = `${formatNumber(prediction)} short tons`;
            card.append(title, value);
            container.append(card);
        }
    }

    async function loadStates() {
        const stateSelect = document.getElementById("ml-state");
        const { states } = await requestJson("/states");
        for (const state of states) {
            const option = document.createElement("option");
            option.value = state;
            option.textContent = state;
            stateSelect.append(option);
        }
    }

    async function loadUnits() {
        const state = document.getElementById("ml-state").value;
        unitSelect.replaceChildren();
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = state ? "Select a unit" : "Select a state first";
        unitSelect.append(placeholder);
        unitSelect.disabled = !state;
        if (!state) return;

        const { units } = await requestJson(`/units?state=${encodeURIComponent(state)}`);
        for (const unit of units) {
            const option = document.createElement("option");
            option.value = unit.id;
            option.textContent = unit.label;
            unitSelect.append(option);
        }
        if (!units.length) placeholder.textContent = "No units with annual records found";
    }

    async function loadUnitBaseline() {
        const unitId = unitSelect.value;
        if (!unitId) return;
        const baseline = await requestJson(`/baseline?unit_id=${encodeURIComponent(unitId)}`);
        const form = document.getElementById("ml-baseline-form");
        for (const [key, value] of Object.entries(baseline.inputs)) {
            const input = form.elements.namedItem(key);
            if (input) input.value = value ?? "";
        }
        document.getElementById("ml-unit-label").textContent =
            `${baseline.label} — observed ${baseline.observed_year}; predicting ${baseline.predicted_year}.`;
        showStatus("Latest annual values loaded. Edit inputs if you want to test a different case.");
    }

    document.getElementById("ml-state").addEventListener("change", async () => {
        try {
            await loadUnits();
        } catch (error) {
            showStatus(error.message, true);
        }
    });

    unitSelect.addEventListener("change", async () => {
        try {
            await loadUnitBaseline();
        } catch (error) {
            showStatus(error.message, true);
        }
    });

    document.getElementById("ml-baseline-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        showStatus("Calculating predictions…");
        try {
            const { predictions, pollutant_label: pollutantLabel } = await postJson("/predict", {
                baseline: baselineInputs(),
                pollutant: pollutantSelect.value,
            });
            renderPredictions(predictions, pollutantLabel);
            showStatus(`${pollutantLabel} predictions use the models' most recent training run.`);
        } catch (error) {
            showStatus(error.message, true);
        }
    });

    document.getElementById("ml-sensitivity-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const message = document.getElementById("ml-sensitivity-message");
        showStatus("Running sensitivity analysis…", false, message);
        const minimum = document.getElementById("ml-min").value;
        const maximum = document.getElementById("ml-max").value;
        const steps = Number(document.getElementById("ml-steps").value) || 25;
        try {
            const result = await postJson("/sensitivity", {
                model: modelSelect.value,
                pollutant: pollutantSelect.value,
                baseline: baselineInputs(),
                variable: document.getElementById("ml-variable").value,
                min: minimum === "" ? null : Number(minimum),
                max: maximum === "" ? null : Number(maximum),
                steps,
            });
            if (sensitivityChart) sensitivityChart.destroy();
            if (typeof Chart === "undefined") {
                throw new Error("The chart library did not load. Check your network connection.");
            }
            sensitivityChart = new Chart(document.getElementById("ml-sensitivity-chart"), {
                type: "line",
                data: {
                    labels: result.points.map(point => formatNumber(point.input)),
                    datasets: [{
                        label: `Predicted ${result.metadata.pollutant_label} (short tons) — ${result.label}`,
                        data: result.points.map(point => point.prediction),
                        borderColor: "#2d71bd",
                        backgroundColor: "rgba(45, 113, 189, 0.12)",
                        pointBackgroundColor: result.points.map(point =>
                            point.out_of_range ? "#c56a00" : "#2d71bd"),
                        fill: true,
                        tension: 0.2,
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    scales: {
                        x: { title: { display: true, text: `${result.label} (${result.unit})` } },
                        y: {
                            title: {
                                display: true,
                                text: `Predicted ${result.metadata.pollutant_label} (short tons)`,
                            },
                        },
                    },
                },
            });
            const outside = result.points.filter(point => point.out_of_range).length;
            showStatus(
                outside
                    ? `${outside} point(s) are outside the training range; interpret extrapolations cautiously.`
                    : "All tested values are within the training range.",
                Boolean(outside),
                message
            );
        } catch (error) {
            showStatus(error.message, true, message);
        }
    });

    document.getElementById("ml-run-scenarios").addEventListener("click", async () => {
        const container = document.getElementById("ml-scenarios");
        showStatus("Comparing scenarios…");
        try {
            const result = await postJson("/scenarios", {
                model: modelSelect.value,
                pollutant: pollutantSelect.value,
                baseline: baselineInputs(),
            });
            const table = document.createElement("table");
            const head = document.createElement("thead");
            const header = document.createElement("tr");
            for (const text of [
                "Scenario",
                `Predicted ${result.metadata.pollutant_label} (short tons)`,
                "Change (short tons)",
                "Change (%)",
                "Warnings",
            ]) {
                const cell = document.createElement("th");
                cell.textContent = text;
                header.append(cell);
            }
            head.append(header);
            table.append(head);
            const body = document.createElement("tbody");
            for (const scenario of result.scenarios) {
                const row = document.createElement("tr");
                const cells = [
                    scenario.name,
                    formatNumber(scenario.prediction),
                    formatNumber(scenario.abs_change),
                    scenario.pct_change === null ? "—" : `${formatNumber(scenario.pct_change)}%`,
                    scenario.warnings.join(" "),
                ];
                for (const text of cells) {
                    const cell = document.createElement("td");
                    cell.textContent = text;
                    row.append(cell);
                }
                body.append(row);
            }
            table.append(body);
            container.replaceChildren(table);
            showStatus("Scenario predictions are relative to the current input baseline.");
        } catch (error) {
            showStatus(error.message, true);
        }
    });

    pollutantSelect.addEventListener("change", loadMetrics);
    loadStates().catch(error => showStatus(error.message, true));
    loadMetrics();
})();
