(() => {
	const boot = frappe.boot;
	if (!boot || !Object.prototype.hasOwnProperty.call(boot, "bmd_export_on_desk")) return;

	const bmd_name = "BMD Export";
	const is_bmd_icon = (icon) =>
		icon?.link_type === "Workspace Sidebar" && icon.link_to === bmd_name;
	const is_bmd_entry = (entry) =>
		["Sidebar", "Workspace"].includes(entry?.link_type) && entry.link_to === bmd_name;
	const is_quality = (entry) => ["Quality", "Quality Management"].includes(entry?.link_to);

	// Early v16 reads this browser layout before boot icons; later versions migrate it to
	// Desktop Layout. Keep the BMD entry in that copy consistent with the server's permissions.
	function reconcile_browser_layout() {
		if (!Array.isArray(boot.desktop_icons)) return;
		const user = boot.user?.name || frappe.session?.user;
		if (!user) return;

		try {
			const key = `${user}:desktop`;
			const raw = localStorage.getItem(key);
			if (!raw) return;
			const layout = JSON.parse(raw);
			if (!Array.isArray(layout)) return;

			const permitted_icon = boot.desktop_icons.find(is_bmd_icon);
			const quality_icon = layout.find(is_quality);
			const permitted = permitted_icon && { ...permitted_icon };
			// The native grid sorts by idx. Its cached Quality position can differ from boot.
			if (
				permitted &&
				quality_icon?.idx != null &&
				Number.isFinite(Number(quality_icon.idx))
			) {
				permitted.idx = Number(quality_icon.idx) + 0.1;
			}
			let found = false;
			const updated = layout.flatMap((icon) => {
				if (!is_bmd_icon(icon)) return [icon];
				if (!permitted || found) return [];
				found = true;
				return [
					{
						...icon,
						...permitted,
						hidden: boot.bmd_export_on_desk ? permitted.hidden : 1,
					},
				];
			});
			if (!found && permitted && boot.bmd_export_on_desk && !Number(permitted.hidden)) {
				const quality = updated.findIndex(is_quality);
				updated.splice(quality < 0 ? updated.length : quality + 1, 0, { ...permitted });
			}
			const value = JSON.stringify(updated);
			if (value !== JSON.stringify(layout)) localStorage.setItem(key, value);
		} catch {
			// A malformed or unavailable browser cache must not interrupt Desk startup.
		}
	}

	// Saving the native Dock manager returns fresh rows without running the boot hook.
	// Position BMD again when that rail is redrawn, preserving the other entries and flags.
	function position_bmd(rows) {
		if (!Array.isArray(rows)) return rows;
		const bmd = rows.find(is_bmd_entry);
		if (!bmd) return rows;
		const updated = rows.filter((row) => !is_bmd_entry(row));
		if (boot.bmd_export_on_desk && boot.module_sidebars?.[bmd_name]) {
			const quality = updated.findIndex(is_quality);
			updated.splice(quality < 0 ? updated.length : quality + 1, 0, bmd);
		}
		return updated;
	}

	const sidebar = frappe.ui?.Sidebar?.prototype;
	if (
		typeof sidebar?.refresh_dock === "function" &&
		!sidebar.refresh_dock.__bmd_export_navigation
	) {
		const refresh_dock = sidebar.refresh_dock;
		const wrapped = function (...args) {
			const app = (boot.app_data || []).find((entry) => entry.app_name === "erpnext");
			if (app) app.dock = position_bmd(app.dock);
			if (boot.dock?.erpnext) boot.dock.erpnext = position_bmd(boot.dock.erpnext);
			return refresh_dock.apply(this, args);
		};
		wrapped.__bmd_export_navigation = true;
		sidebar.refresh_dock = wrapped;
	}

	reconcile_browser_layout();
})();
