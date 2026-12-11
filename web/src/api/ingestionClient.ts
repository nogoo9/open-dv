import type * as T from "./ingestionTypes";
import {
	type DoctorResponse,
	API_ROUTES as R,
	buildApiRoute as br,
} from "./openapi";
import { SseStreamParser } from "./sse";

type S = AbortSignal;
type Q = Record<string, string | number | boolean | string[] | undefined>;
type ReqFn = <Out>(
	url: string,
	o?: {
		method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
		body?: unknown;
		signal?: S;
		query?: Q;
		responseType?: "json" | "text" | "blob" | "void";
		headers?: Record<string, string>;
	},
) => Promise<Out>;

export type CatalogQuery = {
	kind?: "all" | "table" | "document";
	needs_ocr?: boolean;
	source_id?: string;
	q?: string;
	limit?: number;
	offset?: number;
};

const sub = (pid: string, t: string, x?: Record<string, string>) =>
	br(t, x ? { project_id: pid, ...x } : { project_id: pid });

export function createIngestionApi(apiRequest: ReqFn) {
	return {
		getSystemDoctor: (s?: S) =>
			apiRequest<DoctorResponse>(R.systemDoctor, { signal: s }),
		enqueueStage1Upload: (pid: string, formData: FormData, s?: S) =>
			apiRequest<T.Stage1JobRecord>(sub(pid, R.stage1Upload), {
				method: "POST",
				body: formData,
				signal: s,
			}),
		enqueueStage1Ocr: (pid: string, body: T.Stage1OcrEnqueueReq, s?: S) =>
			apiRequest<T.Stage1JobRecord>(sub(pid, R.stage1Ocr), {
				method: "POST",
				body,
				signal: s,
			}),
		getStage1Jobs: (pid: string, s?: S) =>
			apiRequest<T.Stage1QueueSnapshotResp>(sub(pid, R.stage1Jobs), {
				signal: s,
			}),
		retryStage1Job: (pid: string, jobId: string, s?: S) =>
			apiRequest<T.Stage1JobRecord>(
				sub(pid, R.stage1JobRetry, { job_id: jobId }),
				{ method: "POST", signal: s },
			),
		deleteStage1Job: (pid: string, jobId: string, s?: S) =>
			apiRequest<undefined>(sub(pid, R.stage1Job, { job_id: jobId }), {
				method: "DELETE",
				responseType: "void",
				signal: s,
			}),
		listEvidenceCatalog: (pid: string, query: CatalogQuery = {}, s?: S) =>
			apiRequest<T.CatalogPageResp>(sub(pid, R.evidenceCatalog), {
				query: {
					...query,
					limit: query.limit ?? 50,
					offset: query.offset ?? 0,
				},
				signal: s,
			}),
	};
}

export interface StreamStage1EventsOptions {
	projectId: string;
	getLastSeq: () => number;
	signal: AbortSignal;
	onEvent: (ev: T.Stage1JobEvent) => void;
	onConnected?: (connected: boolean) => void;
	onDisconnected?: () => void;
	fetchImpl?: typeof fetch;
}

const STAGE1_BACKOFF = [250, 500, 1000, 2000] as const;

const sleepAbort = (ms: number, sig: AbortSignal): Promise<boolean> =>
	sig.aborted
		? Promise.resolve(false)
		: new Promise((res) => {
				const onA = () => {
					clearTimeout(timer);
					res(false);
				};
				const timer = setTimeout(() => {
					sig.removeEventListener("abort", onA);
					res(true);
				}, ms);
				sig.addEventListener("abort", onA, { once: true });
			});

export async function streamStage1JobEvents(
	o: StreamStage1EventsOptions,
): Promise<void> {
	const fetchFn = o.fetchImpl ?? globalThis.fetch;
	const url = br(R.stage1JobEvents, { project_id: o.projectId });
	let retries = 0;

	while (!o.signal.aborted) {
		try {
			const seq = o.getLastSeq();
			const headers: Record<string, string> = {
				Accept: "text/event-stream",
			};
			if (seq > 0) headers["Last-Event-ID"] = String(seq);

			const res = await fetchFn(url, { headers, signal: o.signal });
			if (!res.ok || !res.body) {
				o.onConnected?.(false);
				if (res.status >= 400 && res.status < 500) {
					o.onDisconnected?.();
					return;
				}
				throw new Error(`HTTP ${res.status}`);
			}
			o.onConnected?.(true);
			retries = 0;
			const reader = res.body.getReader();
			const decoder = new TextDecoder("utf-8");
			const parser = new SseStreamParser();
			while (!o.signal.aborted) {
				const { done, value } = await reader.read();
				const txt = done
					? decoder.decode()
					: decoder.decode(value, { stream: true });
				for (const frame of parser.feed(txt)) {
					try {
						const ev = JSON.parse(frame.data) as T.Stage1JobEvent;
						o.onEvent(ev);
					} catch {
						/* ignore malformed event payload */
					}
				}
				if (done) break;
			}
			o.onConnected?.(false);
		} catch {
			o.onConnected?.(false);
			if (o.signal.aborted) return;
		}
		if (o.signal.aborted) return;
		const delay =
			STAGE1_BACKOFF[Math.min(retries, STAGE1_BACKOFF.length - 1)] ?? 2000;
		retries += 1;
		const ok = await sleepAbort(delay, o.signal);
		if (!ok) return;
	}
}
