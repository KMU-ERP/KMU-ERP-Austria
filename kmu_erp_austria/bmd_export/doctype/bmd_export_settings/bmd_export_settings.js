frappe.ui.form.on("BMD Export Settings", {
	refresh(frm) {
		frm.add_custom_button(__("BMD Export Help"), () => frappe.set_route("bmd-export-help"));
		frm.add_custom_button(__("BMD Module Settings"), () =>
			frappe.set_route("Form", "BMD Module Settings")
		);
		frm.fields_dict.account_suggestion_ai_notice?.$wrapper.html(
			`<p>${frappe.utils.escape_html(
				__(
					"When enabled, the configured service receives the item description, relevant answers and a selection of permitted account names. Invoice attachments, supplier details and banking data are not sent. AI suggestions require your confirmation."
				)
			)}</p>`
		);
		if (!frm.is_new()) {
			if (frappe.model.can_create("BMD Tax Mapping") && frm.perm?.[0]?.write) {
				frm.add_custom_button(__("Prepare third-country mappings"), () =>
					frappe.confirm(
						__(
							"Create missing inactive proposals for this company? Check the BMD tax codes with your accountant before activation."
						),
						async () => {
							const response = await frappe.call({
								method: "kmu_erp_austria.bmd_export.services.third_country_mappings.prepare_third_country_mappings",
								type: "POST",
								args: { company: frm.doc.company },
								freeze: true,
							});
							frappe.show_alert(
								__("Created {0} inactive tax mappings.", [response.message])
							);
							frappe.set_route("List", "BMD Tax Mapping", {
								company: frm.doc.company,
								country_group: "Third Country",
								active: 0,
							});
						}
					)
				);
			}
			frm.add_custom_button(__("Account Suggestion Rules"), () =>
				frappe.set_route("List", "Account Suggestion Rule", { company: frm.doc.company })
			);
			if (frm.doc.account_suggestion_ai_enabled) {
				frm.add_custom_button(__("Test AI Connection"), async () => {
					if (frm.is_dirty()) await frm.save();
					const response = await frappe.call({
						method: "kmu_erp_austria.bmd_export.services.account_suggestion_ai.test_ai_connection",
						type: "POST",
						args: { company: frm.doc.company },
						freeze: true,
						freeze_message: __("Testing the AI connection..."),
					});
					const result = response.message;
					frappe.msgprint({
						title: __("AI Connection Test"),
						message: frappe.utils.escape_html(result.message),
						indicator: result.status === "ok" ? "green" : "orange",
					});
				});
			}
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
