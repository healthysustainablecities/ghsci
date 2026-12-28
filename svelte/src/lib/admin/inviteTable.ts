// What an invitation row MEANS, kept out of the component so it can be tested, plus
// what both minting panels share (`rateLimitMessage`, `revokeInvite`, `mailtoInvite`).

import { api } from '#lib/api/client.js';
import { problemMessage } from '#lib/api/submit.js';
import type { components } from '#lib/api/schema.js';

export type Invite = components['schemas']['InviteOut'];
/** What a single mint attempt reported, as returned by create/resend/convert.
 *  Narrower than the stored `delivery_state`: a response can never say
 *  `unknown`, which only exists for an attempt whose outcome was never
 *  recorded. */
export type DeliveryOutcome = components['schemas']['InviteIssued']['delivery'];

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

/** The label of what one attempt did: the issued-link panel's, which holds a response
 * and not a row, and the row's own. */
export const OUTCOME_LABEL: Record<DeliveryOutcome, string> = {
	manual: 'Manual delivery',
	relay_sent: 'SMTP relay accepted',
	relay_failed: 'SMTP delivery failed'
};

/** The sentence under the label. `relay_sent` must not overclaim: there is no bounce
 * processing, so a message binned by a recipient's filter looks like a read one. */
export const OUTCOME_HINT: Record<DeliveryOutcome, string> = {
	manual: 'Email prepared in your mail application — sending is yours to do.',
	relay_sent: 'SMTP relay accepted the message. There is no delivery confirmation beyond that.',
	relay_failed: 'SMTP delivery failed — use the prepared email. The invitation itself still works.'
};

/** A hard rejection at RCPT TO: the ONLY bounce signal a deployment without bounce
 * processing can ever get, so it is not folded into the generic failure. */
const isAddressRejected = (invite: Invite) =>
	invite.delivery_state === 'relay_failed' && invite.delivery_error === 'recipient_refused';

/** What delivery did, for the CURRENT token.
 *
 * `unknown` is two different situations and `delivery_last_attempt_at` is what
 * separates them, which is why that field is on the wire: NULL means nothing
 * has been attempted (freshly created, freshly resent, or predating the
 * delivery columns), and non-null means an attempt was in flight when the
 * process stopped. */
export function deliveryLabel(invite: Invite): string {
	if (invite.delivery_state === 'unknown')
		return invite.delivery_last_attempt_at ? 'Outcome unknown' : 'Not attempted';
	return isAddressRejected(invite) ? 'Address rejected' : OUTCOME_LABEL[invite.delivery_state];
}

export function deliveryHint(invite: Invite): string {
	if (invite.delivery_state === 'unknown')
		return invite.delivery_last_attempt_at
			? 'An attempt was in progress and its result was never recorded.'
			: 'Nothing has been sent for the current link.';
	return isAddressRejected(invite)
		? 'The mail server rejected that address. Check it before issuing a new link.'
		: OUTCOME_HINT[invite.delivery_state];
}

export const DELIVERY_VARIANTS: Record<string, 'ok' | 'busy' | 'destructive' | 'outline'> = {
	'SMTP relay accepted': 'ok',
	'Manual delivery': 'outline',
	'Not attempted': 'outline',
	'Outcome unknown': 'busy',
	'SMTP delivery failed': 'destructive',
	'Address rejected': 'destructive'
};

/** The 429 of both minting panels, in words: the refusal is about TIME, not permission.
 * `null` for any other status, so a caller writes `rateLimitMessage(...) ?? problemMessage(...)`.
 */
export function rateLimitMessage(response: Response | undefined, what: string): string | null {
	if (response?.status !== 429) return null;
	const after = Number(response.headers.get('Retry-After'));
	const wait = Number.isFinite(after) && after > 0 ? ` Try again in ${waitLabel(after)}.` : '';
	return `Too many invitations for that address in the last hour, so ${what} was refused.${wait}`;
}

/** Revoke an invitation, from the table row or the issued-link panel. Returns the
 * message to show, or `null` on success. */
export async function revokeInvite(inviteId: string): Promise<string | null> {
	const { error } = await api.DELETE('/api/v1/admin/invites/{invite_id}', {
		params: { path: { invite_id: inviteId } }
	});
	return error ? problemMessage(error, 'Could not revoke that invitation.') : null;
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
export function mailtoInvite(
	recipient: { email: string; expiresAt: string; purpose?: string },
	url: string
): string {
	const recovery = recipient.purpose === 'account_recovery';
	const subject = recovery ? 'Recover your GHSCI account' : 'Your GHSCI invitation';
	const body = [
		recovery
			? 'You asked to recover your GHSCI account, or an administrator did so on your behalf.'
			: 'You have been invited to GHSCI.',
		'',
		recovery ? 'Use this link to set a new password:' : 'Use this link to set up your account:',
		'',
		url,
		'',
		// Kept word-for-word with `_render` in auth/mail.py: it is the same message.
		`The link expires ${new Date(recipient.expiresAt).toISOString().slice(0, 16).replace('T', ' ')} UTC. It can only be used once.`,
		'',
		'If you were not expecting this, you can ignore this message — nothing happens until the link is opened.',
		''
	].join('\n');
	return `mailto:${encodeURIComponent(recipient.email)}?subject=${encodeURIComponent(
		subject
	)}&body=${encodeURIComponent(body)}`;
}
