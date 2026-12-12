import React from "react";
import { GuideDiagram } from "../../../../web/src/components/GuideDiagrams";
import { sanitizeGuideUrl } from "../../../../web/src/components/GuideMarkdownView";
import { withBase } from "../lib/base-path";
import {
	type BlogBlock,
	type BlogInline,
	inlinePlainText,
	type MathElementNode,
} from "../lib/blog-ast";
import { YoutubeFacade } from "./YoutubeFacade";

const ALERT_LABELS = {
	NOTE: "Note",
	TIP: "Tip",
	IMPORTANT: "Important",
	WARNING: "Warning",
	CAUTION: "Caution",
} as const;

const mkEl = React.createElement as (
	tag: string,
	props: Record<string, string> | null,
	...children: React.ReactNode[]
) => React.ReactElement;

function makeKeyer(): (base: string) => string {
	const counts = new Map<string, number>();
	return (base: string): string => {
		const n = (counts.get(base) ?? 0) + 1;
		counts.set(base, n);
		return `${base}#${n}`;
	};
}

function MathTree({
	node,
}: {
	readonly node: MathElementNode;
}): React.JSX.Element {
	const keyOf = makeKeyer();
	const children = node.children.map((child) =>
		typeof child === "string"
			? child
			: React.createElement(MathTree, {
					key: keyOf(child.tag),
					node: child,
				}),
	);
	return mkEl(node.tag, node.attrs ? { ...node.attrs } : null, ...children);
}

function resolveBlogHref(
	raw: string,
	basePath?: string | undefined,
): string | null {
	const safe = sanitizeGuideUrl(raw);
	if (!safe) return null;
	return safe.startsWith("/") && !safe.startsWith("//")
		? withBase(safe, basePath)
		: safe;
}

function inlineKey(node: BlogInline): string {
	if (node.kind === "text" || node.kind === "code") {
		return `${node.kind}:${node.text.slice(0, 24)}`;
	}
	if (node.kind === "math") return `math:${node.tex.slice(0, 24)}`;
	if (node.kind === "link") return `link:${node.href.slice(0, 24)}`;
	if (node.kind === "br") return "br";
	return `${node.kind}:${inlinePlainText(node.children).slice(0, 24)}`;
}

