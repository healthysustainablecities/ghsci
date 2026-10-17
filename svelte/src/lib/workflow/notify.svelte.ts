// "Notify me when it finishes": a wish kept per device, and the one place a
// notification is raised. Desktop only — a phone's browser freezes a background
// tab, so a notification there needs server push, which is a feature of its own.
import { readJson, writeJson } from '#lib/stores/_localStore.js';

const KEY = 'ghsci_run_notify';

class RunNotify {
	wanted = $state(readJson<boolean>(KEY, false));
	/** The browser's answer, kept here because Notification.permission is not
	 *  reactive: a refusal must show at once. */
	permission = $state<NotificationPermission>(
		typeof Notification === 'undefined' ? 'denied' : Notification.permission
	);

	/** Whether this browser can raise a notification from the page at all. */
	get supported(): boolean {
		return typeof Notification !== 'undefined';
	}

	get on(): boolean {
		return this.wanted && this.permission === 'granted';
	}

	/** Permission is asked here, when someone turns it on — never on load. */
	async set(next: boolean): Promise<void> {
		if (next && this.supported && this.permission !== 'granted') {
			this.permission = await Notification.requestPermission();
			next = this.permission === 'granted';
		}
		this.wanted = next;
		writeJson(KEY, next);
	}

	show(title: string, body: string): void {
		if (!this.on) return;
		try {
			new Notification(title, { body, tag: 'ghsci-run', icon: '/favicon.svg' });
		} catch {
			// Android's Chrome has the API but refuses page notifications (they
			// need a service worker); the tab title and the return toast remain.
		}
	}
}

export const runNotify = new RunNotify();
