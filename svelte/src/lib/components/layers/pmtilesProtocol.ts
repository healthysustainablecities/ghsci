import { addProtocol } from 'maplibre-gl';
import { Protocol } from 'pmtiles';

let registered = false;

/** Register PMTiles once for both MapLibre's main thread and map workers. */
export function ensurePmtilesProtocol(): void {
	if (registered) return;
	const protocol = new Protocol();
	addProtocol('pmtiles', protocol.tile);
	registered = true;
}
