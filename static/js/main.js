document.addEventListener("DOMContentLoaded", () => {
    // Mobile sidebar drawer toggle
    const sidebar = document.getElementById("eeSidebar");
    const backdrop = document.getElementById("eeSidebarBackdrop");
    const toggleBtn = document.getElementById("eeSidebarToggle");

    const closeSidebar = () => {
        if (sidebar) sidebar.classList.remove("show");
        if (backdrop) backdrop.classList.remove("show");
    };

    if (toggleBtn && sidebar) {
        toggleBtn.addEventListener("click", () => {
            sidebar.classList.toggle("show");
            if (backdrop) backdrop.classList.toggle("show");
        });
    }
    if (backdrop) {
        backdrop.addEventListener("click", closeSidebar);
    }

    // AJAX Task completion toggle (with graceful fallback if JS disabled)
    document.querySelectorAll(".js-task-toggle-form").forEach((form) => {
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            try {
                const resp = await fetch(form.action, {
                    method: "POST",
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                });
                if (!resp.ok) {
                    form.submit();
                    return;
                }
                const data = await resp.json();
                const row = form.closest("[data-task-row]");
                const titleEl = row ? row.querySelector("[data-task-title]") : null;
                const iconEl = form.querySelector("i");

                if (data.is_completed) {
                    if (titleEl) titleEl.classList.add("text-decoration-line-through", "text-muted");
                    if (iconEl) {
                        iconEl.className = "bi bi-check-circle-fill text-success fs-5";
                    }
                } else {
                    if (titleEl) titleEl.classList.remove("text-decoration-line-through", "text-muted");
                    if (iconEl) {
                        iconEl.className = "bi bi-circle text-secondary fs-5";
                    }
                }
            } catch (_err) {
                form.submit();
            }
        });
    });
});

window.EventEaseCharts = {
    formatCurrency(val) {
        return "$" + Number(val || 0).toLocaleString(undefined, {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        });
    },

    renderBudgetVsSpentBar(canvasId, labels, budgets, spent) {
        const el = document.getElementById(canvasId);
        if (!el || typeof Chart === "undefined") return;
        new Chart(el, {
            type: "bar",
            data: {
                labels,
                datasets: [
                    {
                        label: "Budget",
                        data: budgets,
                        backgroundColor: "rgba(99, 102, 241, 0.25)",
                        borderColor: "#4f46e5",
                        borderWidth: 1.5,
                        borderRadius: 6,
                    },
                    {
                        label: "Actual Spent",
                        data: spent,
                        backgroundColor: spent.map((s, idx) =>
                            budgets[idx] > 0 && s > budgets[idx]
                                ? "rgba(239, 68, 68, 0.8)"
                                : "rgba(14, 165, 233, 0.82)"
                        ),
                        borderRadius: 6,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "top" },
                    tooltip: {
                        callbacks: {
                            label: (ctx) => `${ctx.dataset.label}: ${this.formatCurrency(ctx.parsed.y)}`,
                        },
                    },
                },
                scales: {
                    y: {
                        beginAtZero: true,
                        ticks: {
                            callback: (value) => "$" + Number(value).toLocaleString(),
                        },
                    },
                },
            },
        });
    },

    renderCategoryDoughnut(canvasId, labels, values, colors) {
        const el = document.getElementById(canvasId);
        if (!el || typeof Chart === "undefined") return;
        const fallbackColors = [
            "#4f46e5", "#0ea5e9", "#ec4899", "#f59e0b", "#10b981", "#8b5cf6", "#64748b",
        ];
        new Chart(el, {
            type: "doughnut",
            data: {
                labels,
                datasets: [
                    {
                        data: values,
                        backgroundColor: colors && colors.length ? colors : fallbackColors,
                        borderWidth: 2,
                        borderColor: "#ffffff",
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                cutout: "64%",
                plugins: {
                    legend: { position: "bottom" },
                    tooltip: {
                        callbacks: {
                            label: (ctx) => `${ctx.label}: ${this.formatCurrency(ctx.parsed)}`,
                        },
                    },
                },
            },
        });
    },
};
