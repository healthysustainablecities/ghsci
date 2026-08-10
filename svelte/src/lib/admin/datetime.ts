// Administration timestamps carry the TIME as well as the date.
//
// A bare date is not enough here: "invited today" and "invited five minutes
// ago" are different situations when somebody is asking why their link does not
// work, and an account deletion's progress is measured in minutes. Locale
// formatting, so it reads the way the reader expects.
export function formatDateTime(value: string | null | undefined): string {
	if (!value) return '—';
	const parsed = new Date(value);
	return Number.isNaN(parsed.getTime())
		? '—'
		: parsed.toLocaleString(undefined, {
				dateStyle: 'medium',
				timeStyle: 'short'
			});
}
