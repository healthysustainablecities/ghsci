// What an invitation row MEANS, kept out of the component so it can be tested.
//
// Mirrors `usersTable.ts`. The panel previously declared its own `Invite` type
// by hand and read the list through a cast, so the generated contract never
// reached these rows — a server field could be added, renamed or removed and
// `npm run check` would say nothing. One definition, taken from `schema.d.ts`.

import type { components } from '$lib/api/schema';

export type Invite = components['schemas']['InviteOut'];
export type DeliveryState = Invite['delivery_state'];

/** The GDPR anonymisation sentinel. Account deletion rewrites
 * `email_normalized` on the invitations addressed to the deleted account, so
 * this address is not a typo somebody can fix — every action on the row has to
 * be suppressed, and "Invite again" in particular would post it to an
 * `EmailStr` field and come back as a message about email format, which is
 * technically correct and completely unhelpful. */
const DELETED_PREFIX = 'deleted:';

export function isDeletedAccount(invite: Invite): boolean {
	return invite.email.startsWith(DELETED_PREFIX);
}

export function emailLabel(invite: Invite): string {
	return isDeletedAccount(invite) ? '(deleted account)' : invite.email;
}

/** NOT named `state`: that name shadows the `$state` rune inside a component,
 * and every `$state(...)` there silently becomes a store subscription. */
export function inviteState(invite: Invite): string {
	if (invite.accepted_at) return 'Accepted';
	if (invite.revoked_at) return 'Revoked';
	return new Date(invite.expires_at) < new Date() ? 'Expired' : 'Pending';
}

export function isLive(invite: Invite): boolean {
	return !invite.accepted_at && !invite.revoked_at;
}

export const STATE_VARIANTS: Record<string, 'ok' | 'busy' | 'destructive' | 'outline'> = {
	Accepted: 'ok',
	Pending: 'busy',
	Expired: 'outline',
	Revoked: 'destructive'
};

/** What delivery did, for the CURRENT token.
 *
 * `unknown` is two different situations and `delivery_last_attempt_at` is what
 * separates them, which is why that field is on the wire: NULL means nothing
 * has been attempted (freshly created, freshly resent, or predating the
 * delivery columns), and non-null means an attempt was in flight when the
 * process stopped. */
export function deliveryLabel(invite: Invite): string {
	switch (invite.delivery_state) {
		case 'manual':
			return 'Not emailed';
		case 'sent':
			return 'Emailed';
		case 'failed':
			// A hard rejection at RCPT TO is the ONLY bounce signal a deployment
			// without bounce processing can ever get. Folding it into a generic
			// failure throws away the one case where the system genuinely knows
			// the address is bad.
			return invite.delivery_error === 'recipient_refused' ? 'Address rejected' : 'Not delivered';
		default:
			return invite.delivery_last_attempt_at ? 'Outcome unknown' : 'Not sent yet';
	}
}

/** The hint under the label. `sent` must not overclaim: the mail server
 * accepted the message, and there is no bounce processing — a message silently
 * binned by a recipient's filter is indistinguishable from a delivered one. */
export function deliveryHint(invite: Invite): string {
	switch (invite.delivery_state) {
		case 'manual':
			return 'Email delivery is off for this deployment — pass the link on yourself.';
		case 'sent':
			return 'The mail server accepted it. There is no delivery confirmation beyond that.';
		case 'failed':
			return invite.delivery_error === 'recipient_refused'
				? 'The mail server rejected that address. Check it before resending.'
				: 'The email could not be sent. The invitation still works — resend, or pass the link on.';
		default:
			return invite.delivery_last_attempt_at
				? 'An attempt was in progress and its result was never recorded.'
				: 'Nothing has been sent for the current link.';
	}
}

export const DELIVERY_VARIANTS: Record<string, 'ok' | 'busy' | 'destructive' | 'outline'> = {
	Emailed: 'ok',
	'Not emailed': 'outline',
	'Not sent yet': 'outline',
	'Outcome unknown': 'busy',
	'Not delivered': 'destructive',
	'Address rejected': 'destructive'
};

/** The 429 both minting panels can now get, in words.
 *
 * Repo-wide there is one other 429 handler and nothing anywhere reads
 * `Retry-After`, so this is built rather than reused. It matters because the
 * refusal is about TIME, not permission: without the distinction it falls
 * through as a generic error and the administrator has no way forward.
 *
 * Returns `null` for anything that is not a 429, so a caller can write
 * `rateLimitMessage(...) ?? problemMessage(...)`.
 */
export function rateLimitMessage(response: Response | undefined, what: string): string | null {
	if (response?.status !== 429) return null;
	const after = Number(response.headers.get('Retry-After'));
	const wait = Number.isFinite(after) && after > 0 ? ` Try again in ${waitLabel(after)}.` : '';
	return `Too many invitations for that address in the last hour, so ${what} was refused.${wait}`;
}

function waitLabel(seconds: number): string {
	const minutes = Math.ceil(seconds / 60);
	return minutes <= 1 ? 'a minute' : `${minutes} minutes`;
}

/** A `mailto:` the administrator can open in their own client.
 *
 * Duplicates the server's rendering deliberately: returning the composed body
 * from the API would put a second copy of the token on the wire, and this is
 * also the preview — what the administrator sees IS what they will send.
 *
 * `encodeURIComponent` is load-bearing, not hygiene. The invite URL carries its
 * token in a FRAGMENT, and a bare `#` inside a `mailto:` ends the URL there —
 * the body would be truncated one character before the only part that matters.
 * The encoded body runs ~800 characters against a ~2000 ceiling, so no length
 * guard is added: it could not fire.
 */
export function mailtoInvite(invite: Invite, url: string): string {
	const subject = 'Your GHSCI invitation';
	const body = [
		'You have been invited to GHSCI.',
		'',
		'Use this link to set up your account:',
		'',
		url,
		'',
		`The link expires ${new Date(invite.expires_at).toISOString().slice(0, 16).replace('T', ' ')} UTC. It can be used once.`,
		''
	].join('\n');
	return `mailto:${encodeURIComponent(invite.email)}?subject=${encodeURIComponent(
		subject
	)}&body=${encodeURIComponent(body)}`;
}
