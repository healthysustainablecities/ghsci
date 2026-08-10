// "I clicked Run on a template, then had to sign in." What survives the round
// trip (21_MULTI_USER.md §6.4).
//
// It carries the template's VERSION and HASH, not just its id: the user is sent
// back to a confirmation showing the settings and estimates they were promised,
// and instantiating against a template that changed while they were signing in
// must be a 409 rather than a silent substitution. The server enforces that;
// this is what gives it something to compare.
//
// `sessionStorage`, not `localStorage`: the intent belongs to this tab and this
// sitting. A stale one surfacing in a new window a week later would offer to
// create a project nobody asked for.
//
// It is NEVER an instruction to instantiate. Restoring it re-opens the
// confirmation — the explicit confirm still has to happen, because deletion is
// durable and uncancellable and a project nobody agreed to is real cleanup work.

const KEY = 'ghsci:template-intent';

export type TemplateIntent = {
	templateId: string;
	templateVersion: string;
	templateHash: string;
	/** Where to land afterwards. Validated on the way OUT, not only in. */
	returnTo: string;
};

/** Same rule the login page applies to `?next=`: a site-relative path, and not
 *  a protocol-relative `//evil.example` that a browser reads as another host. */
export function safeReturnPath(candidate: string | null | undefined): string {
	return candidate && candidate.startsWith('/') && !candidate.startsWith('//') ? candidate : '/';
}

export function rememberTemplateIntent(intent: TemplateIntent): void {
	if (typeof sessionStorage === 'undefined') return;
	try {
		sessionStorage.setItem(
			KEY,
			JSON.stringify({ ...intent, returnTo: safeReturnPath(intent.returnTo) })
		);
	} catch {
		// A private-mode browser with storage disabled. The user still signs in;
		// they just land on the picker instead of the template they clicked.
	}
}

/** Read and CLEAR. One-shot by construction: a restored intent that stayed put
 *  would re-offer the same project on every later visit to the picker. */
export function takeTemplateIntent(): TemplateIntent | null {
	if (typeof sessionStorage === 'undefined') return null;
	try {
		const raw = sessionStorage.getItem(KEY);
		sessionStorage.removeItem(KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw) as Partial<TemplateIntent>;
		if (!parsed.templateId || !parsed.templateVersion || !parsed.templateHash) return null;
		return {
			templateId: parsed.templateId,
			templateVersion: parsed.templateVersion,
			templateHash: parsed.templateHash,
			returnTo: safeReturnPath(parsed.returnTo)
		};
	} catch {
		return null;
	}
}
