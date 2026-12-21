import { handleStepperClick, initSteppers } from "./stepper";

type El = HTMLElement;

const doc = document;
const q = (s: string, r: ParentNode = doc) => r.querySelector<El>(s);
const qa = (s: string, r: ParentNode = doc) => [...r.querySelectorAll<El>(s)];
const id = (k?: string | null) => (k ? doc.getElementById(k) : null);
const hit = (e: Event, s: string) =>
	e.target instanceof Element ? e.target.closest<El>(s) : null;
const sa = (el: Element, k: string, v: string | null) =>
	v === null ? el.removeAttribute(k) : el.setAttribute(k, v);

const TAB = '[role="tab"]';
const YT_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const URL_REF_RE = /url\(#([^)]+)\)/g;
const REF_ATTRS = [
	"fill",
	"stroke",
	"marker-start",
	"marker-mid",
	"marker-end",
	"clip-path",
	"filter",
	"mask",
	"style",
] as const;

function tabCtx(t: El | null): [El, El] | null {
	const l = t?.closest<El>('[role="tablist"]');
	return t && l ? [t, l] : null;
}

function activateTab(list: El, sel: El, focus: boolean): void {
	const dia = list.closest<El>('[data-diagram="inference-matrix"]');
	for (const t of qa(TAB, list)) {
		const on = t === sel;
		sa(t, "aria-selected", String(on));
		t.tabIndex = on ? 0 : -1;
		const p = id(t.dataset.tabTarget);
		if (p) {
			sa(p, "hidden", on ? null : "until-found");
			sa(p, "tabindex", on ? "0" : null);
		}
		const sid = t.dataset.scenarioTab;
		const sp = dia && sid ? q(`[data-scenario-panel="${sid}"]`, dia) : null;
		if (dia && sid && on) dia.dataset.activeScenario = sid;
		if (sp) sp.hidden = !on;
	}
	sel.scrollIntoView({ block: "nearest", inline: "nearest" });
	if (focus) sel.focus();
}

function copyText(b: El, txt: string): void {
	const ok = () => {
		if (b.dataset.copied) return;
		const orig = b.textContent;
		b.textContent = "Copied!";
		b.dataset.copied = "true";
		setTimeout(() => {
			b.textContent = orig;
			delete b.dataset.copied;
		}, 1600);
	};
	const fb = () => {
		const ta = doc.body.appendChild(doc.createElement("textarea"));
		ta.value = txt;
		ta.select();
		if (doc.execCommand("copy")) ok();
		ta.remove();
	};
	if (navigator.clipboard) navigator.clipboard.writeText(txt).then(ok, fb);
	else fb();
}

function prefixSvgIds(clone: SVGElement, origIds: Set<string>): void {
	const pfx = (val: string) =>
		val.replace(URL_REF_RE, (m, r: string) =>
			origIds.has(r) ? `url(#lb-${r})` : m,
		);
	for (const el of [clone, ...clone.querySelectorAll("*")]) {
		const curId = el.getAttribute("id");
		if (curId && origIds.has(curId)) el.setAttribute("id", `lb-${curId}`);
		for (const attr of REF_ATTRS) {
			const v = el.getAttribute(attr);
			if (v?.includes("url(#")) el.setAttribute(attr, pfx(v));
		}
		for (const ha of ["href", "xlink:href"]) {
			const hv = el.getAttribute(ha);
			if (hv?.startsWith("#") && origIds.has(hv.slice(1))) {
				el.setAttribute(ha, `#lb-${hv.slice(1)}`);
			}
		}
		for (const aa of ["aria-labelledby", "aria-describedby"]) {
			const av = el.getAttribute(aa);
			if (av) {
				el.setAttribute(
					aa,
					av
						.split(/\s+/)
						.map((t) => (origIds.has(t) ? `lb-${t}` : t))
						.join(" "),
				);
			}
		}
	}
}

function openLightbox(tr: El): void {
	const dlg = id("media-lightbox");
	const st = dlg && q("[data-lightbox-stage]", dlg);
	if (!(dlg instanceof HTMLDialogElement) || !st) return;
	const d = tr.dataset;
	let cap = d.lightboxTitle;
	if (d.lightboxImage) {
		const img = doc.createElement("img");
		img.src = d.lightboxImage;
		img.alt = cap ?? "Screenshot";
		st.replaceChildren(img);
	} else {
		const wrap = q(`[data-lightbox-source="${d.lightboxOpen}"]`);
		const svg = wrap ? q("svg", wrap) : null;
		const clone = svg?.cloneNode(true);
		if (!wrap || !svg || !(clone instanceof SVGElement)) return;
		cap ??= q("title", svg)?.textContent?.trim();
		const ids = new Set(
			[...svg.querySelectorAll("[id]")].map((n) => n.getAttribute("id") ?? ""),
		);
		if (svg.id) ids.add(svg.id);
		prefixSvgIds(clone, ids);
		sa(clone, "aria-label", cap ?? "Diagram");
		for (const attr of wrap.attributes) {
			if (attr.name.startsWith("data-active-"))
				st.setAttribute(attr.name, attr.value);
		}
		st.replaceChildren(clone);
	}
	const c = q("[data-lightbox-caption]", dlg);
	if (c) c.textContent = cap ?? "Open-DV Preview";
	dlg.showModal();
}

function buildYoutubeUrl(ytId: string, startSec: number): string {
	const url = new URL(`https://www.youtube-nocookie.com/embed/${ytId}`);
	url.searchParams.set("rel", "0");
	url.searchParams.set("autoplay", "1");
	if (startSec > 0) url.searchParams.set("start", String(startSec));
	return url.toString();
}

function mountYoutubeFrame(tr: El, startSec = 0): void {
	const m = YT_ID_RE.exec(tr.dataset.youtubeId ?? "");
	const host = tr.closest<El>("[data-youtube-host]") ?? tr.parentElement;
	if (!m || !host) return;
	const iframe = doc.createElement("iframe");
	iframe.src = buildYoutubeUrl(m[0], startSec);
	iframe.title = tr.dataset.youtubeTitle ?? "Open-DV Walkthrough";
	iframe.referrerPolicy = "strict-origin-when-cross-origin";
	iframe.allow =
		"accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture";
	iframe.allowFullscreen = true;
	iframe.dataset.youtubeFrame = "true";
	iframe.dataset.youtubeId = m[0];
	host.replaceChildren(iframe);
}

function handleClick(e: Event): void {
	const menu = hit(e, "#site-menu a") ? id("site-menu") : null;
	if (menu?.hasAttribute("popover")) menu.hidePopover?.();

	if (e.target instanceof Element && handleStepperClick(e.target)) return;

	const cp = hit(e, "[data-copy-text]");
	if (cp?.dataset.copyText) return void copyText(cp, cp.dataset.copyText);

	const tc = tabCtx(hit(e, TAB));
	if (tc) return void activateTab(tc[1], tc[0], false);

	const lb = hit(e, "[data-lightbox-open], [data-lightbox-image]");
	if (lb) return void openLightbox(lb);

	const yt = hit(e, "[data-youtube-trigger]");
	if (yt) return void mountYoutubeFrame(yt);

	const sk = hit(e, "[data-video-seek]");
	if (!sk) return;
	const scope = sk.closest<El>("[data-video-scope]") ?? doc;
	const vid = id(sk.dataset.videoTarget) ?? q("video", scope);
	const sec = Math.max(0, Math.floor(Number(sk.dataset.videoSeek ?? 0)));
	if (vid instanceof HTMLVideoElement) {
		vid.currentTime = sec;
		vid.play().catch(() => {});
		return;
	}
	const ytFrame = q("iframe[data-youtube-frame]", scope);
	if (ytFrame instanceof HTMLIFrameElement && ytFrame.dataset.youtubeId) {
		const m = YT_ID_RE.exec(ytFrame.dataset.youtubeId);
		if (m) ytFrame.src = buildYoutubeUrl(m[0], sec);
		return;
	}
	const ytTrigger = q("[data-youtube-trigger]", scope);
	if (ytTrigger) {
		mountYoutubeFrame(ytTrigger, sec);
		return;
	}
	const row = q(`[data-chapter-row][data-start-sec="${sec}"]`, scope);
	row?.scrollIntoView({ block: "nearest" });
	row?.focus();
}

function setupMedia(): void {
	const dlg = id("media-lightbox");
	if (dlg instanceof HTMLDialogElement) {
		if (!("closedBy" in HTMLDialogElement.prototype)) {
			dlg.addEventListener("click", (e) => {
				const r = dlg.getBoundingClientRect();
				if (
					e.clientX < r.left ||
					e.clientX > r.right ||
					e.clientY < r.top ||
					e.clientY > r.bottom
				)
					dlg.close();
			});
		}
		dlg.addEventListener("close", () =>
			q("[data-lightbox-stage]", dlg)?.replaceChildren(),
		);
	}

	const videos = [...doc.querySelectorAll("video")];
	for (const vid of videos) {
		const scope = vid.closest<El>("[data-video-scope]") ?? doc;
		vid.addEventListener("play", () => {
			for (const other of videos) {
				if (other !== vid && !other.paused) other.pause();
			}
		});
		vid.addEventListener("timeupdate", () => {
			const t = vid.currentTime;
			const cues = qa("[data-start-sec]", scope);
			const lastEnd = cues.reduce(
				(mx, el) => Math.max(mx, Number(el.dataset.endSec ?? 0)),
				0,
			);
			for (const n of cues) {
				const s = Number(n.dataset.startSec ?? 0);
				const end = Number(n.dataset.endSec ?? 0);
				const active = t >= s && (t < end || (end === lastEnd && t <= end + 1));
				sa(n, "data-active", active ? "true" : null);
			}
		});
	}

	for (const search of doc.querySelectorAll("[data-transcript-filter]")) {
		if (!(search instanceof HTMLInputElement)) continue;
		const scope = search.closest<El>("[data-video-scope]") ?? doc;
		const rows = qa("[data-chapter-row], [data-tutorial-card]", scope);
		const cnt = q("[data-transcript-count]", scope);
		const unit = cnt?.dataset.filterUnit ?? "chapters";
		search.addEventListener("input", () => {
			const term = search.value.trim().toLowerCase();
			for (const r of rows) {
				r.hidden = Boolean(
					term && !r.textContent?.toLowerCase().includes(term),
				);
			}
			if (cnt) {
				const vis = rows.filter((r) => !r.hidden).length;
				cnt.textContent = `Showing ${vis} of ${rows.length} ${unit}`;
			}
		});
	}
}

/** Hydrate interactive diagrams, tabs, lightbox, video sync, and transcripts. */
export function hydrateSite(): void {
	doc.addEventListener("click", handleClick);
	doc.addEventListener("keydown", (e) => {
		const tc = tabCtx(hit(e, TAB));
		if (!tc) return;
		const tabs = qa(TAB, tc[1]);
		const i = tabs.indexOf(tc[0]);
		const dir = ["ArrowRight", "ArrowLeft", "Home", "End"].indexOf(e.key);
		const next =
			dir < 0
				? undefined
				: tabs.at([(i + 1) % tabs.length, i - 1, 0, -1][dir] ?? 0);
		if (next) {
			e.preventDefault();
			activateTab(tc[1], next, true);
		}
	});
	doc.addEventListener("beforematch", (e) => {
		const p = hit(e, '[role="tabpanel"]');
		const tc = tabCtx(p && id(p.getAttribute("aria-labelledby")));
		if (tc) activateTab(tc[1], tc[0], false);
	});
	initSteppers();
	setupMedia();
}

if (doc.readyState === "loading")
	doc.addEventListener("DOMContentLoaded", hydrateSite);
else hydrateSite();
