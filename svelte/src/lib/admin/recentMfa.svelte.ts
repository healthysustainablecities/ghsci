import { api } from '#lib/api/client.js';
import { settled } from '#lib/api/submit.js';
import * as m from '#lib/paraglide/messages.js';

// Re-verification for the recent-MFA window (§4.9).
//
// Sensitive admin actions require a recent TOTP verification. Ordinary admin
// work uses `recent_mfa_window_s`; global system mutations use the stricter
// `catastrophic_recent_mfa_window_s`, so a walk-away session cannot be used to
// take the application over. That is the right rule and it stays. What was
// missing is the way back: the server refused with `recent_mfa_required` and
// the only remedy the UI offered was to sign out and sign in again.
//
// `POST /auth/totp/verify` accepts an ACTIVE session precisely so it can
// refresh the stamp (`current_identity_pending` says so in as many words), so
// the fix is a prompt, not a new endpoint.

const RECENT_MFA_REQUIRED = 'recent_mfa_required';

/** Whether a `{ data, error }` failure is the recent-MFA refusal specifically.
 *  Keyed on the RFC 9457 `code`, never the message: the wording is for humans
 *  and changing it must not silently disable the prompt. */
export function isRecentMfaProblem(error: unknown): boolean {
	return (
		typeof error === 'object' &&
		error !== null &&
		(error as { code?: unknown }).code === RECENT_MFA_REQUIRED
	);
}

class RecentMfa {
	open = $state(false);
	busy = $state(false);
	error = $state<string | null>(null);
	/** Resolves the in-flight `challenge()`. One at a time: two dialogs would
	 *  be two prompts for one window, and the second is always redundant. */
	#resolve: ((verified: boolean) => void) | null = null;
	#generation = 0;

	/** Show the prompt; resolve `true` once the window is refreshed. */
	challenge(): Promise<boolean> {
		if (this.#resolve) return Promise.resolve(false);
		this.error = null;
		this.open = true;
		return new Promise((resolve) => {
			this.#resolve = resolve;
		});
	}

	async verify(code: string, { recovery = false } = {}): Promise<void> {
		const generation = this.#generation;
		this.busy = true;
		this.error = null;
		const { data, error, response } = await settled(
			api.POST('/api/v1/auth/totp/verify', {
				body: recovery ? { recovery_code: code } : { code }
			})
		);
		// The identity boundary may have cancelled this challenge while the
		// request was in flight. Never let the previous user's response mutate a
		// new user's prompt.
		if (generation !== this.#generation) return;
		this.busy = false;
		if (error || !data) {
			// Stay open. A mistyped code is the common case, and closing would
			// throw away the action the administrator was in the middle of.
			if (!response || response.status >= 500) this.error = m.reset_failed();
			else if (response.status === 429) this.error = m.login_too_many_attempts();
			else this.error = recovery ? 'That recovery code is not valid.' : 'That code is not valid.';
			return;
		}
		this.#settle(true);
	}

	cancel(): void {
		this.#settle(false);
	}

	/** Identity boundary: dismiss any prompt and forget the previous user's
	 * validation error. Any awaiting sensitive action resolves as cancelled. */
	reset(): void {
		this.#generation++;
		this.error = null;
		this.#settle(false);
	}

	#settle(verified: boolean): void {
		this.open = false;
		this.busy = false;
		const resolve = this.#resolve;
		this.#resolve = null;
		resolve?.(verified);
	}
}

export const recentMfa = new RecentMfa();

/**
 * Run an API call, and if it is refused for want of recent MFA, prompt and run
 * it again.
 *
 * The call is passed as a THUNK rather than a promise so the retry is a second
 * request rather than a second look at the first one's result. Cancelling
 * returns the original refusal, so the caller's own error handling still runs
 * and the administrator is not left staring at a form that did nothing.
 */
export async function withRecentMfa<T extends { error?: unknown }>(
	call: () => Promise<T>
): Promise<T> {
	const first = await call();
	if (!isRecentMfaProblem(first.error)) return first;
	return (await recentMfa.challenge()) ? await call() : first;
}
