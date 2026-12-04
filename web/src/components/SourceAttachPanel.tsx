import { useState } from "react";
import { api, parseProblemDetails } from "../api/client";
import type { ProblemDetails } from "../api/openapi";
import { useProjectStore } from "../store/projectStore";

export interface SourceAttachPanelProps {
	projectId: string;
	onAttached: () => Promise<void>;
	onProblem: (p: ProblemDetails | null) => void;
}

const SOURCE_KINDS = [
	"sqlite",
	"duckdb",
	"parquet",
	"csv",
	"xlsx",
	"databricks_uc",
	"pdf",
	"markdown",
	"docx",
] as const;

export function SourceAttachPanel({
	projectId,
	onAttached,
	onProblem,
}: SourceAttachPanelProps) {
	const announce = useProjectStore((s) => s.announce);
	const [mode, setMode] = useState<"upload" | "path">("upload");
	const [kind, setKind] = useState<string>("sqlite");
	const [uri, setUri] = useState("");
	const [sidecarsText, setSidecarsText] = useState("");
	const [includeComments, setIncludeComments] = useState(true);
	const [file, setFile] = useState<File | null>(null);
	const [busy, setBusy] = useState(false);

	const submitPath = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!uri.trim() || busy) return;
		setBusy(true);
		onProblem(null);
		try {
			const sidecars = sidecarsText
				.split(/[\n,]/)
				.map((s) => s.trim())
				.filter(Boolean);
			await api.attachSource(projectId, {
				kind,
				uri_or_filename: uri.trim(),
				include_catalog_comments: includeComments,
				sidecar_paths: sidecars,
				profile_timeout_seconds: 30,
			});
			setUri("");
			setSidecarsText("");
			await onAttached();
			announce("polite", "Source attached.");
		} catch (err) {
			onProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	const submitUpload = async (e: React.FormEvent) => {
		e.preventDefault();
		if (!file || busy) return;
		setBusy(true);
		onProblem(null);
		try {
			const fd = new FormData();
			fd.append("file", file);
			fd.append("include_catalog_comments", String(includeComments));
			await api.uploadSource(projectId, fd);
			setFile(null);
			await onAttached();
			announce("polite", `Uploaded ${file.name}.`);
		} catch (err) {
			onProblem(parseProblemDetails(err));
		} finally {
			setBusy(false);
		}
	};

	return (
		<section className="card-subtle stack-sm">
			<div className="row-between">
				<strong className="text-sm">
					Attach Structured or Document Source
				</strong>
				<div className="row" style={{ gap: 4 }}>
					<button
						type="button"
						className={`btn btn-sm ${mode === "upload" ? "btn-primary" : ""}`}
						onClick={() => setMode("upload")}
					>
						Upload File
					</button>
					<button
						type="button"
						className={`btn btn-sm ${mode === "path" ? "btn-primary" : ""}`}
						onClick={() => setMode("path")}
					>
						Path / Databricks
					</button>
				</div>
			</div>

			{mode === "upload" ? (
				<form className="row" onSubmit={(e) => void submitUpload(e)}>
					<input
						type="file"
						aria-label="Upload source file"
						onChange={(e) => setFile(e.target.files?.[0] ?? null)}
					/>
					<label className="radio-row text-sm">
						<input
							type="checkbox"
							checked={includeComments}
							onChange={(e) => setIncludeComments(e.target.checked)}
						/>
						<span>Catalog comments</span>
					</label>
					<button
						type="submit"
						className="btn btn-primary btn-sm"
						disabled={busy || !file}
					>
						{busy ? "Uploading..." : "Upload & Profile"}
					</button>
				</form>
			) : (
				<form className="stack-xs" onSubmit={(e) => void submitPath(e)}>
					<div className="row">
						<select
							className="select"
							style={{ maxWidth: 160 }}
							aria-label="Source kind"
							value={kind}
							onChange={(e) => setKind(e.target.value)}
						>
							{SOURCE_KINDS.map((k) => (
								<option key={k} value={k}>
									{k}
								</option>
							))}
						</select>
						<input
							className="input mono"
							style={{ flex: "1 1 220px" }}
							aria-label="Workspace path or URI"
							placeholder="sample.sqlite or databricks://..."
							value={uri}
							onChange={(e) => setUri(e.target.value)}
						/>
					</div>
					<div className="row-between">
						<input
							className="input mono"
							style={{ flex: "1 1 200px" }}
							aria-label="Optional sidecar glossary paths"
							placeholder="Optional sidecar CSV/XLSX/MD paths (comma-separated)"
							value={sidecarsText}
							onChange={(e) => setSidecarsText(e.target.value)}
						/>
						<label className="radio-row text-sm">
							<input
								type="checkbox"
								checked={includeComments}
								onChange={(e) => setIncludeComments(e.target.checked)}
							/>
							<span>Comments</span>
						</label>
						<button
							type="submit"
							className="btn btn-primary btn-sm"
							disabled={busy || !uri.trim()}
						>
							{busy ? "Attaching..." : "Attach"}
						</button>
					</div>
				</form>
			)}
		</section>
	);
}
