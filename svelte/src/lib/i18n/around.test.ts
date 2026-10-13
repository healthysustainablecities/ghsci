import { expect, test } from 'vitest';
import { around } from './around';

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
