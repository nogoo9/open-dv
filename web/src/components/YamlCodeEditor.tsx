import type { Compartment, StateEffect, Transaction } from "@codemirror/state";
import type { EditorView } from "@codemirror/view";
import { useEffect, useRef, useState } from "react";

export interface YamlCodeEditorProps {
	value: string;
	readOnly?: boolean;
	onChange?: (next: string) => void;
	jumpToLine?: { line: number; seq: number } | null;
	errorLine?: number | null;
	ariaLabel: string;
	onSave?: () => void;
	minHeight?: string;
	maxHeight?: string;
	id?: string;
	className?: string;
}

interface CmRuntime {
	view: EditorView;
	readOnlyCompartment: Compartment;
	ariaCompartment: Compartment;
	externalSyncAnnotation: ReturnType<
		typeof import("@codemirror/state").Annotation.define<boolean>
	>;
	setErrorLineEffect: ReturnType<
		typeof import("@codemirror/state").StateEffect.define<number | null>
	>;
	setJumpLineEffect: ReturnType<
		typeof import("@codemirror/state").StateEffect.define<number | null>
	>;
	EditorState: typeof import("@codemirror/state").EditorState;
	EditorView: typeof import("@codemirror/view").EditorView;
}

const canMountCodeMirror = (): boolean =>
	typeof window !== "undefined" && !("happyDOM" in window);

function clampLine(line: number, totalLines: number): number {
	if (!Number.isFinite(line)) return 1;
	return Math.max(1, Math.min(Math.trunc(line), Math.max(1, totalLines)));
}

