export interface Notification {
	id: string;
	title: string;
	subtitle?: string;
	caption?: string;
	kind?: 'error' | 'info' | 'info-square' | 'success' | 'warning' | 'warning-alt';
	timeout?: number;
	lowContrast?: boolean;
}

class NotificationStore {
	private notifications = $state<Notification[]>([]);

	get items(): Notification[] {
		return this.notifications;
	}

	add(notification: Omit<Notification, 'id'>): string {
		const id = crypto.randomUUID();
		const newNotification: Notification = {
			id,
			kind: 'info',
			timeout: 5000,
			...notification
		};

		this.notifications = [...this.notifications, newNotification];

		// Auto-remove after timeout
		if (newNotification.timeout && newNotification.timeout > 0) {
			setTimeout(() => {
				this.remove(id);
			}, newNotification.timeout);
		}

		return id;
	}

	remove(id: string): void {
		this.notifications = this.notifications.filter((n) => n.id !== id);
	}

	clear(): void {
		this.notifications = [];
	}

	// Convenience methods
	success(title: string, subtitle?: string, options?: Partial<Notification>): string {
		return this.add({ title, subtitle, kind: 'success', ...options });
	}

	error(title: string, subtitle?: string, options?: Partial<Notification>): string {
		return this.add({ title, subtitle, kind: 'error', ...options });
	}

	warning(title: string, subtitle?: string, options?: Partial<Notification>): string {
		return this.add({ title, subtitle, kind: 'warning', ...options });
	}

	info(title: string, subtitle?: string, options?: Partial<Notification>): string {
		return this.add({ title, subtitle, kind: 'info', ...options });
	}
}

export const notifications = new NotificationStore();
