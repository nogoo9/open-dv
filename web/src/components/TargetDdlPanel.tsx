import { useEffect, useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ArtifactFileSpec } from "../api/openapi";

export interface TargetDdlPanelProps {
	projectId: string;
	targetId: string;
	compiledWaveKey?: string | number | null;
	fallbackFiles?: readonly string[];
}

function triggerBlobDownload(blob: Blob, filename: string): void {
	if (typeof document === "undefined") return;
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement("a");
	anchor.href = url;
	anchor.download = filename;
	document.body.appendChild(anchor);
	anchor.click();
	anchor.remove();
	URL.revokeObjectURL(url);
}

export function TargetDdlPanel({
	projectId,
	targetId,
	compiledWaveKey,
	fallbackFiles = [],
}: TargetDdlPanelProps) {
	const [loadedFiles, setLoadedFiles] = useState<{
		targetId: string;
		items: ArtifactFileSpec[];
	}>({ targetId: "", items: [] });
	const [fileQuery, setFileQuery] = useState<string>("");
	const [selectedPath, setSelectedPath] = useState<string>("");
	const [content, setContent] = useState<string>("");
	const [copied, setCopied] = useState(false);
	const [downloading, setDownloading] = useState(false);
	const [errText, setErrText] = useState<string | null>(null);
	const files = loadedFiles.targetId === targetId ? loadedFiles.items : [];

	useEffect(() => {
		if (!projectId || compiledWaveKey == null) {
			setLoadedFiles({ targetId: "", items: [] });
			setSelectedPath("");
			setContent("");
			setErrText(null);
			return;
		}
		const ac = new AbortController();
		setLoadedFiles({ targetId: "", items: [] });
		setSelectedPath("");
		setContent("");
		setErrText(null);
		void api
			.listStorageTargetFiles(projectId, targetId, ac.signal)
			.then((list) => {
				if (ac.signal.aborted) return;
				setLoadedFiles({ targetId, items: list });
				const preferred =
					list.find((f) => f.relpath.toLowerCase().endsWith(".sql")) ?? list[0];
				setSelectedPath((prev) =>
					prev && list.some((f) => f.relpath === prev)
						? prev
						: (preferred?.relpath ?? ""),
				);
			})
			.catch((err) => {
				if (!ac.signal.aborted) {
					setLoadedFiles({ targetId: "", items: [] });
					setErrText(parseProblemDetails(err).detail);
				}
			});
		return () => ac.abort();
	}, [projectId, targetId, compiledWaveKey]);

	useEffect(() => {
		const pathInTarget =
			loadedFiles.targetId === targetId &&
			loadedFiles.items.some((f) => f.relpath === selectedPath);
		if (
			!projectId ||
			!selectedPath ||
			!pathInTarget ||
			compiledWaveKey == null
		) {
			setContent("");
			return;
		}
		const ac = new AbortController();
		void api
			.getStorageTargetFile(projectId, targetId, selectedPath, ac.signal)
			.then((txt) => {
				if (!ac.signal.aborted) {
					setErrText(null);
					setContent(txt);
				}
			})
			.catch((err) => {
				if (!ac.signal.aborted) setErrText(parseProblemDetails(err).detail);
			});
		return () => ac.abort();
	}, [projectId, targetId, selectedPath, compiledWaveKey, loadedFiles]);

	const handleCopy = async () => {
		if (!content || typeof navigator === "undefined" || !navigator.clipboard)
			return;
		await navigator.clipboard.writeText(content);
		setCopied(true);
		setTimeout(() => setCopied(false), 1800);
	};

	const handleDownloadZip = async () => {
		if (!projectId || downloading) return;
		setDownloading(true);
		setErrText(null);
		try {
			const blob = await api.downloadStorageTargetBundle(projectId, targetId);
			triggerBlobDownload(blob, `${projectId}-${targetId}-ddl.zip`);
		} catch (err) {
			setErrText(parseProblemDetails(err).detail);
		} finally {
			setDownloading(false);
		}
	};

	const trimmedQuery = fileQuery.trim().toLowerCase();
	const filteredFiles = trimmedQuery
		? files.filter((f) => f.relpath.toLowerCase().includes(trimmedQuery))
		: files;

	return (
		<div className="stack-sm">
			<div className="row-between" style={{ flexWrap: "wrap", gap: 8 }}>
				<strong className="text-sm">
					Generated Files: ({files.length || fallbackFiles.length})
				</strong>
				<div className="row" style={{ gap: 8 }}>
					{files.length > 0 && (
						<input
							className="input mono"
							style={{ width: "min(220px, 100%)" }}
							aria-label="Filter generated files"
							placeholder="Filter files..."
							value={fileQuery}
							onChange={(e) => setFileQuery(e.target.value)}
						/>
					)}
					<button
						type="button"
						className="btn btn-secondary"
						disabled={downloading}
						onClick={() => void handleDownloadZip()}
					>
						{downloading ? "Downloading..." : "Download Compiled DDL (.zip)"}
					</button>
				</div>
			</div>
			{errText && <div className="banner banner-warn text-sm">{errText}</div>}
			{files.length > 0 ? (
				<div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
					{filteredFiles.map((f) => (
						<button
							key={f.relpath}
							type="button"
							className={`btn mono ${selectedPath === f.relpath ? "btn-primary" : "btn-secondary"}`}
							style={{
								padding: "4px 8px",
								fontSize: "0.78rem",
								whiteSpace: "normal",
								overflowWrap: "anywhere",
								textAlign: "left",
							}}
							onClick={() => setSelectedPath(f.relpath)}
						>
							{f.relpath}
						</button>
					))}
					{filteredFiles.length === 0 && (
						<span className="text-sm text-muted">
							No files match "{fileQuery}".
						</span>
					)}
				</div>
			) : (
				fallbackFiles.length > 0 && (
					<div className="mono text-sm">{fallbackFiles.join(", ")}</div>
				)
			)}
			{selectedPath && (
				<div className="stack-xs">
					<div className="row-between text-sm">
						<span className="mono text-muted">{selectedPath}</span>
						<button
							type="button"
							className="btn btn-secondary"
							disabled={!content}
							onClick={() => void handleCopy()}
						>
							{copied ? "Copied" : "Copy File"}
						</button>
					</div>
					<pre
						className="card-dark-inner mono text-sm"
						style={{ margin: 0, maxHeight: 260, overflow: "auto" }}
					>
						<code>{content}</code>
					</pre>
				</div>
			)}
		</div>
	);
}