export function YamlCodeEditor({
	value,
	readOnly = false,
	onChange,
	jumpToLine = null,
	errorLine = null,
	ariaLabel,
	onSave,
	minHeight = "320px",
	maxHeight,
	id,
	className,
}: YamlCodeEditorProps) {
	const hostRef = useRef<HTMLDivElement | null>(null);
	const textareaRef = useRef<HTMLTextAreaElement | null>(null);
	const runtimeRef = useRef<CmRuntime | null>(null);
	const [cmReady, setCmReady] = useState(false);

	const valueRef = useRef(value);
	valueRef.current = value;
	const readOnlyRef = useRef(readOnly);
	readOnlyRef.current = readOnly;
	const ariaLabelRef = useRef(ariaLabel);
	ariaLabelRef.current = ariaLabel;
	const idRef = useRef(id);
	idRef.current = id;
	const onChangeRef = useRef(onChange);
	onChangeRef.current = onChange;
	const onSaveRef = useRef(onSave);
	onSaveRef.current = onSave;
	const minHeightRef = useRef(minHeight);
	minHeightRef.current = minHeight;
	const maxHeightRef = useRef(maxHeight);
	maxHeightRef.current = maxHeight;

	useEffect(() => {
		if (!canMountCodeMirror()) return;
		const host = hostRef.current;
		if (!host) return;
		let cancelled = false;

		void (async () => {
			try {
				const [cmState, cmView, cmLang, cmYaml, cmCmds, lezerHl] =
					await Promise.all([
						import("@codemirror/state"),
						import("@codemirror/view"),
						import("@codemirror/language"),
						import("@codemirror/lang-yaml"),
						import("@codemirror/commands"),
						import("@lezer/highlight"),
					]);
				if (cancelled || !hostRef.current) return;

				const {
					Annotation,
					Compartment: StateCompartment,
					EditorState,
					Prec,
					RangeSetBuilder,
					StateEffect: CmStateEffect,
					StateField,
				} = cmState;
				const {
					Decoration,
					EditorView: CmEditorView,
					drawSelection,
					highlightActiveLine,
					highlightActiveLineGutter,
					keymap,
					lineNumbers,
				} = cmView;
				const {
					HighlightStyle,
					bracketMatching,
					foldGutter,
					foldKeymap,
					indentOnInput,
					syntaxHighlighting,
				} = cmLang;
				const { yaml } = cmYaml;
				const { defaultKeymap, history, historyKeymap } = cmCmds;
				const { tags } = lezerHl;

				const externalSyncAnnotation = Annotation.define<boolean>();
				const setErrorLineEffect = CmStateEffect.define<number | null>();
				const setJumpLineEffect = CmStateEffect.define<number | null>();
				const readOnlyCompartment = new StateCompartment();
				const ariaCompartment = new StateCompartment();

				interface LineMarkers {
					errorLine: number | null;
					jumpLine: number | null;
				}

				const lineMarkerField = StateField.define<LineMarkers>({
					create: () => ({ errorLine: null, jumpLine: null }),
					update(prev, tr: Transaction) {
						let nextError = prev.errorLine;
						let nextJump = tr.docChanged ? null : prev.jumpLine;
						for (const eff of tr.effects) {
							if (eff.is(setErrorLineEffect)) nextError = eff.value;
							if (eff.is(setJumpLineEffect)) nextJump = eff.value;
						}
						if (nextError === prev.errorLine && nextJump === prev.jumpLine) {
							return prev;
						}
						return { errorLine: nextError, jumpLine: nextJump };
					},
				});

				const buildLineDecorations = (
					state: import("@codemirror/state").EditorState,
				) => {
					const markers = state.field(lineMarkerField);
					const entries: { pos: number; className: string }[] = [];
					if (markers.errorLine !== null && markers.errorLine >= 1) {
						const ln = clampLine(markers.errorLine, state.doc.lines);
						entries.push({
							pos: state.doc.line(ln).from,
							className: "cm-opendv-error-line",
						});
					}
					if (markers.jumpLine !== null && markers.jumpLine >= 1) {
						const ln = clampLine(markers.jumpLine, state.doc.lines);
						entries.push({
							pos: state.doc.line(ln).from,
							className: "cm-opendv-jump-line",
						});
					}
					entries.sort((a, b) => a.pos - b.pos);
					const builder = new RangeSetBuilder<
						import("@codemirror/view").Decoration
					>();
					for (const item of entries) {
						builder.add(
							item.pos,
							item.pos,
							Decoration.line({ class: item.className }),
						);
					}
					return builder.finish();
				};

				const lineDecorationExt = CmEditorView.decorations.compute(
					[lineMarkerField, "doc"],
					buildLineDecorations,
				);

				// Obsidian chrome (#181715 / #faf9f5) with >= 4.5:1 WCAG 2.1 AA contrast accents
				const obsidianTheme = CmEditorView.theme(
					{
						"&": {
							backgroundColor: "#181715",
							color: "#faf9f5",
							fontFamily:
								'var(--font-mono, "JetBrains Mono", ui-monospace, Menlo, monospace)',
							fontSize: "12.5px",
							lineHeight: "1.55",
							borderRadius: "var(--radius-md, 8px)",
							border: "1px solid #33312d",
							minHeight: minHeightRef.current,
							...(maxHeightRef.current
								? { maxHeight: maxHeightRef.current }
								: {}),
						},
						".cm-scroller": {
							overflow: "auto",
							minHeight: minHeightRef.current,
							...(maxHeightRef.current
								? { maxHeight: maxHeightRef.current }
								: {}),
							fontFamily: "inherit",
						},
						".cm-content": {
							padding: "10px 0",
							caretColor: "#cc785c",
						},
						".cm-line": {
							padding: "0 12px",
						},
						".cm-gutters": {
							backgroundColor: "#1f1e1b",
							color: "#a09d96",
							borderRight: "1px solid #33312d",
							userSelect: "none",
						},
						".cm-activeLine": {
							backgroundColor: "rgba(250, 249, 245, 0.05)",
						},
						".cm-activeLineGutter": {
							backgroundColor: "#252320",
							color: "#faf9f5",
						},
						".cm-cursor, .cm-dropCursor": {
							borderLeftColor: "#cc785c",
							borderLeftWidth: "2px",
						},
						"&.cm-focused .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection":
							{
								backgroundColor: "rgba(204, 120, 92, 0.28)",
							},
						"&.cm-focused": {
							outline: "2px solid #cc785c",
							outlineOffset: "1px",
						},
						".cm-opendv-error-line": {
							backgroundColor: "rgba(198, 69, 69, 0.22)",
							borderLeft: "3px solid #f08585",
						},
						".cm-opendv-jump-line": {
							backgroundColor: "rgba(204, 120, 92, 0.24)",
							borderLeft: "3px solid #e09075",
						},
					},
					{ dark: true },
				);

				const obsidianHighlight = HighlightStyle.define([
					{ tag: [tags.propertyName, tags.attributeName], color: "#e09075" },
					{ tag: [tags.string, tags.special(tags.string)], color: "#7ec88f" },
					{ tag: [tags.number, tags.integer, tags.float], color: "#e8a55a" },
					{
						tag: [tags.bool, tags.null, tags.atom, tags.keyword],
						color: "#5db8a6",
					},
					{
						tag: [tags.comment, tags.lineComment],
						color: "#a09d96",
						fontStyle: "italic",
					},
					{
						tag: [tags.labelName, tags.meta, tags.tagName],
						color: "#e8a55a",
					},
					{
						tag: [tags.punctuation, tags.separator, tags.operator],
						color: "#d5cdc2",
					},
					{
						tag: tags.invalid,
						color: "#f08585",
						textDecoration: "underline wavy #f08585",
					},
				]);

				const contentAttrs = (label: string, ro: boolean, domId?: string) => {
					const attrs: Record<string, string> = { "aria-label": label };
					if (ro) attrs["aria-readonly"] = "true";
					if (domId) attrs.id = domId;
					return CmEditorView.contentAttributes.of(attrs);
				};

				const saveKeymap = Prec.highest(
					keymap.of([
						{
							key: "Mod-s",
							run: () => {
								onSaveRef.current?.();
								return true;
							},
						},
					]),
				);

				const startState = EditorState.create({
					doc: valueRef.current,
					extensions: [
						lineNumbers(),
						highlightActiveLineGutter(),
						highlightActiveLine(),
						history(),
						foldGutter(),
						drawSelection(),
						indentOnInput(),
						bracketMatching(),
						yaml(),
						obsidianTheme,
						syntaxHighlighting(obsidianHighlight),
						lineMarkerField,
						lineDecorationExt,
						saveKeymap,
						keymap.of([...defaultKeymap, ...historyKeymap, ...foldKeymap]),
						readOnlyCompartment.of([
							EditorState.readOnly.of(readOnlyRef.current),
							CmEditorView.editable.of(!readOnlyRef.current),
						]),
						ariaCompartment.of(
							contentAttrs(
								ariaLabelRef.current,
								readOnlyRef.current,
								idRef.current,
							),
						),
						CmEditorView.domEventHandlers({
							keydown: (event) => {
								if (event.key === "Escape") {
									event.stopPropagation();
									return false;
								}
								if (
									(event.ctrlKey || event.metaKey) &&
									event.key.toLowerCase() === "s"
								) {
									event.preventDefault();
									onSaveRef.current?.();
									return true;
								}
								return false;
							},
						}),
						CmEditorView.updateListener.of((update) => {
							if (!update.docChanged) return;
							const fromExternal = update.transactions.some((tr) =>
								tr.annotation(externalSyncAnnotation),
							);
							if (!fromExternal) {
								onChangeRef.current?.(update.state.doc.toString());
							}
						}),
					],
				});

				const view = new CmEditorView({
					state: startState,
					parent: hostRef.current,
				});

				runtimeRef.current = {
					view,
					readOnlyCompartment,
					ariaCompartment,
					externalSyncAnnotation,
					setErrorLineEffect,
					setJumpLineEffect,
					EditorState,
					EditorView: CmEditorView,
				};
				setCmReady(true);
			} catch {
				// Keep accessible textarea/pre fallback if dynamic import fails
			}
		})();

		return () => {
			cancelled = true;
			if (runtimeRef.current) {
				runtimeRef.current.view.destroy();
				runtimeRef.current = null;
			}
			setCmReady(false);
		};
	}, []);

	// Sync external value changes into CodeMirror without clobbering cursor
	useEffect(() => {
		const rt = runtimeRef.current;
		if (!rt || !cmReady) return;
		const current = rt.view.state.doc.toString();
		if (current === value) return;
		rt.view.dispatch({
			changes: { from: 0, to: current.length, insert: value },
			annotations: rt.externalSyncAnnotation.of(true),
		});
	}, [cmReady, value]);

	// Sync readOnly & aria attributes
	useEffect(() => {
		const rt = runtimeRef.current;
		if (!rt || !cmReady) return;
		const attrs: Record<string, string> = { "aria-label": ariaLabel };
		if (readOnly) attrs["aria-readonly"] = "true";
		if (id) attrs.id = id;
		rt.view.dispatch({
			effects: [
				rt.readOnlyCompartment.reconfigure([
					rt.EditorState.readOnly.of(readOnly),
					rt.EditorView.editable.of(!readOnly),
				]),
				rt.ariaCompartment.reconfigure(
					rt.EditorView.contentAttributes.of(attrs),
				),
			],
		});
	}, [ariaLabel, cmReady, id, readOnly]);

	// Sync errorLine marker
	useEffect(() => {
		const rt = runtimeRef.current;
		if (!rt || !cmReady) return;
		rt.view.dispatch({
			effects: rt.setErrorLineEffect.of(
				errorLine !== null && errorLine >= 1 ? errorLine : null,
			),
		});
	}, [cmReady, errorLine]);

	// Sync jumpToLine scrolling/highlighting (seq re-triggers even on same line)
	const jumpLineNum = jumpToLine?.line ?? null;
	const jumpSeq = jumpToLine?.seq ?? null;
	useEffect(() => {
		if (jumpLineNum === null || jumpLineNum < 1) return;
		void jumpSeq;
		const rt = runtimeRef.current;
		if (rt && cmReady) {
			const ln = clampLine(jumpLineNum, rt.view.state.doc.lines);
			const lineInfo = rt.view.state.doc.line(ln);
			const effects: StateEffect<unknown>[] = [
				rt.setJumpLineEffect.of(ln),
				rt.EditorView.scrollIntoView(lineInfo.from, { y: "center" }),
			];
			rt.view.dispatch({
				selection: { anchor: lineInfo.from },
				effects,
			});
			rt.view.focus();
			return;
		}
		// Fallback textarea line jump when CodeMirror is not mounted
		const ta = textareaRef.current;
		if (ta) {
			const lines = valueRef.current.split("\n");
			const target = clampLine(jumpLineNum, lines.length);
			let offset = 0;
			for (let i = 0; i < target - 1; i++) {
				offset += (lines[i]?.length ?? 0) + 1;
			}
			const end = offset + (lines[target - 1]?.length ?? 0);
			ta.focus();
			ta.setSelectionRange(offset, end);
		}
	}, [cmReady, jumpLineNum, jumpSeq]);

	const rootClass = className
		? `yaml-code-editor ${className}`
		: "yaml-code-editor";

	return (
		<div
			className={rootClass}
			data-editor-mode={cmReady ? "codemirror" : "fallback"}
			data-error-line={errorLine ?? undefined}
			data-jump-line={jumpToLine?.line ?? undefined}
		>
			{canMountCodeMirror() && <div ref={hostRef} />}
			{!cmReady &&
				(readOnly ? (
					<pre
						id={id}
						role="document"
						aria-label={ariaLabel}
						className="code-block mono"
						style={{
							minHeight,
							...(maxHeight ? { maxHeight, overflowY: "auto" as const } : {}),
							margin: 0,
							background: "#181715",
							color: "#faf9f5",
							border: "1px solid #33312d",
							borderRadius: "var(--radius-md, 8px)",
							padding: "12px",
							fontSize: "12.5px",
							lineHeight: "1.55",
							whiteSpace: "pre-wrap",
							overflowX: "auto",
						}}
					>
						{value}
					</pre>
				) : (
					<textarea
						ref={textareaRef}
						id={id}
						aria-label={ariaLabel}
						className="mono"
						spellCheck={false}
						value={value}
						onChange={(e) => onChange?.(e.target.value)}
						onKeyDown={(e) => {
							if (e.key === "Escape") {
								e.stopPropagation();
								return;
							}
							if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
								e.preventDefault();
								onSave?.();
							}
						}}
						style={{
							width: "100%",
							minHeight,
							...(maxHeight ? { maxHeight, overflowY: "auto" as const } : {}),
							padding: "12px",
							border: "1px solid #33312d",
							borderRadius: "var(--radius-md, 8px)",
							background: "#181715",
							color: "#faf9f5",
							fontSize: "12.5px",
							lineHeight: "1.55",
							resize: "vertical",
						}}
					/>
				))}
		</div>
	);
}
