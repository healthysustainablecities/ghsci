// The client-side authentication surface (21_MULTI_USER.md §2.5, §9.3).
//
// Deliberately tiny: the session lives in an HttpOnly cookie the browser
// attaches on its own, so there is no token for JavaScript to hold. This store
// only mirrors "who am I" for the UI, and owns the identity-generation counter
// that makes a late response from user A unable to populate user B's view after
// a sign-out/sign-in on the same tab.
//
// NO import-time fetch: the constructor must not probe `/me` (an unauthenticated
// GET fired before the app decides what to do). The root layout calls
// `hydrate()` once the app is mounted.

import { adoptAccountLanguage } from '#lib/i18n/locale.js';
import { api } from '#lib/api/client.js';

// Mirrors the API's UserOut. `role` is a plain string (the server is the
// authority on privilege; the UI only reads it for presentation and the
// admin-link hint), so it stays `string` to match the generated schema.
type AuthUser = {
	id: string;
	email: string;
	display_name: string | null;
	role: string;
	mfa_required: boolean;
	/** The app language the user chose; null follows the browser. */
	ui_language?: string | null;
};

// `disabled` is distinct from `anonymous` and load-bearing: a deployment
// running GHSCI_AUTH__MODE=disabled has no auth routes mounted at all, so /me
// 404s. Treating that as "not signed in" would send a single-tenant deployment
// into a login redirect for a login page that cannot work. 404 ⇒ there is no
// auth subsystem, render the legacy app; 401 ⇒ auth is on and we are anonymous.
type AuthPhase =
	'unknown' | 'disabled' | 'unavailable' | 'anonymous' | 'pending_mfa' | 'authenticated';

class AuthStore {
	/** `unknown` until the first `/me` resolves; drives the app's boot gate. */
	phase = $state<AuthPhase>('unknown');
	user = $state<AuthUser | null>(null);
	hydrating = $state(false);

	/** Bumped on every identity change. A fetch started under one generation
	 *  whose response arrives after the generation moved on is discarded — the
	 *  cross-identity late-response guard the review asked for. */
	private generation = 0;

	get isAdmin(): boolean {
		return this.user?.role === 'admin';
	}

	/** Resolve the current session. Safe to call repeatedly (visibility change,
	 *  periodic revalidation). A 401 is the anonymous transition, never a
	 *  redirect — the client middleware excludes `/auth/*` from its redirect. */
	async hydrate(): Promise<void> {
		const gen = ++this.generation;
		this.hydrating = true;
		try {
			const { data, response } = await api.GET('/api/v1/auth/me');
			if (gen !== this.generation) return; // superseded by a newer identity change
			if (response.status === 404) {
				// No auth subsystem in this deployment (mode=disabled).
				this.user = null;
				this.phase = 'disabled';
				return;
			}
			if (response.status === 401) {
				this.user = null;
				this.phase = 'anonymous';
				return;
			}
			if (response.status !== 200 || !data) {
				// A 5xx or malformed success is an unavailable identity service,
				// never evidence that the browser is anonymous. Fail closed and
				// offer an explicit retry instead of redirecting to login.
				this.user = null;
				this.phase = 'unavailable';
				return;
			}
			this.user = data as AuthUser;
			this.phase = data.mfa_required ? 'pending_mfa' : 'authenticated';
			adoptAccountLanguage(data.ui_language);
		} catch {
			if (gen !== this.generation) return;
			this.user = null;
			this.phase = 'unavailable';
		} finally {
			if (gen === this.generation) this.hydrating = false;
		}
	}

	/** Called after a successful login/accept/verify so the UI updates without a
	 *  round-trip; still bumps the generation so stale fetches drop. */
	setUser(user: AuthUser): void {
		this.generation++;
		this.hydrating = false;
		this.user = user;
		this.phase = user.mfa_required ? 'pending_mfa' : 'authenticated';
		adoptAccountLanguage(user.ui_language);
	}

	/** Save the app language on the account (null: follow the browser). False
	 *  when the server refused it or could not be reached. */
	async saveLanguage(tag: string | null): Promise<boolean> {
		try {
			const { error } = await api.PATCH('/api/v1/auth/me/preferences', {
				body: { ui_language: tag }
			});
			return !error;
		} catch {
			return false;
		}
	}

	/** Local sign-out state; the cookie is cleared by the server on
	 *  `POST /auth/logout`. */
	clear(): void {
		this.generation++;
		this.hydrating = false;
		this.user = null;
		this.phase = 'anonymous';
	}
}

export const authStore = new AuthStore();
