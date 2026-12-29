/** `text` without case or accents, to compare what is typed with what is written. */
export const plain = (text: string): string =>
	text
		.normalize('NFD')
		.replace(/\p{Diacritic}/gu, '')
		.toLowerCase();

/** Whether every word of `asked` is part of `texts`, without regard to case or accents. */
export function matchesWords(
	asked: string,
	texts: readonly (string | null | undefined)[]
): boolean {
	const all = plain(texts.filter(Boolean).join('\n'));
	return plain(asked)
		.split(/\s+/)
		.every((word) => all.includes(word));
}
