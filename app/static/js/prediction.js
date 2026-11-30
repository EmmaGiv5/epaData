(() => {
    const app = document.getElementById("prediction-app");
    if (!app) return;

    const form = document.getElementById("prediction-form");
    const stateSelect = document.getElementById("prediction-state");
    const modelSelect = document.getElementById("prediction-model");
    const status = document.getElementById("prediction-status");
    const resultsBody = document.getElementById("prediction-results");
    const analysisForm = document.getElementById("analysis-form");
    const analysisStatus = document.getElementById("analysis-status");
    const analysisResults = document.getElementById("analysis-results");
    const analysisFindings = document.getElementById("analysis-findings");
    const historyBody = document.getElementById("history-results");
    const sensitivityBody = document.getElementById("sensitivity-results");
    const expectedStates = app.dataset.states.split(",").filter(Boolean);
    const predictionChartButton = document.getElementById("show-prediction-chart");
    const exportPredictionButton = document.getElementById("export-prediction-results");
    const predictionChartWrap = document.getElementById("prediction-chart-wrap");
    const sensitivityChartButton = document.getElementById("show-sensitivity-chart");
    const sensitivityChartWrap = document.getElementById("sensitivity-chart-wrap");
    let predictionChart;
    let sensitivityChart;
    let availableForecasts = [];
    let predictionAvailable = false;
    let availableAnalysis = null;

    const pageStateKey = "epaPredictionPageState";

    function savePageState() {
        sessionStorage.setItem(pageStateKey, JSON.stringify({
            state: stateSelect.value,
            model: modelSelect.value,
            predictionRows: resultsBody.innerHTML,
            predictionStatus: status.textContent,
            predictionError: status.getAttribute("aria-invalid"),
            predictionAvailable,
            availableForecasts,
            historyRows: historyBody.innerHTML,
            sensitivityRows: sensitivityBody.innerHTML,
            findings: analysisFindings.innerHTML,
            analysisStatus: analysisStatus.textContent,
            analysisError: analysisStatus.getAttribute("aria-invalid"),
            analysisHidden: analysisResults.hidden,
            availableAnalysis,
            variation: document.getElementById("analysis-variation").value,
            steps: document.getElementById("analysis-steps").value
        }));
    }

    function restorePageState() {
        let saved;
        try {
            saved = JSON.parse(sessionStorage.getItem(pageStateKey) || "null");
        } catch {
            saved = null;
        }
        if (!saved) return;
        stateSelect.value = saved.state || "";
        modelSelect.value = saved.model || modelSelect.value;
        resultsBody.innerHTML = saved.predictionRows || "";
        status.textContent = saved.predictionStatus || "";
        status.setAttribute("aria-invalid", saved.predictionError || "false");
        predictionAvailable = Boolean(saved.predictionAvailable);
        availableForecasts = saved.availableForecasts || [];
        predictionChartButton.hidden = !predictionAvailable || !availableForecasts.length;
        exportPredictionButton.hidden = !predictionAvailable || !availableForecasts.length;
        historyBody.innerHTML = saved.historyRows || "";
        sensitivityBody.innerHTML = saved.sensitivityRows || "";
        analysisFindings.innerHTML = saved.findings || "";
        analysisStatus.textContent = saved.analysisStatus || "";
        analysisStatus.setAttribute("aria-invalid", saved.analysisError || "false");
        analysisResults.hidden = saved.analysisHidden !== false;
        availableAnalysis = saved.availableAnalysis || null;
        sensitivityChartButton.hidden = !availableAnalysis;
        document.getElementById("analysis-variation").value = saved.variation || "20";
        document.getElementById("analysis-steps").value = saved.steps || "5";
    }

    const numberFormat = new Intl.NumberFormat(undefined, {
        maximumFractionDigits: 2,
    });

    function showStatus(message, isError = false) {
        status.textContent = message;
        status.setAttribute("aria-invalid", String(isError));
    }

    function formatNumber(value) {
        const number = Number(value);
        return value === null || value === undefined || !Number.isFinite(number)
            ? "—"
            : numberFormat.format(number);
    }

    function formatPercent(value) {
        return value === null || value === undefined || !Number.isFinite(Number(value))
            ? "—"
            : `${formatNumber(value)}%`;
    }

    function appendCells(body, values) {
        const row = document.createElement("tr");
        for (const value of values) {
            const cell = document.createElement("td");
            cell.textContent = String(value);
            row.append(cell);
        }
        body.append(row);
    }

    function addFinding(category, text, tone) {
        const card = document.createElement("article");
        card.className = `finding-card finding-card--${tone}`;
        const heading = document.createElement("h4");
        heading.textContent = category;
        const description = document.createElement("p");
        description.textContent = text;
        card.append(heading, description);
        analysisFindings.append(card);
    }

    function renderAnalysis(analysis) {
        availableAnalysis = analysis;
        sensitivityChartButton.hidden = false;
        historyBody.replaceChildren();
        sensitivityBody.replaceChildren();
        analysisFindings.replaceChildren();

        const results = analysis.results;
        renderForecasts(
            results.map(result => result.forecast),
            !stateSelect.value,
            false
        );
        const forecastUp = results
            .filter(result => result.forecast.predicted_co2 > result.forecast.latest_co2)
            .map(result => result.forecast.state);
        const forecastDown = results
            .filter(result => result.forecast.predicted_co2 < result.forecast.latest_co2)
            .map(result => result.forecast.state);
        const historicalUp = results
            .filter(result => result.history.net_change_percent > 0)
            .map(result => result.history.state);
        const historicalDown = results
            .filter(result => result.history.net_change_percent < 0)
            .map(result => result.history.state);

        const forecastSummary = [];
        if (forecastUp.length) {
            forecastSummary.push(`Above latest value: ${forecastUp.join(", ")}.`);
        }
        if (forecastDown.length) {
            forecastSummary.push(`Below latest value: ${forecastDown.join(", ")}.`);
        }
        if (!forecastSummary.length) {
            forecastSummary.push("Forecasts match the latest values.");
        }
        addFinding("Forecast outlook", forecastSummary.join(" "), "forecast");

        const historicalSummary = [];
        if (historicalDown.length) {
            historicalSummary.push(`Long-term decline: ${historicalDown.join(", ")}.`);
        }
        if (historicalUp.length) {
            historicalSummary.push(`Long-term increase: ${historicalUp.join(", ")}.`);
        }
        const historicalChanges = results.filter(
            result => result.history.net_change_percent !== null
        );
        if (historicalChanges.length > 1) {
            const greatestDecline = historicalChanges.reduce((lowest, result) =>
                result.history.net_change_percent < lowest.history.net_change_percent
                    ? result
                    : lowest
            );
            const smallestChange = historicalChanges.reduce((highest, result) =>
                result.history.net_change_percent > highest.history.net_change_percent
                    ? result
                    : highest
            );
            historicalSummary.push(
                `Net change ranged from ${formatPercent(greatestDecline.history.net_change_percent)} in ${greatestDecline.history.state} to ${formatPercent(smallestChange.history.net_change_percent)} in ${smallestChange.history.state}.`
            );
        }
        addFinding(
            "Historical trend",
            historicalSummary.join(" ") || "A net trend could not be calculated from the available history.",
            "trend"
        );

        const anomalousObservations = [];
        const insufficientOutlierHistory = [];
        for (const result of results) {
            const { forecast, history, sensitivity } = result;
            const unusual = history.unusual_observations;
            if (!history.outlier_assessment_available) {
                insufficientOutlierHistory.push(history.state);
            }
            anomalousObservations.push(
                ...unusual.map(observation =>
                    `${history.state} ${observation.year}: ${formatPercent(observation.change_percent)}`
                )
            );

            const forecastChangePercent = forecast.latest_co2 > 0
                ? (forecast.predicted_co2 / forecast.latest_co2 - 1) * 100
                : null;
            const unusualText = unusual.length
                ? unusual.map(observation =>
                    `${observation.year}: ${formatPercent(observation.change_percent)}`
                ).join("; ")
                : history.outlier_assessment_available
                    ? "None by the 1.5×IQR rule"
                    : "Insufficient consecutive years";

            appendCells(historyBody, [
                history.state,
                `${history.history_start_year}–${history.history_end_year}`,
                history.history_years,
                formatPercent(history.net_change_percent),
                formatPercent(history.median_annual_change_percent),
                formatPercent(history.latest_annual_change_percent),
                formatPercent(forecastChangePercent),
                unusualText,
            ]);

            const points = sensitivity.points;
            const lowestPoint = points[0];
            const highestPoint = points[points.length - 1];
            const responseChange =
                highestPoint.predicted_co2 - lowestPoint.predicted_co2;
            const predictions = points.map(point => point.predicted_co2);
            const predictionRange =
                Math.max(...predictions) - Math.min(...predictions);
            const nonDecreasing = predictions.every(
                (value, index) => index === 0 || value >= predictions[index - 1] - 0.01
            );
            const nonIncreasing = predictions.every(
                (value, index) => index === 0 || value <= predictions[index - 1] + 0.01
            );
            const responseDescription = predictionRange < 0.01
                ? "little change"
                : nonDecreasing
                    ? "a non-decreasing response"
                    : nonIncreasing
                        ? "a non-increasing response"
                        : "a mixed, non-monotonic response";
            addFinding(
                `Model response · ${forecast.state}`,
                `Across ±${formatPercent(analysis.variation_percent)} input variation, sampled predictions were ${responseDescription}, ranging from ${formatNumber(Math.min(...predictions))} to ${formatNumber(Math.max(...predictions))} short tons. Low-to-high endpoint change: ${formatNumber(responseChange)} short tons.`,
                "sensitivity"
            );

            for (const point of points) {
                appendCells(sensitivityBody, [
                    forecast.state,
                    formatPercent(point.co2_change_percent),
                    formatNumber(point.input_co2),
                    formatNumber(point.predicted_co2),
                    formatNumber(point.prediction_change),
                ]);
            }
        }

        if (anomalousObservations.length) {
            addFinding(
                "Unusual observations",
                `Review these year-over-year changes: ${anomalousObservations.join("; ")}.`,
                "outlier"
            );
        } else if (!insufficientOutlierHistory.length) {
            addFinding(
                "Unusual observations",
                "No historical annual changes fall outside the 1.5×IQR fences.",
                "neutral"
            );
        }
        if (insufficientOutlierHistory.length) {
            addFinding(
                "Unusual observations",
                `Too few consecutive annual changes for an outlier assessment: ${insufficientOutlierHistory.join(", ")}.`,
                "neutral"
            );
        }

        analysisResults.hidden = false;
        analysisStatus.textContent =
            `Analysis complete for ${results.length} state(s) using ${modelSelect.selectedOptions[0].textContent}.`;
        analysisStatus.setAttribute("aria-invalid", "false");
    }

    function appendRow(forecast) {
        const row = document.createElement("tr");
        const change = forecast.latest_co2 === undefined
            ? null
            : forecast.predicted_co2 - forecast.latest_co2;
        const values = [
            forecast.state,
            forecast.latest_year ?? "—",
            formatNumber(forecast.latest_co2),
            forecast.target_year ?? "—",
            formatNumber(forecast.predicted_co2),
            formatNumber(change),
        ];

        for (const value of values) {
            const cell = document.createElement("td");
            cell.textContent = String(value);
            row.append(cell);
        }
        resultsBody.append(row);
    }

    function renderForecasts(forecasts, allStates, showChartButton = false) {
        availableForecasts = forecasts;
        if (showChartButton) {
            predictionChartButton.hidden = !predictionAvailable || forecasts.length === 0;
        }
        const forecastsByState = new Map(
            forecasts.map(forecast => [forecast.state, forecast])
        );
        const displayStates = allStates ? expectedStates : [stateSelect.value];
        const missingStates = [];
        resultsBody.replaceChildren();

        for (const state of displayStates) {
            const forecast = forecastsByState.get(state);
            if (forecast) {
                appendRow(forecast);
            } else {
                missingStates.push(state);
                appendRow({ state });
            }
        }

        if (missingStates.length) {
            showStatus(
                `No forecast data is available for: ${missingStates.join(", ")}.`,
                true
            );
            return;
        }

        const year = forecasts[0]?.target_year;
        showStatus(
            allStates
                ? `Forecasts ready for all five states${year ? ` for ${year}` : ""}.`
                : `Forecast ready for ${stateSelect.value}${year ? ` for ${year}` : ""}.`
        );
    }

    exportPredictionButton.addEventListener("click", () => {
        if (!availableForecasts.length) return;
        const metadata = [
            ["Analysis", "State CO2 forecast"],
            ["Analysis date (UTC)", new Date().toISOString()],
            ["Dataset", "Latest annual state-level CO2 records"],
            ["Selected state", stateSelect.value || "All five states"],
            ["Model", modelSelect.value],
            ["Features", "State identity and latest annual CO2"],
            ["Training/testing periods", "See model evaluation metadata"],
            ["Pipeline version", "See configured model pipeline version"]
        ];
        const cell = value => '"' + String(value ?? "").replace(/"/g, '""') + '"' ;
        const headers = ["State", "Latest data year", "Latest CO2 (short tons)", "Forecast year", "Predicted CO2 (short tons)"];
        const rows = availableForecasts.map(item => [item.state, item.latest_year, item.latest_co2, item.target_year, item.predicted_co2]);
        const csv = [...metadata, [], headers, ...rows].map(row => row.map(cell).join(",")).join("\r\n");
        const blob = new Blob(["\uFEFF" + csv], {type:"text/csv;charset=utf-8"});
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = "state-co2-forecast.csv";
        link.click();
        URL.revokeObjectURL(url);
    });

    document.getElementById("export-analysis-results").addEventListener("click", () => {
        if (!historyBody.rows.length && !sensitivityBody.rows.length) return;
        const cell = value => '"' + String(value ?? "").replace(/"/g, '""').replace(/\s+/g, " ").trim() + '"';
        const tableRows = body => {
            const head = [...body.parentElement.tHead.rows[0].cells].map(th => th.innerText);
            const rows = [...body.rows].map(row => [...row.cells].map(td => td.innerText));
            return [head, ...rows];
        };
        const metadata = [
            ["Analysis", "State CO2 forecast analysis"],
            ["Analysis date (UTC)", new Date().toISOString()],
            ["Selected state", stateSelect.value || "All five states"],
            ["Model", modelSelect.value],
            ["Input variation (%)", document.getElementById("analysis-variation").value],
            ["Sensitivity steps", document.getElementById("analysis-steps").value]
        ];
        const lines = [
            ...metadata,
            [],
            ["Historical state context and forecast direction"],
            ...tableRows(historyBody),
            [],
            ["Forecast response across the tested input range"],
            ...tableRows(sensitivityBody)
        ].map(row => row.map(cell).join(","));
        const blob = new Blob(["\uFEFF" + lines.join("\r\n")], {type:"text/csv;charset=utf-8"});
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = "state-co2-analysis.csv";
        link.click();
        URL.revokeObjectURL(url);
    });

    predictionChartButton.addEventListener("click", () => {
        if (!availableForecasts.length) return;
        savePageState();
        sessionStorage.setItem("epaPredictionChartData", JSON.stringify(availableForecasts));
        window.location.href = app.dataset.predictionChartUrl;
    });

    sensitivityChartButton.addEventListener("click", () => {
        if (!availableAnalysis) return;
        savePageState();
        sessionStorage.setItem("epaSensitivityChartData", JSON.stringify(availableAnalysis));
        window.location.href = app.dataset.sensitivityChartUrl;
    });
    form.addEventListener("submit", async event => {
        event.preventDefault();
        predictionAvailable = false;
        predictionChartButton.hidden = true;
        availableForecasts = [];
        resultsBody.replaceChildren();
        showStatus("Calculating state CO₂ forecast…");
        const button = form.querySelector("button[type='submit']");
        button.disabled = true;

        try {
            const response = await fetch(app.dataset.predictUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    state: stateSelect.value || null,
                    model: modelSelect.value,
                }),
            });
            let body;
            try {
                body = await response.json();
            } catch {
                throw new Error(`The server returned an unreadable response (${response.status}).`);
            }
            if (!response.ok) {
                throw new Error(body.error || `Request failed (${response.status}).`);
            }

            const forecasts = Array.isArray(body) ? body : [body];
            predictionAvailable = forecasts.length > 0;
            renderForecasts(forecasts, !stateSelect.value, true);
            if (!forecasts.length) {
                predictionAvailable = false;
                predictionChartButton.hidden = true;
                exportPredictionButton.hidden = true;
            }
        } catch (error) {
            showStatus(error.message, true);
        } finally {
            button.disabled = false;
        }
    });

    restorePageState();

    analysisForm.addEventListener("submit", async event => {
        event.preventDefault();
        analysisResults.hidden = true;
        analysisStatus.textContent = "Analyzing model sensitivity and historical trends…";
        analysisStatus.setAttribute("aria-invalid", "false");
        const button = analysisForm.querySelector("button[type='submit']");
        button.disabled = true;

        try {
            const response = await fetch(app.dataset.analysisUrl, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    state: stateSelect.value || null,
                    model: modelSelect.value,
                    variation_percent: Number(
                        document.getElementById("analysis-variation").value
                    ),
                    steps: Number(document.getElementById("analysis-steps").value),
                }),
            });
            let body;
            try {
                body = await response.json();
            } catch {
                throw new Error(`The server returned an unreadable response (${response.status}).`);
            }
            if (!response.ok) {
                throw new Error(body.error || `Request failed (${response.status}).`);
            }

            renderAnalysis(body);
        } catch (error) {
            analysisStatus.textContent = error.message;
            analysisStatus.setAttribute("aria-invalid", "true");
        } finally {
            button.disabled = false;
        }
    });
})();
