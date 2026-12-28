// What the sign-up, invite and reset forms check before they ask the server.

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
