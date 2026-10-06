frappe.ui.form.on("BMD Export Settings", {
	refresh(frm) {
		frm.add_custom_button(__("BMD Export Help"), () => frappe.set_route("bmd-export-help"));
		if (!frm.is_new()) {
			const preview_filename = (voucher_type, title) => {
				const purchase_template = frm.doc.purchase_document_filename_template?.trim();
				frappe.call({
					method: "kmu_erp_austria.bmd_export.api.preview_document_filename",
					args: {
						template:
							voucher_type === "Purchase Invoice"
								? purchase_template || frm.doc.document_filename_template
								: frm.doc.document_filename_template,
						voucher_type,
						purchase_belegnr_source: frm.doc.purchase_belegnr_source || "ERPNext Name",
						export_profile: frm.doc.export_profile,
						original_filename: "test.pdf",
					},
					callback: (response) =>
						frappe.msgprint({
							title,
							message: frappe.utils.escape_html(String(response.message ?? "")),
							indicator: "green",
						}),
				});
			};
			frm.add_custom_button(__("Test Sales Invoice Filename"), () => {
				preview_filename("Sales Invoice", __("Sales Invoice Filename Preview"));
			});
			frm.add_custom_button(__("Test Purchase Invoice Filename"), () => {
				preview_filename("Purchase Invoice", __("Purchase Invoice Filename Preview"));
			});
		}
	},
});
