interface MermaidApi {
	initialize(config: Record<string, unknown>): void;
	run(options?: { readonly querySelector?: string }): Promise<void>;
}

interface MermaidWindow extends Window {
	mermaid?: MermaidApi | undefined;
}

const MIN_SCALE = 0.5;
const MAX_SCALE = 3;
const STEP = 0.25;

let sharedDialog: HTMLDialogElement | null = null;
let activeRestore: (() => void) | null = null;

function ensureDialog(): HTMLDialogElement {
	if (sharedDialog) return sharedDialog;
	const dlg = document.createElement("dialog");
	dlg.className = "blog-mermaid-dialog";
	dlg.setAttribute("aria-label", "Expanded Mermaid diagram");
	dlg.addEventListener("click", (e) => {
		if (e.target === dlg) dlg.close();
	});
	dlg.addEventListener("close", () => {
		const restore = activeRestore;
		activeRestore = null;
		restore?.();
	});
	document.body.appendChild(dlg);
	sharedDialog = dlg;
	return dlg;
}

function wireDiagramControls(figure: HTMLElement): void {
	if (figure.dataset.mermaidWired === "true") return;
	figure.dataset.mermaidWired = "true";

	const wrap = figure.querySelector<HTMLElement>("[data-mermaid-wrap]");
	const resetBtn = figure.querySelector<HTMLButtonElement>(
		'[data-mermaid-zoom="reset"]',
	);
	const zoomInBtn = figure.querySelector<HTMLButtonElement>(
		'[data-mermaid-zoom="in"]',
	);
	const zoomOutBtn = figure.querySelector<HTMLButtonElement>(
		'[data-mermaid-zoom="out"]',
	);
	const expandBtn = figure.querySelector<HTMLButtonElement>(
		"[data-mermaid-expand]",
	);
	if (!wrap || !resetBtn || !zoomInBtn || !zoomOutBtn || !expandBtn) return;

	let scale = 1;
	const applyScale = (): void => {
		const svg = wrap.querySelector<SVGSVGElement>("svg");
		const pct = Math.round(scale * 100);
		resetBtn.textContent = `${pct}%`;
		if (svg) {
			if (pct === 100) {
				svg.style.width = "";
				svg.style.maxWidth = "100%";
			} else {
				svg.style.maxWidth = "none";
				svg.style.width = `${pct}%`;
			}
		}
		const canPan =
			scale > 1 ||
			wrap.scrollWidth > wrap.clientWidth + 2 ||
			wrap.scrollHeight > wrap.clientHeight + 2;
		wrap.dataset.pannable = canPan ? "true" : "false";
	};

	zoomInBtn.addEventListener("click", () => {
		scale = Math.min(MAX_SCALE, Math.round((scale + STEP) * 100) / 100);
		applyScale();
	});
	zoomOutBtn.addEventListener("click", () => {
		scale = Math.max(MIN_SCALE, Math.round((scale - STEP) * 100) / 100);
		applyScale();
	});
	resetBtn.addEventListener("click", () => {
		scale = 1;
		applyScale();
	});

	let dragState: {
		id: number;
		x: number;
		y: number;
		left: number;
		top: number;
	} | null = null;
	wrap.addEventListener("pointerdown", (e) => {
		if (e.button !== 0 || wrap.dataset.pannable !== "true") return;
		dragState = {
			id: e.pointerId,
			x: e.clientX,
			y: e.clientY,
			left: wrap.scrollLeft,
			top: wrap.scrollTop,
		};
		wrap.dataset.panning = "true";
		wrap.setPointerCapture(e.pointerId);
	});
	wrap.addEventListener("pointermove", (e) => {
		if (!dragState || e.pointerId !== dragState.id) return;
		wrap.scrollLeft = dragState.left - (e.clientX - dragState.x);
		wrap.scrollTop = dragState.top - (e.clientY - dragState.y);
	});
	const endDrag = (e: PointerEvent): void => {
		if (!dragState || e.pointerId !== dragState.id) return;
		dragState = null;
		delete wrap.dataset.panning;
		if (wrap.hasPointerCapture(e.pointerId)) {
			wrap.releasePointerCapture(e.pointerId);
		}
	};
	wrap.addEventListener("pointerup", endDrag);
	wrap.addEventListener("pointercancel", endDrag);

	expandBtn.addEventListener("click", () => {
		const dlg = ensureDialog();
		if (figure.dataset.expanded === "true") {
			dlg.close();
			return;
		}
		if (dlg.open) dlg.close();
		const anchor = document.createElement("span");
		anchor.hidden = true;
		anchor.dataset.mermaidAnchor = "true";
		figure.parentNode?.insertBefore(anchor, figure);
		dlg.appendChild(figure);
		figure.dataset.expanded = "true";
		expandBtn.textContent = "Close";
		expandBtn.setAttribute("aria-label", "Close expanded diagram");
		activeRestore = () => {
			anchor.parentNode?.insertBefore(figure, anchor);
			anchor.remove();
			delete figure.dataset.expanded;
			expandBtn.textContent = "Expand";
			expandBtn.setAttribute("aria-label", "Expand diagram");
			applyScale();
			expandBtn.focus();
		};
		dlg.showModal();
		applyScale();
	});

	applyScale();
}

async function initMermaid(): Promise<void> {
	const m = (window as MermaidWindow).mermaid;
	if (!m || !document.querySelector(".mermaid")) return;
	m.initialize({
		startOnLoad: false,
		securityLevel: "strict",
		theme: "base",
		themeVariables: {
			background: "#faf9f5",
			primaryColor: "#f5f0e8",
			primaryTextColor: "#141413",
			primaryBorderColor: "#8f442d",
			lineColor: "#8f442d",
			secondaryColor: "#faf9f5",
			tertiaryColor: "#ede6da",
			fontFamily: "DM Sans, system-ui, sans-serif",
		},
	});
	await m.run({ querySelector: ".mermaid" });
	for (const fig of document.querySelectorAll<HTMLElement>(
		"[data-mermaid-figure]",
	)) {
		wireDiagramControls(fig);
	}
}

if (document.readyState === "loading") {
	document.addEventListener("DOMContentLoaded", () => void initMermaid(), {
		once: true,
	});
} else {
	void initMermaid();
}
