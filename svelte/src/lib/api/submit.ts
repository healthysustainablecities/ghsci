// Shared mapping of an RFC 9457 problem+json error (what the GHSCI API returns)
// into a human message for the UI. Reused by every config section.
export function problemMessage(error: unknown, fallback = 'Request failed.'): string {
	if (error && typeof error === 'object') {
		const e = error as Record<string, unknown>;
		if (typeof e.detail === 'string' && e.detail) return e.detail;

		// request_validation_failed carries context.errors: [{ loc, msg, type }]
		const ctx = e.context as Record<string, unknown> | undefined;
		const errs = ctx?.errors;
		if (Array.isArray(errs) && errs.length) {
			return errs
				.map((x) => {
					const item = x as { loc?: unknown[]; msg?: string };
					const loc = Array.isArray(item.loc) ? item.loc.join('.') : '';
					return loc ? `${loc}: ${item.msg}` : (item.msg ?? '');
				})
				.filter(Boolean)
				.join('; ');
		}
		if (typeof e.title === 'string' && e.title) return e.title;
	}
	return fallback;
}
