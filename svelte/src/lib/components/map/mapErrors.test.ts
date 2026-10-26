import { expect, test } from 'vitest';
import { classifyMapError } from './mapErrors';

const BASEMAP = 'https://tiles.openfreemap.org';
const ajax = (status: number, url: string) => ({ name: 'AJAXError', status, url });

test.each([
	['an aborted request', { error: { name: 'AbortError' } }, { kind: 'ignore' }],
	[
		'a dropped connection',
		{ error: ajax(0, `${BASEMAP}/planet/1/2/3.pbf`) },
		{ kind: 'transient' }
	],
	['rate limiting', { error: ajax(429, '/api/v1/tiles/1/2/3') }, { kind: 'transient' }],
	[
		'an indicator tile before its pyramid exists',
		{ error: ajax(409, '/api/v1/tiles/1/2/3.mvt?indicator=x'), sourceId: 'result-mvt-grid_cell-0' },
		{ kind: 'transient' }
	],
	[
		'a server error on an app source',
		{ error: ajax(503, '/x'), sourceId: 'mvt-grid_cell' },
		{ kind: 'transient' }
	],
	['the basemap style', { error: ajax(403, `${BASEMAP}/styles/positron`) }, { kind: 'basemap' }],
	[
		'a basemap tile',
		{ error: ajax(410, `${BASEMAP}/planet/1/2/3.pbf`), sourceId: 'openmaptiles' },
		{ kind: 'basemap' }
	],
	[
		'a refused app tile',
		{ error: ajax(403, 'http://localhost/api/v1/t/1/2/3'), sourceId: 'mvt-grid_cell' },
		{ kind: 'layer', sourceId: 'mvt-grid_cell' }
	],
	[
		'a layer asked for without a session',
		{
			error: ajax(401, 'http://localhost/api/v1/projects/p/layers/poi/geojson?v=g'),
			sourceId: 'poi'
		},
		{ kind: 'unauthorized', url: 'http://localhost/api/v1/projects/p/layers/poi/geojson?v=g' }
	],
	[
		'a basemap that wants a key',
		{ error: ajax(401, `${BASEMAP}/styles/positron`) },
		{ kind: 'basemap' }
	],
	[
		'a failed PMTiles read',
		{ error: new Error('Bad response code: 400'), sourceId: 'mvt-grid_cell' },
		{ kind: 'layer', sourceId: 'mvt-grid_cell' }
	],
	['a WebGL start failure', { error: { name: 'GPUInitializationError' } }, { kind: 'fatal' }],
	[
		'a programming error',
		{ error: new Error('Cannot style non-existing layer "x".') },
		{ kind: 'fatal' }
	]
])('%s', (_, event, expected) => {
	expect(classifyMapError(event, BASEMAP)).toEqual(expected);
});
