// The one map the project pages share. A MapLibre map is slow to make: its graphics
// context, its style and every tile come again, behind a curtain. So the pages do not
// own it: `MapStage` (mounted once, in the root layout) does, and a page's `StagedMap`
// says where it stands and what is on it for as long as the page is open.
import type { Map as MlMap } from 'maplibre-gl';
import type { Component, ComponentProps } from 'svelte';
import type BaseMap from './BaseMap.svelte';

export type StagedMapProps = Omit<ComponentProps<typeof BaseMap>, 'map' | 'place'> & {
	/** What the map is of, a project's id: another one has a map of its own. */
	place: string;
};

interface MapTenant {
	/** Where the map stands on the page. */
	slot: HTMLElement;
	/** Live: read at each use. */
	readonly props: StagedMapProps;
	/** Given the map while it is the tenant's, and undefined after. */
	setMap(map: MlMap | undefined): void;
}

class MapStage {
	tenant = $state.raw<MapTenant | null>(null);
	/** `MapStage`, for the root layout to mount. It comes with the first `StagedMap`, so
	 *  that no page without a map loads it, and one that cannot is told by its page. */
	component = $state.raw<Component | null>(null);

	/** Take the map; the returned function gives it up, unless another page has it by then. */
	enter(tenant: MapTenant): () => void {
		this.tenant = tenant;
		return () => {
			if (this.tenant === tenant) this.tenant = null;
		};
	}
}

export const mapStage = new MapStage();
