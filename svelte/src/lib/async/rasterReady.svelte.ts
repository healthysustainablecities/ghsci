/** How long a new raster is waited for: the last one stays on the map until then. */
export const RASTER_WAIT_MS = 2_500;

/** Whether the raster at `url` (its TileJSON) can take the map: its tiles are in, or it
 *  has had its time, so a switch never paints a blank map nor waits for ever. With no
 *  address there is nothing to wait for. Call during component init. */
export function rasterReady(url: () => string | null): {
	readonly ready: boolean;
	/** The map has the tiles of `url`. */
	tilesReady(url: string): void;
} {
	let loaded = $state<string | null>(null);
	$effect(() => {
		const awaited = url();
		loaded = null;
		if (!awaited) return;
		const timer = setTimeout(() => (loaded = awaited), RASTER_WAIT_MS);
		return () => clearTimeout(timer);
	});
	return {
		get ready() {
			const awaited = url();
			return awaited === null || awaited === loaded;
		},
		tilesReady(address) {
			if (address === url()) loaded = address;
		}
	};
}
