import { useEffect, useId, useRef, useState } from "react";
import { TERM_GLOSSARY, type TermKey } from "./termGlossary";

let supportInitialized = false;

function initTermHintSupport(): void {
	if (supportInitialized || typeof document === "undefined") return;
	supportInitialized = true;
	const probe = document.createElement("div") as HTMLDivElement & {
		popover?: string;
	};
	if ("popover" in HTMLElement.prototype && probe.popover !== undefined) {
		probe.popover = "hint";
		if (probe.popover !== "hint") {
			document.addEventListener(
				"beforetoggle",
				(ev) => {
					const target = ev.target as
						| (HTMLElement & { popover?: string })
						| null;
					const newState = (ev as unknown as { newState?: string }).newState;
					if (
						!target ||
						newState !== "open" ||
						target.getAttribute("popover") !== "hint"
					) {
						return;
					}
					if (
						target.id &&
						document.querySelector(`[popovertarget="${CSS.escape(target.id)}"]`)
					) {
						target.popover = "auto";
					}
				},
				true,
			);
		}
	}
}

export interface TermHintProps {
	term: TermKey;
}

export function TermHint({ term }: TermHintProps) {
	const id = useId();
	const popRef = useRef<HTMLSpanElement>(null);
	const [open, setOpen] = useState(false);
	const entry = TERM_GLOSSARY[term];

	useEffect(() => {
		initTermHintSupport();
	}, []);

	useEffect(() => {
		const pop = popRef.current;
		if (!pop) return;
		const onToggle = (ev: Event) => {
			const next = (ev as unknown as { newState?: string }).newState;
			if (next === "open" || next === "closed") {
				setOpen(next === "open");
			}
		};
		pop.addEventListener("toggle", onToggle);
		return () => pop.removeEventListener("toggle", onToggle);
	}, []);

	const hasPopoverApi =
		typeof HTMLElement !== "undefined" &&
		Object.hasOwn(HTMLElement.prototype, "popover");

	const handleClick = () => {
		if (hasPopoverApi) return;
		setOpen((prev) => !prev);
	};

	return (
		<span className="term-hint-wrap">
			<button
				type="button"
				className="term-hint-btn"
				aria-label={`Explain ${entry.title}`}
				aria-expanded={open}
				popoverTarget={id}
				popoverTargetAction="show"
				{...({ interestfor: id } as Record<string, string>)}
				onClick={handleClick}
			>
				?
			</button>
			<span
				ref={popRef}
				id={id}
				role="tooltip"
				className="term-hint-popover"
				data-fallback-open={open ? "true" : "false"}
				{...({ popover: "hint" } as Record<string, string>)}
			>
				<strong className="term-hint-title">{entry.title}</strong>
				<span>{entry.hint}</span>
			</span>
		</span>
	);
}
