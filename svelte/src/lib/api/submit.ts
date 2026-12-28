import * as m from '#lib/paraglide/messages.js';

/** The RFC 9457 body, carried on the thrown error. Most callers only need the
 *  message, but a `code` the UI can ACT on (rather than print) needs the
 *  `context` the API sent with it — `template_already_instantiated` ships the
 *  id of the project you already have, so the picker can open it instead of
 *  leaving you at a dead end. */
type Problem = {
	type?: string;
	title?: string;
	status?: number;
	detail?: string;
	instance?: string;
	code?: string;
	context?: Record<string, unknown>;
	request_id?: string;
};

/** One failure shape across generated JSON calls and bespoke binary
 *  transports. HTTP status remains machine-readable for retry policy while the
 *  RFC 9457 body remains available for contextual recovery. */
export class ApiProblemError extends Error {
	readonly status: number | undefined;
	readonly problem: Problem | undefined;

	constructor(problem?: Problem, status?: number, fallback: string = m.request_failed()) {
		super(problemMessage(problem, fallback));
		this.name = 'ApiProblemError';
		this.status = status ?? problem?.status;
		this.problem = problem;
	}
}

/** The problem body behind a thrown error, or `undefined` for anything else —
 *  a network failure, or an error from somewhere that never saw the API. */
export function problemOf(error: unknown): Problem | undefined {
	return (error as { problem?: Problem } | null)?.problem;
}

export function statusOf(error: unknown): number | undefined {
	const value = (error as { status?: unknown } | null)?.status;
	return typeof value === 'number' ? value : problemOf(error)?.status;
}

/** An openapi-fetch result for a form that shows its own errors: a request that
 *  never got an answer (offline, server restarting) is an `error` with no
 *  `response`, instead of a throw that leaves the form stuck as busy. */
export async function settled<T extends { response: Response }>(
	request: Promise<T>
): Promise<Omit<T, 'response'> & { response?: Response }> {
	try {
		return await request;
	} catch (error) {
		return { error } as unknown as Omit<T, 'response'>;
	}
}

/** The options of a request about one project: `api.GET('…/{project_id}/…', forProject(id))`. */
export const forProject = (project_id: string) => ({ params: { path: { project_id } } });

/** Turn an openapi-fetch `{ data, error }` result into its data, or throw a
 *  human-readable error — the single result contract for queries + mutations. */
export function unwrap<T>(
	result: { data?: T; error?: unknown; response?: Response },
	fallback: string = m.request_failed()
): T {
	if (result.error || result.data == null) {
		throwApiProblem(result.error, result.response, fallback);
	}
	return result.data;
}

export function throwApiProblem(
	error: unknown,
	response?: Response,
	fallback: string = m.request_failed()
): never {
	throw new ApiProblemError(asProblem(error), response?.status, fallback);
}

/** Parse a failed native-fetch response without losing its RFC 9457 payload. */
export async function apiProblemFromResponse(
	response: Response,
	fallback: string = m.request_failed_http({ status: response.status })
): Promise<ApiProblemError> {
	let problem: Problem | undefined;
	try {
		problem = asProblem(await response.json());
	} catch {
		// An upstream proxy may return HTML/plain text; status still drives policy.
	}
	return new ApiProblemError(problem, response.status, fallback);
}

/** TanStack read retry contract: one retry for network and 5xx failures, none
 *  for cancellation or deterministic 4xx responses. */
export function shouldRetryQuery(failureCount: number, error: unknown): boolean {
	if (failureCount >= 1 || isAbortError(error)) return false;
	const status = statusOf(error);
	return status === undefined || status >= 500;
}

// Shared mapping of an RFC 9457 problem+json error (what the GHSCI API returns)
// into a human message for the UI. Reused by every config section.
export function problemMessage(error: unknown, fallback: string = m.request_failed()): string {
	// A native fetch rejection is a TypeError carrying the browser's own wording
	// ("Failed to fetch", "NetworkError when attempting to fetch resource"). It is
	// not an RFC 9457 problem and names nothing the user can act on, so the
	// caller's fallback — which at least says WHICH operation failed — wins.
	if (error instanceof TypeError) return fallback;
	if (error && typeof error === 'object') {
		const e = error as Record<string, unknown>;

		// Prefer field-level validation errors over the generic detail: a
		// request_validation_failed carries context.errors: [{ loc, msg, type }],
		// which tells the user WHICH fields to fix — whereas its detail is the
		// useless "The request body did not validate against the expected schema."
		const ctx = e.context as Record<string, unknown> | undefined;
		const fields = fieldErrorMessage(ctx?.errors);
		if (fields) return fields;

		if (typeof e.detail === 'string' && e.detail) return e.detail;
		if (typeof e.title === 'string' && e.title) return e.title;
		if (typeof e.message === 'string' && e.message) return e.message;
	}
	return fallback;
}

function asProblem(value: unknown): Problem | undefined {
	if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
	return value as Problem;
}

function isAbortError(error: unknown): boolean {
	return (error as { name?: unknown } | null)?.name === 'AbortError';
}

/** Turn Pydantic's `context.errors` ([{ loc, msg }]) into a deduped,
 *  human-readable list of what to fix (e.g. "region is required; sources is
 *  required"), or `null` when there are none. */
function fieldErrorMessage(errs: unknown): string | null {
	if (!Array.isArray(errs)) return null;
	const lines = errs.map((item: { loc?: unknown[]; msg?: string }) => {
		// Drop the leading "body" segment Pydantic prepends; join the rest as a
		// dotted field path (e.g. ["body","sources","osm"] → "sources.osm").
		const loc = Array.isArray(item.loc) ? item.loc.filter((s) => s !== 'body').join('.') : '';
		const msg = item.msg ?? '';
		return !loc
			? msg
			: msg === 'Field required'
				? m.request_field_required({ field: loc })
				: `${loc}: ${msg}`;
	});
	return [...new Set(lines.filter(Boolean))].join('; ') || null;
}