function InlineNodes({
	nodes,
	basePath,
}: {
	readonly nodes: readonly BlogInline[];
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	const keyOf = makeKeyer();
	return (
		<>
			{nodes.map((node) => {
				const k = keyOf(inlineKey(node));
				switch (node.kind) {
					case "text":
						return <React.Fragment key={k}>{node.text}</React.Fragment>;
					case "strong":
						return (
							<strong key={k}>
								<InlineNodes nodes={node.children} basePath={basePath} />
							</strong>
						);
					case "em":
						return (
							<em key={k}>
								<InlineNodes nodes={node.children} basePath={basePath} />
							</em>
						);
					case "del":
						return (
							<del key={k}>
								<InlineNodes nodes={node.children} basePath={basePath} />
							</del>
						);
					case "code":
						return (
							<code key={k} className="mono">
								{node.text}
							</code>
						);
					case "br":
						return <br key={k} />;
					case "math":
						return <MathTree key={k} node={node.tree} />;
					case "link": {
						const href = resolveBlogHref(node.href, basePath);
						if (!href) {
							return (
								<span key={k}>
									<InlineNodes nodes={node.children} basePath={basePath} />
								</span>
							);
						}
						const external = href.startsWith("http");
						return (
							<a
								key={k}
								href={href}
								rel={external ? "noopener noreferrer" : undefined}
								target={external ? "_blank" : undefined}
							>
								<InlineNodes nodes={node.children} basePath={basePath} />
							</a>
						);
					}
					default:
						return null;
				}
			})}
		</>
	);
}

function renderHeading(
	b: Extract<BlogBlock, { readonly kind: "heading" }>,
	key: string,
	basePath?: string | undefined,
): React.JSX.Element {
	const content = <InlineNodes nodes={b.children} basePath={basePath} />;
	switch (b.level) {
		case 1:
			return (
				<h1 key={key} id={b.id} className="h1-serif">
					{content}
				</h1>
			);
		case 2:
			return (
				<h2 key={key} id={b.id} className="h2-serif" style={{ marginTop: 12 }}>
					{content}
				</h2>
			);
		case 3:
			return (
				<h3 key={key} id={b.id} style={{ fontSize: "1.05rem", margin: 0 }}>
					{content}
				</h3>
			);
		case 4:
			return (
				<h4 key={key} id={b.id} style={{ fontSize: "0.98rem", margin: 0 }}>
					{content}
				</h4>
			);
		case 5:
			return (
				<h5 key={key} id={b.id} className="blog-h5">
					{content}
				</h5>
			);
		case 6:
			return (
				<h6 key={key} id={b.id} className="blog-h6">
					{content}
				</h6>
			);
	}
}

function blockBaseKey(b: BlogBlock): string {
	switch (b.kind) {
		case "heading":
		case "diagram":
			return `${b.kind}:${b.id}`;
		case "code":
			return `code:${b.language}:${b.text.slice(0, 20)}`;
		case "image":
			return `image:${b.src}`;
		case "mermaid":
			return `mermaid:${b.code.slice(0, 20)}`;
		case "youtube":
			return `youtube:${b.ytId}`;
		case "math_block":
			return `math:${b.tex.slice(0, 20)}`;
		default:
			return b.kind;
	}
}

function BlockList({
	blocks,
	basePath,
	compactParagraph = false,
}: {
	readonly blocks: readonly BlogBlock[];
	readonly basePath?: string | undefined;
	readonly compactParagraph?: boolean | undefined;
}): React.JSX.Element {
	const keyOf = makeKeyer();
	return (
		<>
			{blocks.map((b) => {
				const k = keyOf(blockBaseKey(b));
				switch (b.kind) {
					case "diagram":
						return <GuideDiagram key={k} id={b.id} strict />;
					case "mermaid":
						return (
							<figure
								key={k}
								className="blog-mermaid-figure"
								data-mermaid-figure
							>
								<div
									className="blog-mermaid-toolbar"
									role="toolbar"
									aria-label="Diagram controls"
								>
									<span className="blog-mermaid-badge">Diagram</span>
									<div className="blog-mermaid-actions">
										<button
											type="button"
											className="blog-mermaid-btn"
											data-mermaid-zoom="out"
											aria-label="Zoom out"
										>
											−
										</button>
										<button
											type="button"
											className="blog-mermaid-btn"
											data-mermaid-zoom="reset"
											aria-label="Reset zoom"
										>
											100%
										</button>
										<button
											type="button"
											className="blog-mermaid-btn"
											data-mermaid-zoom="in"
											aria-label="Zoom in"
										>
											+
										</button>
										<button
											type="button"
											className="blog-mermaid-btn blog-mermaid-expand"
											data-mermaid-expand
											aria-label="Expand diagram"
										>
											Expand
										</button>
									</div>
								</div>
								<div className="blog-mermaid-wrap" data-mermaid-wrap>
									<pre className="mermaid">{b.code}</pre>
								</div>
							</figure>
						);
					case "hr":
						return <hr key={k} className="blog-hr" />;
					case "heading":
						return renderHeading(b, k, basePath);
					case "paragraph":
						return (
							<p
								key={k}
								style={
									compactParagraph
										? { margin: 0, lineHeight: 1.55 }
										: { margin: 0, lineHeight: 1.65 }
								}
							>
								<InlineNodes nodes={b.children} basePath={basePath} />
							</p>
						);
					case "blockquote":
						if (b.alertKind) {
							const slug = b.alertKind.toLowerCase();
							return (
								<aside key={k} className={`blog-callout blog-callout--${slug}`}>
									<p className="blog-callout-label">
										{ALERT_LABELS[b.alertKind]}
									</p>
									<BlockList blocks={b.blocks} basePath={basePath} />
								</aside>
							);
						}
						return (
							<blockquote key={k} className="card-subtle blog-blockquote">
								<BlockList blocks={b.blocks} basePath={basePath} />
							</blockquote>
						);
					case "list": {
						const ListTag = b.ordered ? "ol" : "ul";
						const itemKey = makeKeyer();
						return (
							<ListTag
								key={k}
								className="stack-xs blog-list"
								start={b.ordered && b.start ? b.start : undefined}
							>
								{b.items.map((item) => (
									<li key={itemKey(k)} style={{ lineHeight: 1.55 }}>
										<BlockList
											blocks={item.blocks}
											basePath={basePath}
											compactParagraph
										/>
									</li>
								))}
							</ListTag>
						);
					}
					case "code":
						return (
							<section key={k} aria-label={`${b.language} code snippet`}>
								<pre className="code-block mono">
									<code>{b.text}</code>
								</pre>
							</section>
						);
					case "math_block":
						return (
							<section
								key={k}
								className="blog-math-block"
								aria-label="Mathematical formula"
							>
								<MathTree node={b.tree} />
							</section>
						);
					case "table": {
						const headKey = makeKeyer();
						const rowKey = makeKeyer();
						return (
							<div key={k} className="table-scroll-region">
								<table className="responsive-table">
									<thead>
										<tr>
											{b.headers.map((h) => (
												<th key={headKey(inlinePlainText(h).slice(0, 20))}>
													<InlineNodes nodes={h} basePath={basePath} />
												</th>
											))}
										</tr>
									</thead>
									<tbody>
										{b.rows.map((row) => {
											const rk = rowKey(
												row
													.map((c) => inlinePlainText(c).slice(0, 12))
													.join("|"),
											);
											const cellKey = makeKeyer();
											return (
												<tr key={rk}>
													{row.map((cell) => (
														<td key={cellKey(rk)}>
															<InlineNodes nodes={cell} basePath={basePath} />
														</td>
													))}
												</tr>
											);
										})}
									</tbody>
								</table>
							</div>
						);
					}
					case "image": {
						const srcUrl = withBase(b.src, basePath);
						const titleText = b.caption ?? b.alt;
						return (
							<figure key={k} className="blog-figure">
								<button
									type="button"
									className="blog-figure-trigger"
									data-lightbox-image={srcUrl}
									data-lightbox-title={titleText}
									aria-label={`Zoom image: ${titleText}`}
								>
									{b.width !== undefined && b.height !== undefined ? (
										<img
											src={srcUrl}
											alt={b.alt}
											loading="lazy"
											width={b.width}
											height={b.height}
										/>
									) : (
										<img src={srcUrl} alt={b.alt} loading="lazy" />
									)}
								</button>
								{b.caption ? <figcaption>{b.caption}</figcaption> : null}
							</figure>
						);
					}
					case "youtube":
						return (
							<div key={k} className="blog-video-embed">
								<YoutubeFacade
									ytId={b.ytId}
									title={b.title}
									posterUrl={withBase(b.posterPath, basePath)}
									posterAlt={b.posterAlt}
									triggerLabel="Play Video (privacy-enhanced YouTube)"
								/>
							</div>
						);
					default:
						return null;
				}
			})}
		</>
	);
}

export function BlogMarkdownView({
	blocks,
	basePath,
}: {
	readonly blocks: readonly BlogBlock[];
	readonly basePath?: string | undefined;
}): React.JSX.Element {
	return (
		<div className="stack-md">
			<BlockList blocks={blocks} basePath={basePath} />
		</div>
	);
}
