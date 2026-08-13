/** The RFC 9457 body, carried on the thrown error. Most callers only need the
 *  message, but a `code` the UI can ACT on (rather than print) needs the
 *  `context` the API sent with it — `template_already_instantiated` ships the
 *  id of the project you already have, so the picker can open it instead of
 *  leaving you at a dead end. */
export type Problem = { code?: string; context?: Record<string, unknown> };

/** The problem body behind a thrown error, or `undefined` for anything else —
 *  a network failure, or an error from somewhere that never saw the API. */
export function problemOf(error: unknown): Problem | undefined {
	return (error as { problem?: Problem } | null)?.problem;
}

/** Turn an openapi-fetch `{ data, error }` result into its data, or throw a
 *  human-readable error — the single result contract for queries + mutations. */
export function unwrap<T>(result: { data?: T; error?: unknown }): T {
	if (result.error || result.data == null) {
		throw Object.assign(new Error(problemMessage(result.error)), { problem: result.error });
	}
	return result.data;
}

// Shared mapping of an RFC 9457 problem+json error (what the GHSCI API returns)
// into a human message for the UI. Reused by every config section.
export function problemMessage(error: unknown, fallback = 'Request failed.'): string {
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
	}
	return fallback;
}

/** Turn Pydantic's `context.errors` ([{ loc, msg }]) into a deduped,
 *  human-readable list of what to fix (e.g. "region is required; sources is
 *  required"), or `null` when there are none. */
function fieldErrorMessage(errs: unknown): string | null {
	if (!Array.isArray(errs) || errs.length === 0) return null;
	const seen = new Set<string>();
	const lines: string[] = [];
	for (const x of errs) {
		const item = x as { loc?: unknown[]; msg?: string };
		// Drop the leading "body" segment Pydantic prepends; join the rest as a
		// dotted field path (e.g. ["body","sources","osm"] → "sources.osm").
		const loc = Array.isArray(item.loc) ? item.loc.filter((s) => s !== 'body').join('.') : '';
		const msg = item.msg ?? '';
		const line = !loc ? msg : msg === 'Field required' ? `${loc} is required` : `${loc}: ${msg}`;
		if (line && !seen.has(line)) {
			seen.add(line);
			lines.push(line);
		}
	}
	return lines.length ? lines.join('; ') : null;
}
