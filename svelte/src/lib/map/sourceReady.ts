// When a source added behind the visible one can be shown without a blank frame:
// every tile in view is loaded, or has failed. The results map loads the next
// indicator's raster at opacity 0 this way and shows it only then.
//
// `isSourceLoaded` alone is not the signal. MapLibre reports a source as loaded
// until a render has decided which of its tiles are in view. So the check starts at
// the first `render` that has the source, then repeats as its tiles land
// (`sourcedata`), fail (`error`) or the map settles (`idle`).
import type { Map as MlMap } from 'maplibre-gl';

type ReadyMap = Pick<MlMap, 'on' | 'off' | 'getSource' | 'isSourceLoaded'>;

/** Calls `onReady` once source `id` can be shown; the returned function cancels. */
export function whenSourceReady(map: ReadyMap, id: string, onReady: () => void): () => void {
	let rendered = false;
	const check = () => {
		if (!rendered || !map.getSource(id) || !map.isSourceLoaded(id)) return;
		cancel();
		onReady();
	};
	const onRender = () => {
		rendered ||= !!map.getSource(id);
		check();
	};
	const onSource = (event: { type: string; sourceId?: string }) => {
		if (event.sourceId === id) check();
	};
	function cancel() {
		map.off('render', onRender);
		map.off('sourcedata', onSource);
		map.off('error', onSource);
		map.off('idle', check);
	}
	map.on('render', onRender);
	map.on('sourcedata', onSource);
	map.on('error', onSource);
	map.on('idle', check);
	return cancel;
}
