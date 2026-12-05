type El = HTMLElement;

const qa = (s: string, r: ParentNode = document) => [
	...r.querySelectorAll<El>(s),
];
const q = (s: string, r: ParentNode = document) => r.querySelector<El>(s);

function setPressed(
	root: ParentNode,
	attr: string,
	activeVal: string,
	panelAttr?: string,
): void {
	for (const el of qa(`[${attr}]`, root)) {
		el.setAttribute(
			"aria-pressed",
			String(el.getAttribute(attr) === activeVal),
		);
	}
	if (!panelAttr) return;
	for (const p of qa(`[${panelAttr}]`, root)) {
		p.hidden = p.getAttribute(panelAttr) !== activeVal;
	}
}

function updateQueryParam(key: string | undefined, value: string): void {
	if (!key || typeof history === "undefined") return;
	try {
		const url = new URL(window.location.href);
		url.searchParams.set(key, value);
		history.replaceState(null, "", url.toString());
	} catch {
		// Ignore URL update in non-standard contexts
	}
}

function syncStepNodes(root: El, stepId: string): void {
	const btn = q(`[data-step-btn="${stepId}"]`, root);
	const nodesRaw = btn?.dataset.stepNodes ?? "";
	const activeSet = new Set(nodesRaw.split(",").filter(Boolean));
	for (const node of qa("[data-node-id]", root)) {
		const nid = node.getAttribute("data-node-id") ?? "";
		node.setAttribute(
			"data-active",
			String(activeSet.size === 0 || activeSet.has(nid)),
		);
	}
}

function activateArtifact(root: El, artId: string): void {
	if (!artId) return;
	root.dataset.activeArtifact = artId;
	setPressed(root, "data-artifact-btn", artId, "data-artifact-panel");
}

function activateColTrace(root: El, colGroup: string): void {
	root.dataset.colTrace = colGroup;
	setPressed(root, "data-col-trace", colGroup);
	const btn = q(`[data-col-trace="${colGroup}"]`, root);
	const note = q("[data-col-note]", root);
	if (note && btn?.dataset.colSummary) {
		note.textContent = btn.dataset.colSummary;
	}
	for (const el of qa("[data-col-group]", root)) {
		if (colGroup === "all") {
			el.removeAttribute("data-col-dim");
			el.removeAttribute("data-col-hit");
			continue;
		}
		const groups = (el.getAttribute("data-col-group") ?? "").split(/\s+/);
		const hit = groups.includes(colGroup);
		el.setAttribute("data-col-hit", String(hit));
		el.setAttribute("data-col-dim", String(!hit));
	}
}

function activateStep(root: El, stepId: string, syncUrl = true): void {
	root.dataset.activeStep = stepId;
	setPressed(root, "data-step-btn", stepId, "data-step-detail");
	syncStepNodes(root, stepId);
	const live = q("[data-step-live]", root);
	const btn = q(`[data-step-btn="${stepId}"]`, root);
	if (live && btn?.dataset.stepTitle) {
		live.textContent = btn.dataset.stepTitle;
	}
	if (btn?.dataset.defaultArtifact) {
		activateArtifact(root, btn.dataset.defaultArtifact);
	}
	if (syncUrl) updateQueryParam(root.dataset.queryKey, stepId);
}

function activateView(root: El, viewId: string, syncUrl = true): void {
	root.dataset.activeView = viewId;
	for (const tab of qa("[data-view-btn]", root)) {
		const on = tab.getAttribute("data-view-btn") === viewId;
		tab.setAttribute("aria-selected", String(on));
		tab.tabIndex = on ? 0 : -1;
	}
	for (const panel of qa("[data-view-panel]", root)) {
		panel.hidden = panel.getAttribute("data-view-panel") !== viewId;
	}
	if (syncUrl) updateQueryParam("view", viewId);
}

function activateFault(root: El, faultId: string | null, syncUrl = true): void {
	const next =
		faultId === null
			? null
			: root.dataset.activeFault === faultId
				? null
				: faultId;
	if (next) root.dataset.activeFault = next;
	else delete root.dataset.activeFault;
	for (const btn of qa("[data-fault-toggle]", root)) {
		btn.setAttribute(
			"aria-pressed",
			String(btn.getAttribute("data-fault-toggle") === next),
		);
	}
	for (const panel of qa("[data-fault-panel]", root)) {
		panel.hidden = panel.getAttribute("data-fault-panel") !== next;
	}
	const cleanBox = q("[data-fault-clean]", root);
	if (cleanBox) cleanBox.hidden = Boolean(next);
	for (const ov of qa("[data-fault-overlay]", root)) {
		ov.setAttribute(
			"data-visible",
			String(ov.getAttribute("data-fault-overlay") === next),
		);
	}
	if (syncUrl) {
		if (next) updateQueryParam("fault", next);
		else if (typeof history !== "undefined") {
			const url = new URL(window.location.href);
			url.searchParams.delete("fault");
			history.replaceState(null, "", url.toString());
		}
	}
}

