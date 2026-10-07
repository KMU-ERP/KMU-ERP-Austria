frappe.ui.form.on("BMD Module Settings", {
	refresh(frm) {
		frm.add_custom_button(__("BMD Export Settings"), () =>
			frappe.set_route("List", "BMD Export Settings")
		);
	},
	after_save() {
		window.location.reload();
	},
});
