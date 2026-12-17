frappe.listview_settings["BMD Export Batch"] = {
	onload(listview) {
		listview.page.add_inner_button(__("BMD Export Assistant"), () =>
			frappe.set_route("bmd-export-assistant")
		);
	},
	get_indicator(doc) {
		const colors = {
			Draft: "gray",
			Validating: "orange",
			Invalid: "red",
			Ready: "blue",
			Generating: "orange",
			Completed: "green",
			Failed: "red",
			Superseded: "gray",
		};
		return [__(doc.status), colors[doc.status] || "gray", `status,=,${doc.status}`];
	},
};
