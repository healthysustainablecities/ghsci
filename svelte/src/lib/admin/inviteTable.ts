// What an invitation row MEANS, kept out of the component so it can be tested —
// plus the two operations whose wording or shape is shared by more than one
// panel (`rateLimitMessage`, `revokeInvite`). Row semantics alone stopped being
// the whole story once a second screen started minting and revoking invitations.
//
// Mirrors `usersTable.ts`. The panel previously declared its own `Invite` type
// by hand and read the list through a cast, so the generated contract never
// reached these rows — a server field could be added, renamed or removed and
// `npm run check` would say nothing. One definition, taken from `schema.d.ts`.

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
			return 'Manual delivery';
		case 'relay_sent':
			return 'SMTP relay accepted';
		case 'relay_failed':
			// A hard rejection at RCPT TO is the ONLY bounce signal a deployment
			// without bounce processing can ever get. Folding it into a generic
			// failure throws away the one case where the system genuinely knows
			// the address is bad.
			return invite.delivery_error === 'recipient_refused'
				? 'Address rejected'
				: 'SMTP delivery failed';
		default:
			return invite.delivery_last_attempt_at ? 'Outcome unknown' : 'Not attempted';
	}
}

/** The hint under the label. `relay_sent` must not overclaim: a relay accepted
 * the message, and there is no bounce processing — one silently binned by a
 * recipient's filter is indistinguishable from a read one. Nothing here says
 * "delivered", and nothing says "Emailed" for a deployment that emails nothing.
 */
export function deliveryHint(invite: Invite): string {
	switch (invite.delivery_state) {
		case 'manual':
			return 'Email prepared in your mail application — sending is yours to do.';
		case 'relay_sent':
			return 'SMTP relay accepted the message. There is no delivery confirmation beyond that.';
		case 'relay_failed':
			return invite.delivery_error === 'recipient_refused'
				? 'The mail server rejected that address. Check it before issuing a new link.'
				: 'SMTP delivery failed — use the prepared email. The invitation itself still works.';
		default:
			return invite.delivery_last_attempt_at
				? 'An attempt was in progress and its result was never recorded.'
				: 'Nothing has been sent for the current link.';
	}
}

/** The same vocabulary for a per-response `DeliveryOutcome`, which the issued-
 * link panel holds instead of a full row. Deliberately reusing the labels
 * above as keys so `DELIVERY_VARIANTS` stays the one palette. `relay_failed`
 * maps to the generic label: a response carries no `delivery_error`, so the
 * `Address rejected` refinement belongs to the row, which has one. */
export const OUTCOME_LABEL: Record<DeliveryOutcome, string> = {
	manual: 'Manual delivery',
	relay_sent: 'SMTP relay accepted',
	relay_failed: 'SMTP delivery failed'
};

/** The sentence shown beside an issued link, per outcome. */
export const OUTCOME_HINT: Record<DeliveryOutcome, string> = {
	manual: 'Email prepared in your mail application — sending is yours to do.',
	relay_sent: 'SMTP relay accepted the message. There is no delivery confirmation beyond that.',
	relay_failed: 'SMTP delivery failed — use the prepared email. The invitation itself still works.'
};

export const DELIVERY_VARIANTS: Record<string, 'ok' | 'busy' | 'destructive' | 'outline'> = {
	'SMTP relay accepted': 'ok',
	'Manual delivery': 'outline',
	'Not attempted': 'outline',
	'Outcome unknown': 'busy',
	'SMTP delivery failed': 'destructive',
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

/** Revoke an invitation. The ONE call site for it.
 *
 * Two screens offer revocation — the table row, and `Dismiss and revoke` in the
 * issued-link panel — and each had its own copy of the request. Three lines
 * apiece is not the cost; the cost is that a future requirement on revoking (a
 * recent-MFA gate, say, which minting already has) would have to be remembered
 * in two places, and the second one is where it gets forgotten.
 *
 * Returns the message to show, or `null` on success. What happens NEXT differs
 * per caller — one reloads the table, the other drops a store entry — so that
 * deliberately stays with the caller.
 */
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
	// The server branches on `purpose` and this did not, so a manually-prepared
	// account recovery told the recipient they had been invited and offered to
	// set up an account they already have — under a subject line calling it an
	// invitation. Wrong text, to a real person, in the mode that is the default.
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
		// "can be used once" reads as reassurance that it works; the point is the
		// restriction. Kept word-for-word with `_render` in auth/mail.py — this
		// claims to be the same message, and until now it quietly dropped the
		// closing paragraph, so `manual` deployments sent a shorter mail than
		// `smtp` ones for no reason anybody chose.
		`The link expires ${new Date(recipient.expiresAt).toISOString().slice(0, 16).replace('T', ' ')} UTC. It can only be used once.`,
		'',
		'If you were not expecting this, you can ignore this message — nothing happens until the link is opened.',
		''
	].join('\n');
	return `mailto:${encodeURIComponent(recipient.email)}?subject=${encodeURIComponent(
		subject
	)}&body=${encodeURIComponent(body)}`;
}
