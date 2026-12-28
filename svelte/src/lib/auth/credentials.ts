// What the sign-in, sign-up, invite and reset forms share.
import * as m from '#lib/paraglide/messages.js';

/** The server's own minimum. */
const MIN_PASSWORD = 15;

export const isEmail = (text: string): boolean => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(text);
export const isPasswordTooShort = (password: string): boolean => password.length < MIN_PASSWORD;

/** The token of a mailed link (`#token=…`). The fragment is never sent to a server;
 *  it also leaves the address bar and the history here, before anything is awaited. */
export function takeFragmentToken(): string | null {
	const { hash, pathname, search } = window.location;
	if (hash) history.replaceState(null, '', pathname + search);
	const match = /token=([^&]+)/.exec(hash);
	return match ? decodeURIComponent(match[1]) : null;
}

/** The server refused the new password itself, not the link or the address. */
export const isPasswordRefused = (error: unknown): boolean =>
	(error as { code?: unknown } | undefined)?.code === 'password_policy';

/** Why an attempt got no verdict (server failing or unreachable, too many tries), or
 *  null when the server did judge what was typed. */
export function unansweredMessage(response: Response | undefined): string | null {
	if (!response || response.status >= 500) return m.reset_failed();
	return response.status === 429 ? m.login_too_many_attempts() : null;
}
