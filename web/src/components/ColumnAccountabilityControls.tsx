import type { ColumnAccountabilityResp } from "../api/openapi";

export interface ColumnAccountabilitySummaryProps {
	data: ColumnAccountabilityResp;
	hasUnsaved: boolean;
	onValidateAndSave?: () => void;
}

export function ColumnAccountabilitySummary({
	data,
	hasUnsaved,
	onValidateAndSave,
}: ColumnAccountabilitySummaryProps) {
	return (
		<>
			<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
				<span className="pill pill-ok">Mapped: {data.mapped_count}</span>
				<span className="pill pill-sal">
					Staged — Not Yet Accepted: {data.staged_unaccepted_count ?? 0}
				</span>
				<span className="pill pill-warn">
					Needs Confirmation: {data.needs_confirmation_count ?? 0}
				</span>
				<span className="pill pill-warn">
					Suggested System Exclusion: {data.suggested_exclusion_count}
				</span>
				<span
					className={`pill ${data.unmapped_count > 0 ? "pill-err" : "pill-ok"}`}
				>
					Unmapped: {data.unmapped_count}
				</span>
				<span className="pill pill-sal">
					Steward Excluded: {data.confirmed_exclusion_count}
				</span>
			</div>

			{data.commit_allowed ? (
				<div className="banner banner-ok row-between">
					<span>
						All {data.total_columns} active source column(s) are accounted for.
						Ready to validate and save.
					</span>
					{hasUnsaved && onValidateAndSave && (
						<button
							type="button"
							className="btn btn-primary btn-sm"
							onClick={onValidateAndSave}
						>
							Validate &amp; Save Changes
						</button>
					)}
				</div>
			) : (
				<div className="callout-amber text-sm">
					Confirm suggestions, confirm tentative matches, or map/exclude
					remaining columns below before saving.
				</div>
			)}
		</>
	);
}

export interface ColumnAccountabilityFilterBarProps {
	searchFilter: string;
	tableFilter: string;
	statusFilter: string;
	pageLimit: number;
	onSearchChange: (val: string) => void;
	onTableChange: (val: string) => void;
	onStatusChange: (val: string) => void;
	onLimitChange: (val: number) => void;
}

export function ColumnAccountabilityFilterBar({
	searchFilter,
	tableFilter,
	statusFilter,
	pageLimit,
	onSearchChange,
	onTableChange,
	onStatusChange,
	onLimitChange,
}: ColumnAccountabilityFilterBarProps) {
	return (
		<div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
			<input
				type="search"
				className="input"
				style={{ maxWidth: 180 }}
				aria-label="Search accountability columns"
				placeholder="Search column or table..."
				value={searchFilter}
				onChange={(e) => onSearchChange(e.target.value)}
			/>
			<input
				className="input mono"
				style={{ maxWidth: 160 }}
				aria-label="Filter by table_id"
				placeholder="Table ID..."
				value={tableFilter}
				onChange={(e) => onTableChange(e.target.value)}
			/>
			<select
				className="select"
				style={{ maxWidth: 190 }}
				aria-label="Filter accountability state"
				value={statusFilter}
				onChange={(e) => onStatusChange(e.target.value)}
			>
				<option value="">All states</option>
				<option value="NEEDS_CONFIRMATION">Needs Confirmation</option>
				<option value="SUGGESTED_EXCLUSION">Suggested Exclusion</option>
				<option value="UNMAPPED">Unmapped</option>
				<option value="STAGED_UNACCEPTED">Staged Unaccepted</option>
				<option value="CONFIRMED_EXCLUSION">Steward Excluded</option>
				<option value="MAPPED">Mapped</option>
			</select>
			<select
				className="select"
				style={{ maxWidth: 105 }}
				aria-label="Accountability page size"
				value={pageLimit}
				onChange={(e) => onLimitChange(Number(e.target.value))}
			>
				{[25, 50, 100, 200].map((sz) => (
					<option key={sz} value={sz}>
						{sz}/page
					</option>
				))}
			</select>
		</div>
	);
}

export interface ColumnAccountabilityPagerProps {
	offset: number;
	limit: number;
	entryCount: number;
	total: number;
	hasMore: boolean;
	onOffsetChange: (nextOffset: number) => void;
}

export function ColumnAccountabilityPager({
	offset,
	limit,
	entryCount,
	total,
	hasMore,
	onOffsetChange,
}: ColumnAccountabilityPagerProps) {
	return (
		<div className="row-between">
			<button
				type="button"
				className="btn btn-sm"
				disabled={offset === 0}
				onClick={() => onOffsetChange(Math.max(0, offset - limit))}
			>
				Prev
			</button>
			<span className="text-xs text-muted">
				{entryCount ? offset + 1 : 0}–{offset + entryCount} / {total}
			</span>
			<button
				type="button"
				className="btn btn-sm"
				disabled={!hasMore}
				onClick={() => onOffsetChange(offset + limit)}
			>
				Next
			</button>
		</div>
	);
}
