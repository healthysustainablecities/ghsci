/** How long a new raster is waited for: the last one stays on the map until then. */
export const RASTER_WAIT_MS = 2_500;

/** Whether the raster at `url` (its TileJSON) can take the map: its tiles are in, or it
 *  has had its time, so a switch never paints a blank map nor waits for ever. With no
 *  address there is nothing to wait for. Call during component init. */
export function rasterReady(
	url: () => string | null,
	complete: () => boolean = () => true
): {
	readonly ready: boolean;
	/** The map has the tiles of `url`. */
	tilesReady(url: string): void;
} {
	let loaded = $state<string | null>(null);
	let expired = $state<string | null>(null);
	$effect(() => {
		expired = null;
		const awaited = url();
		loaded = null;
		if (!awaited) return;
		const timer = setTimeout(() => (expired = awaited), RASTER_WAIT_MS);
		return () => clearTimeout(timer);
	});
	return {
		get ready() {
			const awaited = url();
			return awaited === null || expired === awaited || (awaited === loaded && complete());
		},
		tilesReady(address) {
			if (address === url()) loaded = address;
		}
	};
}
