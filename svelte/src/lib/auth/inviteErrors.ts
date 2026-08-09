// Why an invite probe or accept failed, in the user's terms.
//
// Extracted from the page so it can be tested, because conflating these costs
// an evening of someone's life: a 403 is the ORIGIN GUARD refusing a request
// that did not come from the deployment's configured base URL — the invitation
// is perfectly good — but reported as "not valid" it sends the user to ask for
// a replacement token, which fails identically, forever. Opening the app on
// 127.0.0.1 when it is configured for localhost is enough to trigger it, and
// nothing on screen said so.
//
// 503 is the third distinct case: auth is configured but its store is
// unreachable. That is wait-and-retry, not a dead invitation.

export function inviteFailureMessage(status: number | undefined, origin: string): string {
	if (status === 403) {
		return (
			`This page was opened at ${origin}, which is not the address this ` +
			'deployment is configured for, so the server refused the request. Open the ' +
			'same link on the configured address (an administrator can confirm it) and ' +
			'try again — your invitation is fine.'
		);
	}
	if (status === 503) {
		return 'Sign-in is temporarily unavailable. Try again in a moment.';
	}
	return 'This invite is not valid. It may have expired or already been used.';
}
