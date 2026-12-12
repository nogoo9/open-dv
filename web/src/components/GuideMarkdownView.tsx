import type { GuideBlock, GuideInlineSpan } from "../build-static";
import { GuideDiagram } from "./GuideDiagrams";

export function sanitizeGuideUrl(raw: string): string | null {
	const t = raw.trim();
	if (!t) return null;
	if (t.startsWith("#")) return t;
	if (t.startsWith("/") && !t.startsWith("//")) return t;
	try {
		const u = new URL(t);
		if (u.protocol === "https:" || u.protocol === "http:") return u.toString();
		return null;
	} catch {
		return null;
	}
}

function spanText(spans: GuideInlineSpan[]): string {
	return spans.map((s) => s.text).join("");
}

function InlineSpans({ spans }: { spans: GuideInlineSpan[] }) {
	const counts = new Map<string, number>();
	return (
		<>
			{spans.map((s) => {
				const raw = `${s.kind}:${s.text}`;
				const n = (counts.get(raw) ?? 0) + 1;
				counts.set(raw, n);
				const k = `${raw}#${n}`;
				if (s.kind === "strong") return <strong key={k}>{s.text}</strong>;
				if (s.kind === "em") return <em key={k}>{s.text}</em>;
				if (s.kind === "code")
					return (
						<code key={k} className="mono">
							{s.text}
						</code>
					);
				if (s.kind === "link") {
					const safe = sanitizeGuideUrl(s.href);
					if (!safe) return <span key={k}>{s.text}</span>;
					return (
						<a
							key={k}
							href={safe}
							rel={safe.startsWith("http") ? "noopener noreferrer" : undefined}
							target={safe.startsWith("http") ? "_blank" : undefined}
						>
							{s.text}
						</a>
					);
				}
				return <span key={k}>{s.text}</span>;
			})}
		</>
	);
}

export function GuideMarkdownView({
	blocks,
	strict = false,
}: {
	blocks: GuideBlock[];
	strict?: boolean | undefined;
}) {
	const blockCounts = new Map<string, number>();
	return (
		<div className="stack-md">
			{blocks.map((b) => {
				const rawKey =
					b.kind === "heading" || b.kind === "diagram"
						? `${b.kind}:${b.id}`
						: b.kind === "code"
							? `code:${b.language}:${b.text.slice(0, 24)}`
							: b.kind;
				const bn = (blockCounts.get(rawKey) ?? 0) + 1;
				blockCounts.set(rawKey, bn);
				const k = `${rawKey}#${bn}`;
				if (b.kind === "diagram")
					return <GuideDiagram key={k} id={b.id} strict={strict} />;
				if (b.kind === "heading") {
					if (b.level === 1)
						return (
							<h1 key={k} id={b.id} className="h1-serif">
								{b.text}
							</h1>
						);
					if (b.level === 2)
						return (
							<h2
								key={k}
								id={b.id}
								className="h2-serif"
								style={{ marginTop: 12 }}
							>
								{b.text}
							</h2>
						);
					if (b.level === 3)
						return (
							<h3 key={k} id={b.id} style={{ fontSize: "1.05rem", margin: 0 }}>
								{b.text}
							</h3>
						);
					return (
						<h4 key={k} id={b.id} style={{ fontSize: "0.95rem", margin: 0 }}>
							{b.text}
						</h4>
					);
				}
				if (b.kind === "paragraph") {
					return (
						<p key={k} style={{ margin: 0, lineHeight: 1.65 }}>
							<InlineSpans spans={b.spans} />
						</p>
					);
				}
				if (b.kind === "blockquote") {
					return (
						<blockquote
							key={k}
							className="card-subtle"
							style={{
								margin: 0,
								borderLeft: "3px solid var(--primary)",
								paddingLeft: 12,
							}}
						>
							<InlineSpans spans={b.spans} />
						</blockquote>
					);
				}
				if (b.kind === "code") {
					return (
						<section key={k} aria-label={`${b.language} code snippet`}>
							<pre className="code-block mono">
								<code>{b.text}</code>
							</pre>
						</section>
					);
				}
				if (b.kind === "list") {
					const Tag = b.ordered ? "ol" : "ul";
					const itemCounts = new Map<string, number>();
					return (
						<Tag
							key={k}
							className="stack-xs"
							style={{ margin: 0, paddingLeft: 20 }}
						>
							{b.items.map((item) => {
								const t = spanText(item);
								const ic = (itemCounts.get(t) ?? 0) + 1;
								itemCounts.set(t, ic);
								return (
									<li key={`${k}-${t}#${ic}`} style={{ lineHeight: 1.55 }}>
										<InlineSpans spans={item} />
									</li>
								);
							})}
						</Tag>
					);
				}
				const headCounts = new Map<string, number>();
				const rowCounts = new Map<string, number>();
				return (
					<div key={k} className="table-scroll-region">
						<table className="responsive-table">
							<thead>
								<tr>
									{b.headers.map((h) => {
										const t = spanText(h);
										const hc = (headCounts.get(t) ?? 0) + 1;
										headCounts.set(t, hc);
										return (
											<th key={`${k}-h-${t}#${hc}`}>
												<InlineSpans spans={h} />
											</th>
										);
									})}
								</tr>
							</thead>
							<tbody>
								{b.rows.map((row) => {
									const rt = row.map(spanText).join("|");
									const rc = (rowCounts.get(rt) ?? 0) + 1;
									rowCounts.set(rt, rc);
									const rk = `${k}-r-${rt}#${rc}`;
									const cellCounts = new Map<string, number>();
									return (
										<tr key={rk}>
											{row.map((cell) => {
												const ct = spanText(cell);
												const cc = (cellCounts.get(ct) ?? 0) + 1;
												cellCounts.set(ct, cc);
												return (
													<td key={`${rk}-c-${ct}#${cc}`}>
														<InlineSpans spans={cell} />
													</td>
												);
											})}
										</tr>
									);
								})}
							</tbody>
						</table>
					</div>
				);
			})}
		</div>
	);
}
