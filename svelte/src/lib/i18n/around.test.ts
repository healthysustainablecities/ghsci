import { expect, test } from 'vitest';
import { around, slots } from './around';

test('the text on either side of the placeholder, wherever a language puts it', () => {
	expect(around((region) => `Cells follow the map projection set in ${region}.`)).toEqual([
		'Cells follow the map projection set in ',
		'.'
	]);
	expect(around((choose) => `${choose} o arrastra un archivo aquí`)).toEqual([
		'',
		' o arrastra un archivo aquí'
	]);
});

test('several placeholders come back named, in the translation’s order', () => {
	expect(slots(({ from, to }) => `de ${to} a ${from}.`, ['from', 'to'])).toEqual([
		'de ',
		{ slot: 'to' },
		' a ',
		{ slot: 'from' },
		'.'
	]);
});