function stepByOffset(root: El, delta: number): void {
	const btns = qa("[data-step-btn]", root);
	if (!btns.length) return;
	const cur = root.dataset.activeStep ?? btns[0]?.dataset.stepBtn;
	const idx = Math.max(
		0,
		btns.findIndex((b) => b.dataset.stepBtn === cur),
	);
	const target =
		btns[(idx + delta + btns.length) % btns.length]?.dataset.stepBtn;
	if (target) activateStep(root, target);
}

export function handleStepperClick(target: Element): boolean {
	const root = target.closest<El>("[data-stepper-root]");
	if (!root) return false;

	const viewBtn = target.closest<El>("[data-view-btn]");
	if (viewBtn?.dataset.viewBtn) {
		activateView(root, viewBtn.dataset.viewBtn);
		return true;
	}

	const stepBtn = target.closest<El>("[data-step-btn]");
	if (stepBtn?.dataset.stepBtn) {
		activateStep(root, stepBtn.dataset.stepBtn);
		return true;
	}

	if (target.closest("[data-step-prev]")) {
		stepByOffset(root, -1);
		return true;
	}
	if (target.closest("[data-step-next]")) {
		stepByOffset(root, 1);
		return true;
	}

	const trk = target.closest<El>("[data-track-filter]");
	if (trk?.dataset.trackFilter) {
		const f = trk.dataset.trackFilter;
		root.dataset.activeTrack = f;
		setPressed(root, "data-track-filter", f);
		for (const card of qa("[data-step-track]", root)) {
			card.hidden = f !== "all" && card.dataset.stepTrack !== f;
		}
		return true;
	}

	const trBtn = target.closest<El>("[data-trace-btn]");
	if (trBtn?.dataset.traceBtn) {
		root.dataset.activeTrace = trBtn.dataset.traceBtn;
		setPressed(
			root,
			"data-trace-btn",
			trBtn.dataset.traceBtn,
			"data-trace-detail",
		);
		return true;
	}

	const cpBtn = target.closest<El>("[data-comp-btn]");
	if (cpBtn?.dataset.compBtn) {
		root.dataset.activeComp = cpBtn.dataset.compBtn;
		setPressed(
			root,
			"data-comp-btn",
			cpBtn.dataset.compBtn,
			"data-comp-detail",
		);
		return true;
	}

	const flBtn = target.closest<El>("[data-fault-toggle]");
	if (flBtn?.dataset.faultToggle) {
		activateFault(root, flBtn.dataset.faultToggle);
		return true;
	}

	if (target.closest("[data-fault-reset]")) {
		activateFault(root, null);
		return true;
	}

	const artBtn = target.closest<El>("[data-artifact-btn]");
	if (artBtn?.dataset.artifactBtn) {
		activateArtifact(root, artBtn.dataset.artifactBtn);
		return true;
	}

	const colBtn = target.closest<El>("[data-col-trace]");
	if (colBtn?.dataset.colTrace) {
		activateColTrace(root, colBtn.dataset.colTrace);
		return true;
	}

	const playBtn = target.closest<El>("[data-step-play]");
	if (playBtn) {
		const playing = root.dataset.playing === "true";
		root.dataset.playing = String(!playing);
		playBtn.setAttribute("aria-pressed", String(!playing));
		playBtn.textContent = playing ? "Auto-play" : "Pause";
		return true;
	}
	return false;
}

export function initSteppers(): void {
	const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
	const params = new URLSearchParams(window.location.search);
	const viewParam = params.get("view");
	const faultParam = params.get("fault");

	for (const root of qa("[data-stepper-root]")) {
		const qk = root.dataset.queryKey;
		const stepParam = qk ? params.get(qk) : null;
		if (stepParam && q(`[data-step-btn="${stepParam}"]`, root)) {
			activateStep(root, stepParam, false);
		} else if (root.dataset.activeStep) {
			syncStepNodes(root, root.dataset.activeStep);
		}
		if (root.dataset.activeTrace) {
			setPressed(
				root,
				"data-trace-btn",
				root.dataset.activeTrace,
				"data-trace-detail",
			);
		}
		if (root.dataset.activeComp) {
			setPressed(
				root,
				"data-comp-btn",
				root.dataset.activeComp,
				"data-comp-detail",
			);
		}
		if (viewParam && q(`[data-view-btn="${viewParam}"]`, root)) {
			activateView(root, viewParam, false);
		}
		if (faultParam && q(`[data-fault-toggle="${faultParam}"]`, root)) {
			activateFault(root, faultParam, false);
		}
		const playBtn = q("[data-step-play]", root);
		if (playBtn && reduced) {
			playBtn.setAttribute("disabled", "true");
			root.dataset.playing = "false";
		}
	}

	if (!reduced) {
		window.setInterval(() => {
			for (const root of qa('[data-stepper-root][data-playing="true"]')) {
				stepByOffset(root, 1);
			}
		}, 3200);
	}
}
